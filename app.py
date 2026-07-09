"""ClipApp — local long-form → short-form clipping tool.

Flask server + job state. No AI API calls: the app builds a prompt,
copies it to the clipboard, and waits for the user to paste Claude's
JSON response back in.
"""

import sys
import threading
import time
import traceback
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "output"


# ---------------------------------------------------------------------------
# Dependency check (run before heavy imports so we can print clean errors)
# ---------------------------------------------------------------------------

def check_dependencies():
    problems = []
    warnings = []

    for module, pip_name in [
        ("whisper", "openai-whisper"),
        ("cv2", "opencv-python"),
        ("pyperclip", "pyperclip"),
        ("flask", "flask"),
    ]:
        try:
            __import__(module)
        except ImportError:
            problems.append(
                f"Python package '{pip_name}' is missing.\n"
                f"    Install it with:  pip install {pip_name}\n"
                f"    (or run:  pip install -r requirements.txt )"
            )

    if not problems:
        # only importable once the packages above exist
        from pipeline.cut_and_reframe import find_ffmpeg
        ffmpeg_bin, has_subs = find_ffmpeg()
        if ffmpeg_bin is None:
            problems.append(
                "ffmpeg is not installed.\n"
                "    Install it with:  brew install ffmpeg-full\n"
                "    (the plain 'ffmpeg' formula lacks libass, which is needed\n"
                "     for subtitle burn-in)"
            )
        elif not has_subs:
            warnings.append(
                f"Your ffmpeg ({ffmpeg_bin}) was built without libass, so\n"
                "    clips will have NO burned-in subtitles.\n"
                "    Fix with:  brew install ffmpeg-full"
            )

    if problems:
        print("\n" + "=" * 60)
        print("ClipApp cannot start — missing dependencies:\n")
        for p in problems:
            print("  * " + p + "\n")
        print("Make sure your virtual environment is activated:")
        print("    source venv/bin/activate")
        print("=" * 60 + "\n")
        sys.exit(1)

    for w in warnings:
        print("\n  WARNING: " + w + "\n")


check_dependencies()

from flask import Flask, jsonify, request, send_from_directory  # noqa: E402
import pyperclip  # noqa: E402

from pipeline import build_prompt, cut_and_reframe, parse_response, transcribe  # noqa: E402

app = Flask(__name__, static_folder="static", static_url_path="")

UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)


# ---------------------------------------------------------------------------
# Job state (single job at a time — this is a personal tool)
# ---------------------------------------------------------------------------

_lock = threading.Lock()

def _fresh_job():
    return {
        "stage": "idle",          # idle | transcribing | awaiting_paste | cutting | done | error
        "message": "",
        "log": [],
        "prompt": None,
        "video_path": None,
        "video_duration": 0,
        "segments": [],
        "clips": [],              # filled after cutting
        "paste_error": None,      # last error from a bad paste (non-fatal)
        "error": None,            # fatal pipeline error
    }

job = _fresh_job()


def log(message):
    with _lock:
        job["message"] = message
        job["log"].append({"t": time.strftime("%H:%M:%S"), "msg": message})
    print(f"[{time.strftime('%H:%M:%S')}] {message}")


def set_stage(stage, message=None):
    with _lock:
        job["stage"] = stage
    if message:
        log(message)


def fail(exc):
    traceback.print_exc()
    with _lock:
        job["stage"] = "error"
        job["error"] = f"{type(exc).__name__}: {exc}"
    log(f"Error: {exc}")


# ---------------------------------------------------------------------------
# Pipeline stages (run in background threads)
# ---------------------------------------------------------------------------

def stage_transcribe(video_path):
    try:
        set_stage("transcribing", "Loading Whisper model (small) — first run downloads ~460 MB...")
        segments, duration = transcribe.transcribe(video_path, log=log)
        log(f"Transcription done: {len(segments)} segments, {duration:.0f}s of video.")

        prompt = build_prompt.build_prompt(segments, duration)
        with _lock:
            job["segments"] = segments
            job["video_duration"] = duration
            job["prompt"] = prompt

        try:
            pyperclip.copy(prompt)
            log("Prompt copied to clipboard.")
        except Exception as e:
            log(f"Could not access clipboard ({e}) — use the 'Copy prompt' button instead.")

        set_stage(
            "awaiting_paste",
            "Prompt copied. Paste it into your Claude Pro chat, copy the JSON response, and paste it below.",
        )
    except Exception as e:
        fail(e)


def stage_cut(clips):
    try:
        with _lock:
            video_path = job["video_path"]
            segments = job["segments"]

        set_stage("cutting", f"Cutting {len(clips)} clips...")
        results = []
        for i, clip in enumerate(clips, 1):
            log(f"Cutting clip {i} of {len(clips)}: \"{clip['slug']}\" "
                f"({clip['start']:.0f}s–{clip['end']:.0f}s)...")
            out_name = f"clip_{i:02d}_{clip['slug']}.mp4"
            out_path = OUTPUT_DIR / out_name
            cut_and_reframe.cut_and_reframe(
                src=video_path,
                start=clip["start"],
                end=clip["end"],
                segments=segments,
                out_path=out_path,
                log=log,
            )
            results.append({**clip, "file": out_name})
            with _lock:
                job["clips"] = list(results)

        set_stage("done", f"All {len(results)} clips finished. Files are in ./output/")
    except Exception as e:
        fail(e)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    return send_from_directory("static", "index.html")


@app.post("/api/process")
def api_process():
    global job
    f = request.files.get("video")
    if f is None or f.filename == "":
        return jsonify({"error": "No video file received."}), 400
    if not f.filename.lower().endswith((".mp4", ".mov", ".m4v")):
        return jsonify({"error": "Please upload an .mp4 (or .mov/.m4v) file."}), 400

    with _lock:
        if job["stage"] in ("transcribing", "cutting"):
            return jsonify({"error": "A job is already running."}), 409
        job = _fresh_job()

    safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in f.filename)
    dest = UPLOAD_DIR / f"{int(time.time())}_{safe_name}"
    f.save(dest)
    with _lock:
        job["video_path"] = str(dest)
    log(f"Saved upload to {dest.relative_to(BASE_DIR)}")

    threading.Thread(target=stage_transcribe, args=(dest,), daemon=True).start()
    return jsonify({"ok": True})


@app.get("/api/status")
def api_status():
    with _lock:
        return jsonify({
            "stage": job["stage"],
            "message": job["message"],
            "log": job["log"][-100:],
            "prompt": job["prompt"] if job["stage"] == "awaiting_paste" else None,
            "clips": job["clips"],
            "paste_error": job["paste_error"],
            "error": job["error"],
        })


@app.post("/api/response")
def api_response():
    """User pasted Claude's JSON response. Parse it; on success start cutting."""
    text = (request.get_json(silent=True) or {}).get("text", "")
    with _lock:
        if job["stage"] != "awaiting_paste":
            return jsonify({"error": "Not currently waiting for a pasted response."}), 409
        duration = job["video_duration"]

    try:
        clips = parse_response.parse_clips(text, video_duration=duration)
    except parse_response.ParseError as e:
        with _lock:
            job["paste_error"] = str(e)
        return jsonify({"error": str(e)}), 400

    with _lock:
        job["paste_error"] = None
    log(f"Parsed {len(clips)} clips from pasted response.")
    threading.Thread(target=stage_cut, args=(clips,), daemon=True).start()
    return jsonify({"ok": True, "count": len(clips)})


@app.post("/api/copy_prompt")
def api_copy_prompt():
    """Re-copy the prompt to the clipboard (fallback if the auto-copy failed)."""
    with _lock:
        prompt = job["prompt"]
    if not prompt:
        return jsonify({"error": "No prompt available yet."}), 400
    try:
        pyperclip.copy(prompt)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": f"Clipboard unavailable: {e}"}), 500


@app.post("/api/reset")
def api_reset():
    global job
    with _lock:
        job = _fresh_job()
    return jsonify({"ok": True})


@app.get("/output/<path:name>")
def serve_output(name):
    return send_from_directory(OUTPUT_DIR, name, conditional=True)


def _pick_port():
    """Prefer 5000, but macOS AirPlay Receiver often occupies it."""
    import socket
    for port in (5000, 5001, 5050):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 5000  # let Flask report the bind error


if __name__ == "__main__":
    port = _pick_port()
    if port != 5000:
        print("\n(Port 5000 is taken — usually macOS AirPlay Receiver. "
              "Disable it in System Settings > General > AirDrop & Handoff, "
              "or just use the port below.)")
    print(f"\nClipApp running →  http://localhost:{port}\n")
    # threaded=True so status polling works while the pipeline runs
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
