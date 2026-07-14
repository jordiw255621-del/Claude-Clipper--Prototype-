"""Local transcription with openai-whisper (small model)."""

import threading
import time

_model = None


def _get_model(log):
    global _model
    if _model is None:
        import whisper
        log("Loading Whisper 'small' model...")
        _model = whisper.load_model("small")
    return _model


def transcribe(video_path, log=print):
    """Transcribe a video file.

    Returns (segments, duration_seconds) where segments is a list of
    {"start": float, "end": float, "text": str}.
    """
    model = _get_model(log)
    log("Transcribing audio (this can take a few minutes for long videos)...")

    # whisper.transcribe() blocks with no progress callback, so it runs on a
    # worker thread while we log a heartbeat — otherwise the terminal goes
    # silent for minutes on longer videos and looks hung.
    outcome = {}

    def _run():
        try:
            # fp16=False: we're on CPU; avoids a warning and occasional NaN issues
            # word_timestamps=True: per-word timings for word-by-word captions
            outcome["result"] = model.transcribe(
                str(video_path), fp16=False, verbose=False, word_timestamps=True,
            )
        except Exception as e:
            outcome["error"] = e

    t0 = time.time()
    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    while worker.is_alive():
        worker.join(timeout=8)
        if worker.is_alive():
            log(f"  ...still transcribing ({time.time() - t0:.0f}s elapsed)")

    if "error" in outcome:
        raise outcome["error"]
    result = outcome["result"]

    segments = [
        {
            "start": float(s["start"]),
            "end": float(s["end"]),
            "text": s["text"].strip(),
            "words": [
                {
                    "start": float(w["start"]),
                    "end": float(w["end"]),
                    "word": w["word"].strip(),
                }
                for w in s.get("words", [])
                if w["word"].strip()
            ],
        }
        for s in result["segments"]
        if s["text"].strip()
    ]
    duration = segments[-1]["end"] if segments else 0.0
    return segments, duration
