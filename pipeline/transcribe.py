"""Local transcription with openai-whisper (small model)."""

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
    # fp16=False: we're on CPU; avoids a warning and occasional NaN issues
    result = model.transcribe(str(video_path), fp16=False, verbose=False)

    segments = [
        {
            "start": float(s["start"]),
            "end": float(s["end"]),
            "text": s["text"].strip(),
        }
        for s in result["segments"]
        if s["text"].strip()
    ]
    duration = segments[-1]["end"] if segments else 0.0
    return segments, duration
