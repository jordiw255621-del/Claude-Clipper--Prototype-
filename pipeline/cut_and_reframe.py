"""Cut a clip, reframe to vertical 9:16 centered on the detected face,
and burn in subtitles — all in one ffmpeg pass.

Face detection uses OpenCV's Haar cascade (BSD-style license — deliberately
NOT YOLO, whose pretrained weights are AGPL and a problem for monetized use).
"""

import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import cv2

from pipeline import captions, edit_plan, face_track

_CASCADE = None
_FFMPEG = None

# Homebrew's plain `ffmpeg` formula is built without libass (no subtitles
# filter); the keg-only `ffmpeg-full` has it but isn't linked into PATH.
FFMPEG_CANDIDATES = [
    "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg",
    "/usr/local/opt/ffmpeg-full/bin/ffmpeg",
    shutil.which("ffmpeg"),
]


def _has_subtitles_filter(binary):
    try:
        out = subprocess.run(
            [binary, "-hide_banner", "-filters"],
            capture_output=True, text=True, timeout=15,
        ).stdout
        return " subtitles " in out
    except Exception:
        return False


def find_ffmpeg(require_subtitles=True):
    """Return the first ffmpeg that can burn subtitles (or any ffmpeg).

    Returns (path, has_subtitles). path is None if no ffmpeg exists at all.
    """
    global _FFMPEG
    if _FFMPEG is not None:
        return _FFMPEG

    candidates = [c for c in FFMPEG_CANDIDATES if c and Path(c).exists()]
    for c in candidates:
        if _has_subtitles_filter(c):
            _FFMPEG = (c, True)
            return _FFMPEG
    _FFMPEG = (candidates[0], False) if candidates else (None, False)
    return _FFMPEG

OUT_W, OUT_H = captions.OUT_W, captions.OUT_H


def _get_cascade():
    global _CASCADE
    if _CASCADE is None:
        path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        _CASCADE = cv2.CascadeClassifier(path)
        if _CASCADE.empty():
            raise RuntimeError(f"Could not load Haar cascade from {path}")
    return _CASCADE


def _detect_face_center(src, start, end, samples=12):
    """Sample frames across [start, end] and return the median face center
    as (cx, cy) in pixels, plus the frame size. Returns (None, None, w, h)
    if no face is found."""
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV could not open {src}")

    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cascade = _get_cascade()

    centers = []
    span = max(end - start, 0.1)
    for i in range(samples):
        t = start + span * (i + 0.5) / samples
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
        ok, frame = cap.read()
        if not ok:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = cascade.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=5,
            minSize=(max(40, h // 12), max(40, h // 12)),
        )
        if len(faces) > 0:
            # largest face in frame
            x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
            centers.append((x + fw / 2.0, y + fh / 2.0))
    cap.release()

    if not centers:
        return None, None, w, h

    xs = sorted(c[0] for c in centers)
    ys = sorted(c[1] for c in centers)
    return xs[len(xs) // 2], ys[len(ys) // 2], w, h


def _crop_rect(w, h, cx, cy):
    """9:16 crop rectangle inside a w×h frame, centered on (cx, cy)."""
    target = 9.0 / 16.0
    if w / h > target:
        cw, ch = int(round(h * target)) & ~1, h & ~1
    else:  # source already narrower than 9:16 — crop height instead
        cw, ch = w & ~1, int(round(w / target)) & ~1
        ch = min(ch, h) & ~1

    x = int(round((cx if cx is not None else w / 2.0) - cw / 2.0))
    y = int(round((cy if cy is not None else h / 2.0) - ch / 2.0))
    x = max(0, min(x, w - cw))
    y = max(0, min(y, h - ch))
    return cw, ch, x, y


def _sendcmd_lines(keyframes, w, h, cw, ch):
    """Turn crop-center keyframes into ffmpeg sendcmd lines that move the
    crop window over time. The first keyframe sets the initial x/y."""
    lines = []
    for t, cx, cy in keyframes:
        x = max(0, min(int(round(cx - cw / 2)), w - cw))
        y = max(0, min(int(round(cy - ch / 2)), h - ch))
        lines.append(f"{max(t, 0):.3f} crop x {x}, crop y {y};")
    return lines


def cut_and_reframe(src, start, end, segments, out_path, log=print,
                    caption_style=captions.DEFAULT_STYLE, trim_pauses=False):
    src = Path(src)
    out_path = Path(out_path)
    duration = end - start

    # dynamic face tracking; falls back to the old static detection on error
    keyframes = []
    try:
        keyframes, w, h, _info = face_track.build_crop_path(src, start, end, log=log)
    except Exception as e:
        log(f"  Face tracking failed ({e}) — falling back to static crop.")
        cx0, cy0, w, h = _detect_face_center(src, start, end)
        if cx0 is not None:
            keyframes = [(0.0, cx0, cy0)]

    # optional: excise dead-air/filler-word gaps. Everything downstream
    # (captions, sendcmd crop path) only ever sees the already-remapped,
    # gap-free timeline — they need no awareness that trimming happened.
    caption_segments = segments
    caption_start, caption_end = start, end
    select_expr = None
    if trim_pauses:
        keep_spans = edit_plan.build_cut_segments(segments, start, end)
        kept_total = edit_plan.total_duration(keep_spans)
        if len(keep_spans) > 1 or kept_total < duration - 0.05:
            n_cuts = len(keep_spans) - 1
            log(f"  Trimming pauses/filler: keeping {kept_total:.1f}s of "
                f"{duration:.1f}s ({n_cuts} cut(s)).")
            caption_segments = edit_plan.remap_segments(segments, start, end, keep_spans)
            caption_start, caption_end = 0.0, kept_total
            keyframes = edit_plan.remap_keyframes(keyframes, keep_spans)
            select_expr = edit_plan.build_select_expr(keep_spans)

    if keyframes:
        cx, cy = keyframes[0][1], keyframes[0][2]
    else:
        cx, cy = None, None
    cw, ch, x, y = _crop_rect(w, h, cx, cy)

    ffmpeg_bin, can_burn_subs = find_ffmpeg()
    if ffmpeg_bin is None:
        raise RuntimeError("ffmpeg not found — run: brew install ffmpeg-full")
    if not can_burn_subs:
        log("  Warning: this ffmpeg lacks libass — clips will have NO burned-in "
            "subtitles. Install with: brew install ffmpeg-full")

    with tempfile.TemporaryDirectory() as tmp:
        ass_path = Path(tmp) / "subs.ass"
        n_subs, sub_mode = captions.write_ass(caption_segments, caption_start, caption_end,
                                              ass_path, style=caption_style)
        log(f"  Captions: style '{caption_style}', {n_subs} events ({sub_mode})")

        # Filter order matters: select/setpts (drop trimmed frames, rewrite
        # timestamps to a gapless 0-based timeline) must run first, since
        # everything after it — sendcmd's crop path, the burned-in captions —
        # was built assuming that same trimmed 0-based timeline.
        filters = []
        af = None
        if select_expr:
            filters.append(f"select='{select_expr}'")
            filters.append("setpts=N/FRAME_RATE/TB")
            af = f"aselect='{select_expr}',asetpts=N/SR/TB"
        if len(keyframes) > 1:
            # animated crop: sendcmd moves the crop window along the path
            cmd_path = Path(tmp) / "crop.cmd"
            cmd_path.write_text("\n".join(_sendcmd_lines(keyframes, w, h, cw, ch)) + "\n")
            filters.append("sendcmd=f=crop.cmd")
        filters.append(f"crop={cw}:{ch}:{x}:{y}")
        filters.append(f"scale={OUT_W}:{OUT_H}")
        if n_subs and can_burn_subs:
            # run ffmpeg from the temp dir so the subtitle path needs no escaping
            filters.append("subtitles=filename=subs.ass")
        vf = ",".join(filters)

        cmd = [
            ffmpeg_bin, "-y",
            "-ss", f"{start:.3f}",
            "-t", f"{duration:.3f}",
            "-i", str(src),
            "-vf", vf,
        ]
        if af:
            cmd += ["-af", af]
        cmd += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats",
            str(out_path),
        ]
        proc = subprocess.Popen(
            cmd, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

        stderr_lines = []

        def _drain_stderr():
            for line in proc.stderr:
                stderr_lines.append(line)

        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
        stderr_thread.start()

        last_log = 0.0
        for line in proc.stdout:
            line = line.strip()
            if not line.startswith("out_time_ms="):
                continue
            try:
                out_us = int(line.split("=", 1)[1])
            except ValueError:
                continue
            now = time.time()
            if now - last_log >= 2:
                progress_duration = caption_end - caption_start if select_expr else duration
                pct = min(100, out_us / 1_000_000 / max(progress_duration, 0.01) * 100)
                log(f"    ffmpeg: {pct:.0f}%")
                last_log = now

        proc.wait()
        stderr_thread.join(timeout=2)
        if proc.returncode != 0:
            tail = "\n".join("".join(stderr_lines).strip().splitlines()[-8:])
            raise RuntimeError(f"ffmpeg failed for {out_path.name}:\n{tail}")

    return out_path
