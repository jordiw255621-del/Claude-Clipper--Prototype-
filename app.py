"""ClipApp — local long-form → short-form clipping tool.

Flask server + job state. No AI API calls: the app builds a prompt,
copies it to the clipboard, and waits for the user to paste Claude's
JSON response back in.
"""

import json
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
    print("\nClipApp starting — checking dependencies (Whisper/PyTorch load "
          "takes ~15-60s, hang tight)...", flush=True)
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

from pipeline import build_prompt, captions, cut_and_reframe, lyric_video, parse_response, transcribe, uploader  # noqa: E402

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
        "caption_style": captions.DEFAULT_STYLE,
        "trim_pauses": False,
        "output_dir": None,       # per-job subdir under OUTPUT_DIR
        "clips": [],              # filled after cutting; each gets "uploads"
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

        prompt, warning = build_prompt.build_prompt(segments, duration)
        if warning:
            log(warning)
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
            caption_style = job["caption_style"]
            trim_pauses = job["trim_pauses"]
            job_dir = Path(job["output_dir"])

        job_dir.mkdir(parents=True, exist_ok=True)
        set_stage("cutting", f"Cutting {len(clips)} clips...")
        results = []
        for i, clip in enumerate(clips, 1):
            log(f"Cutting clip {i} of {len(clips)}: \"{clip['slug']}\" "
                f"({clip['start']:.0f}s–{clip['end']:.0f}s)...")
            out_name = f"clip_{i:02d}_{clip['slug']}.mp4"
            out_path = job_dir / out_name
            cut_and_reframe.cut_and_reframe(
                src=video_path,
                start=clip["start"],
                end=clip["end"],
                segments=segments,
                out_path=out_path,
                log=log,
                caption_style=caption_style,
                trim_pauses=trim_pauses,
            )
            rel_file = str(out_path.relative_to(OUTPUT_DIR))
            result = {**clip, "file": rel_file, "uploads": {}}
            (job_dir / f"{out_name}.json").write_text(json.dumps(result, indent=2))
            results.append(result)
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

    style = request.form.get("caption_style", captions.DEFAULT_STYLE)
    if style not in captions.STYLES:
        style = captions.DEFAULT_STYLE

    trim_pauses = request.form.get("trim_pauses") in ("1", "true", "on")

    safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in f.filename)
    dest = UPLOAD_DIR / f"{int(time.time())}_{safe_name}"
    f.save(dest)
    job_dir = OUTPUT_DIR / f"{int(time.time())}_{Path(safe_name).stem[:40]}"
    with _lock:
        job["video_path"] = str(dest)
        job["caption_style"] = style
        job["trim_pauses"] = trim_pauses
        job["output_dir"] = str(job_dir)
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


def _run_upload(clip_index, platform):
    with _lock:
        clip = job["clips"][clip_index]
        video_path = OUTPUT_DIR / clip["file"]
        clip["uploads"][platform] = {"state": "uploading", "detail": ""}
    try:
        result = uploader.upload(platform, video_path, clip, log=log)
        with _lock:
            job["clips"][clip_index]["uploads"][platform] = {
                "state": "done", "detail": result}
        log(f"Upload finished: {clip['file']} → {platform}")
    except Exception as e:
        with _lock:
            job["clips"][clip_index]["uploads"][platform] = {
                "state": "error", "detail": str(e)}
        log(f"Upload failed ({platform}): {e}")


@app.get("/api/platforms")
def api_platforms():
    """Which platforms have credentials configured."""
    try:
        return jsonify(uploader.configured_platforms())
    except uploader.UploadError as e:
        return jsonify({"error": str(e)}), 500


@app.post("/api/upload")
def api_upload():
    """Upload one clip (or all clips) to the selected platforms."""
    body = request.get_json(silent=True) or {}
    platforms = body.get("platforms") or []
    clip_index = body.get("clip_index")  # None/-1 = all clips

    with _lock:
        n_clips = len(job["clips"])
    if n_clips == 0:
        return jsonify({"error": "No finished clips to upload."}), 400
    if not platforms:
        return jsonify({"error": "No platforms selected."}), 400

    indices = range(n_clips) if clip_index in (None, -1) else [int(clip_index)]
    started = 0
    for i in indices:
        if not (0 <= i < n_clips):
            continue
        for p in platforms:
            with _lock:
                state = job["clips"][i]["uploads"].get(p, {}).get("state")
            if state == "uploading":
                continue  # already running
            threading.Thread(target=_run_upload, args=(i, p), daemon=True).start()
            started += 1
    return jsonify({"ok": True, "started": started})


@app.post("/api/reset")
def api_reset():
    global job
    with _lock:
        job = _fresh_job()
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Lyric video job state — kept separate from the clip-pipeline `job` dict.
# The two features have different stage vocabularies (no "paste Claude's
# JSON" step here — Whisper's transcript IS the lyrics, at most reviewed/
# edited in-app), so mixing them into one dict would make /api/status and
# the frontend's stage-switch harder to extend safely.
# ---------------------------------------------------------------------------

_lyric_lock = threading.Lock()


def _fresh_lyric_job():
    return {
        "stage": "idle",       # idle | transcribing | awaiting_review | rendering | done | error
        "message": "",
        "log": [],
        "mp3_path": None,
        "output_dir": None,
        "segments": [],
        "duration": 0,
        "transcript_text": "",  # editable transcript shown during awaiting_review
        "background": "solid",
        "bg_color": None,
        "image_path": None,
        "caption_style": lyric_video.DEFAULT_LYRIC_STYLE,
        "out_file": None,       # relative path under OUTPUT_DIR once done
        "error": None,
    }


lyric_job = _fresh_lyric_job()


def log_lyric(message):
    with _lyric_lock:
        lyric_job["message"] = message
        lyric_job["log"].append({"t": time.strftime("%H:%M:%S"), "msg": message})
    print(f"[{time.strftime('%H:%M:%S')}] [lyric] {message}")


def set_stage_lyric(stage, message=None):
    with _lyric_lock:
        lyric_job["stage"] = stage
    if message:
        log_lyric(message)


def fail_lyric(exc):
    traceback.print_exc()
    with _lyric_lock:
        lyric_job["stage"] = "error"
        lyric_job["error"] = f"{type(exc).__name__}: {exc}"
    log_lyric(f"Error: {exc}")


def stage_lyric_transcribe(mp3_path):
    try:
        set_stage_lyric("transcribing", "Transcribing lyrics (Whisper isn't "
                         "always accurate on sung vocals — you'll get a "
                         "chance to fix it before rendering)...")
        segments, duration = transcribe.transcribe(mp3_path, log=log_lyric)
        log_lyric(f"Transcription done: {len(segments)} lines, {duration:.0f}s.")
        transcript_text = "\n".join(s["text"].strip() for s in segments)
        with _lyric_lock:
            lyric_job["segments"] = segments
            lyric_job["duration"] = duration
            lyric_job["transcript_text"] = transcript_text
        set_stage_lyric(
            "awaiting_review",
            "Review the transcript below and fix any misheard lyrics, then hit Render.",
        )
    except Exception as e:
        fail_lyric(e)


def _apply_line_corrections(segments, corrected_text):
    """Map user-corrected lyric lines back onto Whisper's original word
    timings by position — a naive but good-enough substitution when the
    words are mostly right but a few were misheard."""
    lines = corrected_text.split("\n")
    new_segments = []
    for seg, line in zip(segments, lines):
        orig_words = seg.get("words") or []
        words_text = line.strip().split()
        if not words_text or not orig_words:
            new_segments.append(seg)
            continue
        new_words = []
        for i, text in enumerate(words_text):
            ow = orig_words[min(i, len(orig_words) - 1)]
            new_words.append({"start": ow["start"], "end": ow["end"], "word": text})
        new_segments.append({
            "start": seg["start"], "end": seg["end"],
            "text": line.strip(), "words": new_words,
        })
    return new_segments


def stage_lyric_render(background, bg_color, image_path, caption_style, corrected_text):
    try:
        with _lyric_lock:
            mp3_path = lyric_job["mp3_path"]
            segments = lyric_job["segments"]
            job_dir = Path(lyric_job["output_dir"])

        if corrected_text is not None:
            segments = _apply_line_corrections(segments, corrected_text)

        job_dir.mkdir(parents=True, exist_ok=True)
        set_stage_lyric("rendering", "Rendering lyric video...")
        out_path = job_dir / "lyric_video.mp4"
        lyric_video.render(
            mp3_path, segments, out_path,
            background=background, caption_style=caption_style,
            bg_color=bg_color, image_path=image_path, log=log_lyric,
        )
        rel_file = str(out_path.relative_to(OUTPUT_DIR))
        with _lyric_lock:
            lyric_job["out_file"] = rel_file
        set_stage_lyric("done", "Lyric video finished. File is in ./output/")
    except Exception as e:
        fail_lyric(e)


@app.post("/api/lyricvideo/process")
def api_lyricvideo_process():
    global lyric_job
    f = request.files.get("mp3")
    if f is None or f.filename == "":
        return jsonify({"error": "No mp3 file received."}), 400
    if not f.filename.lower().endswith(".mp3"):
        return jsonify({"error": "Please upload an .mp3 file."}), 400

    with _lyric_lock:
        if lyric_job["stage"] in ("transcribing", "rendering"):
            return jsonify({"error": "A lyric video job is already running."}), 409
        lyric_job = _fresh_lyric_job()

    background = request.form.get("background", "solid")
    if background not in lyric_video.BACKGROUNDS:
        background = "solid"
    bg_color = request.form.get("bg_color") or None
    caption_style = request.form.get("caption_style", lyric_video.DEFAULT_LYRIC_STYLE)
    if caption_style not in lyric_video.LYRIC_STYLES:
        caption_style = lyric_video.DEFAULT_LYRIC_STYLE

    image_path = None
    if background in ("image", "image_blurred"):
        img = request.files.get("image")
        if img is None or img.filename == "":
            return jsonify({"error": "This background style needs an image upload."}), 400
        safe_img = "".join(c if c.isalnum() or c in "._-" else "_" for c in img.filename)
        img_dest = UPLOAD_DIR / f"{int(time.time())}_{safe_img}"
        img.save(img_dest)
        image_path = str(img_dest)

    safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in f.filename)
    dest = UPLOAD_DIR / f"{int(time.time())}_{safe_name}"
    f.save(dest)
    job_dir = OUTPUT_DIR / f"{int(time.time())}_lyric_{Path(safe_name).stem[:40]}"
    with _lyric_lock:
        lyric_job["mp3_path"] = str(dest)
        lyric_job["output_dir"] = str(job_dir)
        lyric_job["background"] = background
        lyric_job["bg_color"] = bg_color
        lyric_job["image_path"] = image_path
        lyric_job["caption_style"] = caption_style
    log_lyric(f"Saved upload to {dest.relative_to(BASE_DIR)}")

    threading.Thread(target=stage_lyric_transcribe, args=(dest,), daemon=True).start()
    return jsonify({"ok": True})


@app.get("/api/lyricvideo/status")
def api_lyricvideo_status():
    with _lyric_lock:
        return jsonify({
            "stage": lyric_job["stage"],
            "message": lyric_job["message"],
            "log": lyric_job["log"][-100:],
            "transcript_text": (
                lyric_job["transcript_text"] if lyric_job["stage"] == "awaiting_review" else None
            ),
            "out_file": lyric_job["out_file"],
            "error": lyric_job["error"],
        })


@app.post("/api/lyricvideo/review")
def api_lyricvideo_review():
    """User submitted the (possibly corrected) transcript; start rendering."""
    text = (request.get_json(silent=True) or {}).get("text", "")
    with _lyric_lock:
        if lyric_job["stage"] != "awaiting_review":
            return jsonify({"error": "Not currently waiting for a transcript review."}), 409
        background = lyric_job["background"]
        bg_color = lyric_job["bg_color"]
        image_path = lyric_job["image_path"]
        caption_style = lyric_job["caption_style"]

    threading.Thread(
        target=stage_lyric_render,
        args=(background, bg_color, image_path, caption_style, text),
        daemon=True,
    ).start()
    return jsonify({"ok": True})


@app.post("/api/lyricvideo/reset")
def api_lyricvideo_reset():
    global lyric_job
    with _lyric_lock:
        lyric_job = _fresh_lyric_job()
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


APP_VERSION = "3.0 (viral-score ranking, pause trimming, lyric videos)"

if __name__ == "__main__":
    port = _pick_port()
    if port != 5000:
        print("\n(Port 5000 is taken — usually macOS AirPlay Receiver "
              "OR another copy of ClipApp still running. If captions/features "
              "look outdated, quit other ClipApp terminals: pkill -f app.py)")
    print(f"\nClipApp {APP_VERSION}")
    print(f"ClipApp running →  http://localhost:{port}\n")
    # threaded=True so status polling works while the pipeline runs
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
