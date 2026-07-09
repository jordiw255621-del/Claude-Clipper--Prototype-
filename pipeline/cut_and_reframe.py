"""Cut a clip, reframe to vertical 9:16 centered on the detected face,
and burn in subtitles — all in one ffmpeg pass.

Face detection uses OpenCV's Haar cascade (BSD-style license — deliberately
NOT YOLO, whose pretrained weights are AGPL and a problem for monetized use).
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

import cv2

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

OUT_W, OUT_H = 1080, 1920

# Styling lives inside the .ass file itself — avoids ffmpeg filter-string
# quoting entirely (ffmpeg 8 rejects quoted force_style args).
ASS_HEADER = f"""\
[Script Info]
ScriptType: v4.00+
PlayResX: {OUT_W}
PlayResY: {OUT_H}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,68,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,4,0,2,60,60,140,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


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


def _fmt_ass_time(seconds):
    cs = int(round(max(seconds, 0) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _write_ass(segments, clip_start, clip_end, path):
    """Write transcript segments overlapping the clip window as a styled ASS
    file, with timestamps re-based to the clip's own timeline."""
    entries = []
    for seg in segments:
        if seg["end"] <= clip_start or seg["start"] >= clip_end:
            continue
        s = max(seg["start"], clip_start) - clip_start
        e = min(seg["end"], clip_end) - clip_start
        if e - s < 0.2:
            continue
        # strip characters that ASS treats as markup/line breaks
        text = seg["text"].replace("{", "(").replace("}", ")").replace("\n", " ")
        entries.append((s, e, text))

    with open(path, "w", encoding="utf-8") as f:
        f.write(ASS_HEADER)
        for s, e, text in entries:
            f.write(
                f"Dialogue: 0,{_fmt_ass_time(s)},{_fmt_ass_time(e)},"
                f"Default,,0,0,0,,{text}\n"
            )
    return len(entries)


def cut_and_reframe(src, start, end, segments, out_path, log=print):
    src = Path(src)
    out_path = Path(out_path)
    duration = end - start

    cx, cy, w, h = _detect_face_center(src, start, end)
    if cx is None:
        log("  No face detected — using center crop.")
    cw, ch, x, y = _crop_rect(w, h, cx, cy)

    ffmpeg_bin, can_burn_subs = find_ffmpeg()
    if ffmpeg_bin is None:
        raise RuntimeError("ffmpeg not found — run: brew install ffmpeg-full")
    if not can_burn_subs:
        log("  Warning: this ffmpeg lacks libass — clips will have NO burned-in "
            "subtitles. Install with: brew install ffmpeg-full")

    with tempfile.TemporaryDirectory() as tmp:
        ass_path = Path(tmp) / "subs.ass"
        n_subs = _write_ass(segments, start, end, ass_path)

        vf = f"crop={cw}:{ch}:{x}:{y},scale={OUT_W}:{OUT_H}"
        if n_subs and can_burn_subs:
            # run ffmpeg from the temp dir so the subtitle path needs no escaping
            vf += ",subtitles=filename=subs.ass"

        cmd = [
            ffmpeg_bin, "-y",
            "-ss", f"{start:.3f}",
            "-t", f"{duration:.3f}",
            "-i", str(src),
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            str(out_path),
        ]
        proc = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True)
        if proc.returncode != 0:
            tail = "\n".join(proc.stderr.strip().splitlines()[-8:])
            raise RuntimeError(f"ffmpeg failed for {out_path.name}:\n{tail}")

    return out_path
