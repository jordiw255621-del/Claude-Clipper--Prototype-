"""Builds a trimmed-timeline edit plan from Whisper's word timestamps.

Excises long dead-air gaps and isolated filler words ("um"/"uh") so clips
play tighter, without touching captions.py or face_track.py — they only
ever receive an already-remapped, gap-free timeline via remap_segments()/
remap_keyframes(), so they need no awareness that trimming happened.
"""

import re

MIN_GAP = 0.6      # a silence longer than this becomes an excised span
PAD = 0.12         # keep this much buffer around real speech at a cut edge
_FILLER_RE = re.compile(r"^(um+|uh+|erm+|hm+)$", re.IGNORECASE)


def build_cut_segments(segments, clip_start, clip_end, min_gap=MIN_GAP):
    """Return keep-spans (clip-local seconds, 0 = clip_start) covering all
    real speech in [clip_start, clip_end), excising dead-air gaps longer
    than min_gap and isolated filler words. Returns a single span covering
    the whole clip if there's nothing worth trimming."""
    clip_len = clip_end - clip_start
    words = []
    for seg in segments:
        for w in seg.get("words") or []:
            if w["end"] <= clip_start or w["start"] >= clip_end:
                continue
            words.append({
                "start": max(w["start"], clip_start) - clip_start,
                "end": min(w["end"], clip_end) - clip_start,
                "text": w["word"].strip(),
            })

    if not words:
        return [(0.0, clip_len)]

    speech = [w for w in words if not _FILLER_RE.match(w["text"].strip(".,!? "))]
    if not speech:
        return [(0.0, clip_len)]

    keep = []
    span_start = max(speech[0]["start"] - PAD, 0.0)
    span_end = speech[0]["end"] + PAD
    for w in speech[1:]:
        if w["start"] - span_end > min_gap:
            keep.append((span_start, span_end))
            span_start = max(w["start"] - PAD, 0.0)
        span_end = w["end"] + PAD
    keep.append((span_start, span_end))

    merged = []
    for a, b in keep:
        b = min(b, clip_len)
        if b <= a:
            continue
        if merged and a <= merged[-1][1] + 1e-6:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))

    if not merged:
        return [(0.0, clip_len)]
    # never chop the very start (the hook) or very end (the payoff) of the clip
    merged[0] = (0.0, merged[0][1])
    merged[-1] = (merged[-1][0], clip_len)
    return merged


def total_duration(keep_spans):
    return sum(b - a for a, b in keep_spans)


def _remap_time(t, keep_spans):
    """Map a clip-local time through keep_spans onto the trimmed timeline.
    Returns None if t falls inside an excised gap."""
    offset = 0.0
    for a, b in keep_spans:
        if t < a:
            return None
        if t <= b:
            return offset + (t - a)
        offset += b - a
    return None


def remap_segments(segments, clip_start, clip_end, keep_spans):
    """Rebase segment/word timestamps from the original clip window onto
    the trimmed timeline. Returns segments in the shape captions.write_ass
    expects, ready to be called with clip_start=0."""
    out = []
    for seg in segments:
        if seg["end"] <= clip_start or seg["start"] >= clip_end:
            continue
        words = []
        for w in seg.get("words") or []:
            if w["end"] <= clip_start or w["start"] >= clip_end:
                continue
            local_start = max(w["start"], clip_start) - clip_start
            local_end = min(w["end"], clip_end) - clip_start
            new_start = _remap_time(local_start, keep_spans)
            new_end = _remap_time(local_end, keep_spans)
            if new_start is None or new_end is None or new_end <= new_start:
                continue
            words.append({"start": new_start, "end": new_end, "word": w["word"]})
        if not words:
            continue
        out.append({
            "start": words[0]["start"],
            "end": words[-1]["end"],
            "text": seg["text"],
            "words": words,
        })
    return out


def remap_keyframes(keyframes, keep_spans):
    """Rebase face-tracking crop keyframes (t_rel, cx, cy) onto the trimmed
    timeline, dropping any that fall inside an excised gap."""
    out = []
    for t, cx, cy in keyframes:
        new_t = _remap_time(t, keep_spans)
        if new_t is None:
            continue
        out.append((new_t, cx, cy))
    return out


def build_select_expr(keep_spans):
    """ffmpeg select-filter boolean expression keeping only the given
    clip-local [a, b) spans."""
    return "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in keep_spans)
