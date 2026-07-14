"""Renders a synced lyric video from an mp3.

Given Whisper-transcribed word-level segments (the same shape produced by
pipeline/transcribe.py — reused directly, mp3s decode through Whisper just
like video audio does) and a chosen background, burns in line-by-line
karaoke-highlight captions over the full track duration.

Mirrors cut_and_reframe.py's ffmpeg/subprocess conventions (tempdir with
cwd=tmp so the subtitle filter needs no path escaping, libx264 veryfast
crf21, progress via -progress pipe:1 parsed for out_time_ms=, last-8-lines
-of-stderr on failure) — no face-tracking/crop here, just a generated
background composited with burned-in captions over the whole song.
"""

import subprocess
import tempfile
import threading
import time
from pathlib import Path

from pipeline import captions
from pipeline.cut_and_reframe import find_ffmpeg

OUT_W, OUT_H = 1920, 1080

BACKGROUNDS = ["solid", "gradient", "waveform", "image", "image_blurred"]

LYRIC_STYLES = {
    "karaoke": {
        "font": "Montserrat ExtraBold", "size": 64, "uppercase": True,
        "primary": "&H00FFFFFF", "hl_color": "&H0000FFFF",
        "outline": 5, "shadow": 2, "margin_v": 140,
        "max_words": 0, "pop": False, "mode": "karaoke_line",
    },
}
DEFAULT_LYRIC_STYLE = "karaoke"


def _background_source(background, bg_color, image_path, w, h, duration):
    """Returns (extra_input_args, filter_fragment). The mp3 is always input
    0; extra_input_args (if any) become input 1. filter_fragment reads
    from that input and must end in an unconsumed output labeled [bg]."""
    bg_color = (bg_color or "1a1a2e").lstrip("#")

    if background == "solid":
        inputs = ["-f", "lavfi", "-t", f"{duration:.3f}",
                  "-i", f"color=c=0x{bg_color}:s={w}x{h}:r=30"]
        return inputs, "[1:v]format=yuv420p[bg]"

    if background == "gradient":
        inputs = ["-f", "lavfi", "-t", f"{duration:.3f}",
                  "-i", f"color=c=0x{bg_color}:s={w}x{h}:r=30"]
        # top-to-bottom brightness fade, independent of the base color's
        # own pixels — geq can read frame height (H) regardless of input
        chain = (
            "[1:v]geq="
            "r='r(X,Y)*(0.55+0.45*(Y/H))':"
            "g='g(X,Y)*(0.55+0.45*(Y/H))':"
            "b='b(X,Y)*(0.55+0.45*(Y/H))',"
            "format=yuv420p[bg]"
        )
        return inputs, chain

    if background == "waveform":
        return [], f"[0:a]showwaves=s={w}x{h}:mode=cline:colors=White,format=yuv420p[bg]"

    if background in ("image", "image_blurred"):
        if not image_path:
            raise ValueError(f"background '{background}' requires an image")
        inputs = ["-loop", "1", "-t", f"{duration:.3f}", "-i", str(image_path)]
        scale = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
        if background == "image_blurred":
            chain = f"[1:v]{scale},boxblur=20:5,format=yuv420p[bg]"
        else:
            chain = f"[1:v]{scale},format=yuv420p[bg]"
        return inputs, chain

    raise ValueError(f"unknown background style: {background!r}")


def render(mp3_path, segments, out_path, background="solid",
           caption_style=DEFAULT_LYRIC_STYLE, bg_color=None, image_path=None,
           log=print):
    mp3_path = Path(mp3_path)
    out_path = Path(out_path)

    duration = segments[-1]["end"] if segments else 0.0
    if duration <= 0:
        raise RuntimeError("No transcribed lyrics to render (empty segments).")

    ffmpeg_bin, can_burn_subs = find_ffmpeg()
    if ffmpeg_bin is None:
        raise RuntimeError("ffmpeg not found — run: brew install ffmpeg-full")
    if not can_burn_subs:
        log("  Warning: this ffmpeg lacks libass — the lyric video will have "
            "NO burned-in captions. Install with: brew install ffmpeg-full")

    with tempfile.TemporaryDirectory() as tmp:
        ass_path = Path(tmp) / "subs.ass"
        style_dict = LYRIC_STYLES.get(caption_style, LYRIC_STYLES[DEFAULT_LYRIC_STYLE])
        n_subs, sub_mode = captions.write_ass(
            segments, 0.0, duration, ass_path,
            style=style_dict, resolution=(OUT_W, OUT_H))
        log(f"  Captions: style '{caption_style}', {n_subs} events ({sub_mode})")

        bg_inputs, bg_chain = _background_source(
            background, bg_color, image_path, OUT_W, OUT_H, duration)

        filter_parts = [bg_chain]
        if n_subs and can_burn_subs:
            filter_parts.append("[bg]subtitles=filename=subs.ass[vout]")
            out_label = "[vout]"
        else:
            out_label = "[bg]"
        filter_complex = ";".join(filter_parts)

        cmd = [
            ffmpeg_bin, "-y",
            "-i", str(mp3_path),
            *bg_inputs,
            "-filter_complex", filter_complex,
            "-map", out_label,
            "-map", "0:a",
            "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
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
                pct = min(100, out_us / 1_000_000 / max(duration, 0.01) * 100)
                log(f"    ffmpeg: {pct:.0f}%")
                last_log = now

        proc.wait()
        stderr_thread.join(timeout=2)
        if proc.returncode != 0:
            tail = "\n".join("".join(stderr_lines).strip().splitlines()[-8:])
            raise RuntimeError(f"ffmpeg failed for {out_path.name}:\n{tail}")

    return out_path
