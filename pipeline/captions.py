"""Word-by-word styled .ass captions for short-form video.

The styling copies the dominant 2026 look across TikTok / Reels / Shorts:
bold sans-serif, ALL CAPS, white fill with a thick black outline, captions
in the lower-middle third, and the word being spoken highlighted (yellow
by default) with a small pop-scale animation.

ASS colors are &HAABBGGRR (alpha, blue, green, red) — reversed from hex.
"""

OUT_W, OUT_H = 1080, 1920

# Montserrat ExtraBold is the de-facto short-form caption font. If it isn't
# installed, libass substitutes the closest available bold sans — still fine.
DEFAULT_FONT = "Montserrat ExtraBold"

STYLES = {
    # White phrase, active word highlighted yellow + popped. The standard
    # "Hormozi/educational" look; the most common style across platforms.
    "highlight": {
        "font": DEFAULT_FONT, "size": 74, "uppercase": True,
        "primary": "&H00FFFFFF", "hl_color": "&H0000FFFF",   # yellow
        "outline": 6, "shadow": 2, "margin_v": 680,
        "max_words": 3, "pop": True,
    },
    # Same but green highlight — common in finance/fitness niches.
    "green": {
        "font": DEFAULT_FONT, "size": 74, "uppercase": True,
        "primary": "&H00FFFFFF", "hl_color": "&H0000FF00",   # green
        "outline": 6, "shadow": 2, "margin_v": 680,
        "max_words": 3, "pop": True,
    },
    # One big word at a time, clean white — "word pop" style for
    # fast-talking / motivational content.
    "wordpop": {
        "font": DEFAULT_FONT, "size": 88, "uppercase": True,
        "primary": "&H00FFFFFF", "hl_color": None,
        "outline": 7, "shadow": 2, "margin_v": 720,
        "max_words": 1, "pop": True,
    },
    # Old behaviour: full sentences, no word sync (fallback when the
    # transcript has no word timings).
    "sentence": {
        "font": "Arial", "size": 68, "uppercase": False,
        "primary": "&H00FFFFFF", "hl_color": None,
        "outline": 4, "shadow": 0, "margin_v": 140,
        "max_words": 0, "pop": False,
    },
}

DEFAULT_STYLE = "highlight"

# Breaks between caption groups
MAX_GROUP_SECONDS = 1.8   # don't hold one group longer than this
GAP_BREAK = 0.7           # silence longer than this starts a new group
HOLD_CAP = 0.9            # max time a group lingers after its last word


def _header(st, out_w, out_h):
    return f"""\
[Script Info]
ScriptType: v4.00+
PlayResX: {out_w}
PlayResY: {out_h}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{st['font']},{st['size']},{st['primary']},&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,{st['outline']},{st['shadow']},2,60,60,{st['margin_v']},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _fmt_time(seconds):
    cs = int(round(max(seconds, 0) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _clean(text):
    """Strip characters ASS treats as markup/line breaks."""
    return text.replace("{", "(").replace("}", ")").replace("\n", " ")


def _collect_words(segments, clip_start, clip_end):
    """All words overlapping the clip window, re-based to the clip timeline."""
    words = []
    for seg in segments:
        for w in seg.get("words") or []:
            if w["end"] <= clip_start or w["start"] >= clip_end:
                continue
            words.append({
                "start": max(w["start"], clip_start) - clip_start,
                "end": min(w["end"], clip_end) - clip_start,
                "text": _clean(w["word"]).strip(),
            })
    return [w for w in words if w["text"]]


def _group_words(words, max_words):
    """Split the word stream into caption groups of up to max_words,
    breaking early on silence gaps, punctuation, or overly long groups."""
    groups, cur = [], []
    for w in words:
        if cur:
            too_many = len(cur) >= max_words
            gap = w["start"] - cur[-1]["end"] > GAP_BREAK
            too_long = w["end"] - cur[0]["start"] > MAX_GROUP_SECONDS
            after_punct = cur[-1]["text"][-1] in ".!?,"
            if too_many or gap or too_long or after_punct:
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


def _word_events(groups, st, clip_len):
    """One Dialogue event per spoken word: the whole group is shown, the
    active word gets the highlight color and a pop-scale animation."""
    hl = st["hl_color"]
    pop = st["pop"]
    events = []
    for gi, group in enumerate(groups):
        next_group_start = groups[gi + 1][0]["start"] if gi + 1 < len(groups) else clip_len
        for i, w in enumerate(group):
            start = w["start"]
            if i + 1 < len(group):
                end = group[i + 1]["start"]
            else:  # last word: linger briefly, but never into the next group
                end = min(w["end"] + HOLD_CAP, next_group_start, clip_len)
            if end - start < 0.02:
                continue

            parts = []
            for j, other in enumerate(group):
                txt = other["text"].upper() if st["uppercase"] else other["text"]
                if j == i:
                    tags = ""
                    if hl:
                        tags += f"\\c{hl}"
                    if pop:
                        tags += "\\fscx82\\fscy82\\t(0,70,\\fscx112\\fscy112)"
                    parts.append(f"{{{tags}}}{txt}{{\\r}}" if tags else txt)
                else:
                    parts.append(txt)
            events.append((start, end, " ".join(parts)))
    return events


def _sentence_events(segments, clip_start, clip_end, st):
    """Legacy full-sentence captions (also the no-word-timings fallback)."""
    events = []
    for seg in segments:
        if seg["end"] <= clip_start or seg["start"] >= clip_end:
            continue
        s = max(seg["start"], clip_start) - clip_start
        e = min(seg["end"], clip_end) - clip_start
        if e - s < 0.2:
            continue
        text = _clean(seg["text"])
        if st["uppercase"]:
            text = text.upper()
        events.append((s, e, text))
    return events


def _karaoke_line_events(segments, clip_start, clip_end, st):
    """Line-by-line captions: the whole lyric line is shown at once, with
    the currently-sung word highlighted — the classic lyric-video look."""
    hl = st["hl_color"]
    clip_len = clip_end - clip_start
    segs = [s for s in segments if s["end"] > clip_start and s["start"] < clip_end]

    events = []
    for si, seg in enumerate(segs):
        words = [w for w in (seg.get("words") or [])
                 if w["end"] > clip_start and w["start"] < clip_end]
        if not words:
            continue
        rebased = [{
            "start": max(w["start"], clip_start) - clip_start,
            "end": min(w["end"], clip_end) - clip_start,
            "text": _clean(w["word"]).strip(),
        } for w in words]

        next_line_start = clip_len
        if si + 1 < len(segs):
            nxt_words = [w for w in (segs[si + 1].get("words") or [])
                         if w["end"] > clip_start and w["start"] < clip_end]
            if nxt_words:
                next_line_start = max(nxt_words[0]["start"], clip_start) - clip_start

        line_end = min(rebased[-1]["end"] + HOLD_CAP, next_line_start, clip_len)

        for i, w in enumerate(rebased):
            start = w["start"]
            end = rebased[i + 1]["start"] if i + 1 < len(rebased) else line_end
            if end - start < 0.02:
                continue
            parts = []
            for j, other in enumerate(rebased):
                txt = other["text"].upper() if st["uppercase"] else other["text"]
                if j == i and hl:
                    parts.append(f"{{\\c{hl}}}{txt}{{\\r}}")
                else:
                    parts.append(txt)
            events.append((start, end, " ".join(parts)))
    return events


def write_ass(segments, clip_start, clip_end, path, style=DEFAULT_STYLE, resolution=None):
    """Write styled captions for the clip window to `path`.

    `style` is either a name looked up in STYLES, or a style dict passed
    directly (used by pipeline/lyric_video.py, whose LYRIC_STYLES live in
    a separate dict so the two features' style vocabularies don't mix).

    Returns the number of caption events written.
    """
    st = style if isinstance(style, dict) else STYLES.get(style, STYLES[DEFAULT_STYLE])
    out_w, out_h = resolution or (OUT_W, OUT_H)
    clip_len = clip_end - clip_start

    if st.get("mode") == "karaoke_line":
        events = _karaoke_line_events(segments, clip_start, clip_end, st)
        mode = "karaoke-line"
    else:
        if st["max_words"] > 0:
            words = _collect_words(segments, clip_start, clip_end)
        else:
            words = []

        if words:
            groups = _group_words(words, st["max_words"])
            events = _word_events(groups, st, clip_len)
            mode = "word-by-word"
        else:
            # no word timings available — fall back to sentence-level captions
            events = _sentence_events(segments, clip_start, clip_end, st)
            mode = "sentence-level"

    with open(path, "w", encoding="utf-8") as f:
        f.write(_header(st, out_w, out_h))
        for s, e, text in events:
            f.write(
                f"Dialogue: 0,{_fmt_time(s)},{_fmt_time(e)},Default,,0,0,0,,{text}\n"
            )
    return len(events), mode
