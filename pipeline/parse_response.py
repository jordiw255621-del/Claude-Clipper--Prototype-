"""Parses the user's pasted Claude response into clip data.

Tolerant of extra prose, markdown code fences, and slightly different
JSON shapes. Raises ParseError with a human-readable message on failure —
the caller shows it in the UI and lets the user re-paste.
"""

import json
import re


class ParseError(ValueError):
    pass


_PROMPT_MARKERS = ("TRANSCRIPT:", "Respond with ONLY a JSON object")


def _extract_json(text):
    """Pull a JSON object/array out of arbitrary pasted text."""
    text = text.strip()
    if not text:
        raise ParseError("The paste box is empty — paste Claude's JSON response.")

    if all(marker in text for marker in _PROMPT_MARKERS):
        raise ParseError(
            "That looks like the prompt itself, not Claude's reply. Paste the "
            "prompt into your Claude Pro chat, wait for its JSON answer, then "
            "copy THAT and paste it here instead."
        )

    # 1. Maybe it's already clean JSON
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 2. Try fenced code blocks: ```json ... ```
    for m in re.finditer(r"```(?:json)?\s*(.*?)```", text, re.DOTALL):
        try:
            return json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            continue

    # 3. Scan for balanced {...} or [...] blocks and try each
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = text.find(open_ch)
        while start != -1:
            depth = 0
            in_str = False
            escape = False
            for i in range(start, len(text)):
                c = text[i]
                if in_str:
                    if escape:
                        escape = False
                    elif c == "\\":
                        escape = True
                    elif c == '"':
                        in_str = False
                elif c == '"':
                    in_str = True
                elif c == open_ch:
                    depth += 1
                elif c == close_ch:
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(text[start : i + 1])
                        except json.JSONDecodeError:
                            break
            start = text.find(open_ch, start + 1)

    raise ParseError(
        "Couldn't find valid JSON in what you pasted. Make sure you copied "
        "Claude's whole JSON response (it should contain a \"clips\" list). "
        "Fix the paste and hit Continue again."
    )


def _parse_timestamp(value, field, index):
    """Accept 90, 90.5, '90', '1:30', '01:30.5', or '1:02:30'."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        value = value.strip()
        if re.fullmatch(r"[Mm]+:?[Ss]*", value):
            raise ParseError(
                f"Clip {index}: \"{field}\" is still the placeholder text "
                f"{value!r} from the prompt template — this doesn't look like "
                f"Claude's actual reply. Make sure you pasted its JSON answer, "
                f"not the prompt."
            )
        try:
            return float(value)
        except ValueError:
            pass
        parts = value.split(":")
        if 2 <= len(parts) <= 3:
            try:
                nums = [float(p) for p in parts]
            except ValueError:
                nums = None
            if nums is not None:
                secs = 0.0
                for n in nums:
                    secs = secs * 60 + n
                return secs
    raise ParseError(
        f"Clip {index}: couldn't read \"{field}\" timestamp ({value!r}). "
        f"Expected something like \"1:30\" or seconds."
    )


def _slugify(text, fallback):
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:30]
    return slug or fallback


def parse_clips(text, video_duration=0):
    data = _extract_json(text)

    if isinstance(data, list):
        raw_clips = data
    elif isinstance(data, dict):
        raw_clips = data.get("clips")
        if raw_clips is None:
            # tolerate a single clip object at the top level
            if "start" in data and "end" in data:
                raw_clips = [data]
            else:
                raise ParseError(
                    "Found JSON, but no \"clips\" list inside it. "
                    "Check that you copied the right response."
                )
    else:
        raise ParseError("Found JSON, but it isn't an object or a list of clips.")

    if not isinstance(raw_clips, list) or not raw_clips:
        raise ParseError("The \"clips\" list is empty or not a list.")

    clips = []
    for i, raw in enumerate(raw_clips, 1):
        if not isinstance(raw, dict):
            raise ParseError(f"Clip {i} isn't a JSON object.")
        if "start" not in raw or "end" not in raw:
            raise ParseError(f"Clip {i} is missing \"start\" or \"end\".")

        start = _parse_timestamp(raw["start"], "start", i)
        end = _parse_timestamp(raw["end"], "end", i)
        if end <= start:
            raise ParseError(
                f"Clip {i}: end ({raw['end']}) is not after start ({raw['start']})."
            )
        if video_duration and start >= video_duration:
            raise ParseError(
                f"Clip {i}: start ({raw['start']}) is past the end of the video."
            )
        if video_duration:
            end = min(end, video_duration)

        clip_len = end - start
        if not (15 <= clip_len <= 65):
            raise ParseError(
                f"Clip {i}: is {clip_len:.0f}s long, but clips must be "
                f"between 15 and 60 seconds. Ask Claude to fix the "
                f"start/end timestamps, then paste the new response."
            )

        virality_score = raw.get("virality_score")
        try:
            virality_score = float(virality_score) if virality_score is not None else None
        except (TypeError, ValueError):
            virality_score = None

        clips.append({
            "start": start,
            "end": end,
            "slug": _slugify(raw.get("slug", ""), f"clip-{i}"),
            "ig_caption": str(raw.get("ig_caption", "")).strip(),
            "yt_title": str(raw.get("yt_title", "")).strip(),
            "yt_description": str(raw.get("yt_description", "")).strip(),
            "tt_caption": str(raw.get("tt_caption", raw.get("ig_caption", ""))).strip(),
            "virality_score": virality_score,
            "why": str(raw.get("why", "")).strip(),
        })

    _check_overlaps(clips)
    return clips


def _check_overlaps(clips, max_overlap_frac=0.5):
    """Flag clips whose ranges overlap by more than half the shorter clip's
    length — usually means Claude picked near-duplicate moments."""
    for i in range(len(clips)):
        for j in range(i + 1, len(clips)):
            a, b = clips[i], clips[j]
            overlap = min(a["end"], b["end"]) - max(a["start"], b["start"])
            if overlap <= 0:
                continue
            shorter = min(a["end"] - a["start"], b["end"] - b["start"])
            if overlap > shorter * max_overlap_frac:
                raise ParseError(
                    f"Clips {i + 1} and {j + 1} overlap heavily (both around "
                    f"{a['start']:.0f}s-{a['end']:.0f}s and "
                    f"{b['start']:.0f}s-{b['end']:.0f}s) — ask Claude to pick "
                    f"more distinct moments, then paste the new response."
                )
