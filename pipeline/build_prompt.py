"""Builds the copy-paste prompt for Claude from the timestamped transcript."""


def fmt_ts(seconds):
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


PROMPT_TEMPLATE = """\
You are a short-form video editor. Below is the timestamped transcript of a \
long-form video ({duration} long). Identify the 5 best standalone clips for \
Instagram Reels and YouTube Shorts.

Rules for picking clips:
- Each clip must be 30-60 seconds long.
- The first 3 seconds must contain a strong hook (a bold claim, question, or \
surprising statement) — the clip should start right at that moment.
- Each clip must make complete sense on its own, with no context from the \
rest of the video. Don't start or end mid-thought.
- Start and end on natural sentence boundaries from the transcript.
- Prefer moments with emotion, specificity, contrarian takes, numbers, or \
clear payoffs.

For each clip, also write:
- "ig_caption": an Instagram Reels caption — 1-2 punchy sentences, then 3-5 \
relevant hashtags.
- "yt_title": a YouTube Shorts title, UNDER 60 characters, curiosity-driven \
but not clickbait-dishonest.
- "yt_description": a 1-3 sentence YouTube Shorts description.
- "slug": a short filename-safe label for the clip (lowercase, hyphens, \
max 30 chars, e.g. "why-most-startups-fail").

Respond with ONLY a JSON object in exactly this shape — no commentary, no \
markdown, no text before or after the JSON:

{{
  "clips": [
    {{
      "start": "M:SS",
      "end": "M:SS",
      "slug": "short-label",
      "ig_caption": "Caption text. #hashtag1 #hashtag2 #hashtag3",
      "yt_title": "Title under 60 chars",
      "yt_description": "Description text."
    }}
  ]
}}

Timestamps must be transcript timestamps in M:SS or H:MM:SS format.

TRANSCRIPT:
{transcript}
"""


def build_prompt(segments, duration):
    lines = [
        f"[{fmt_ts(s['start'])} - {fmt_ts(s['end'])}] {s['text']}"
        for s in segments
    ]
    return PROMPT_TEMPLATE.format(
        duration=fmt_ts(duration),
        transcript="\n".join(lines),
    )
