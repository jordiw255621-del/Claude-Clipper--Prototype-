"""Builds the copy-paste prompt for Claude from the timestamped transcript."""


def fmt_ts(seconds):
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


PROMPT_TEMPLATE = """\
You are a short-form video editor specializing in viral clip curation. Below \
is the timestamped transcript of a long-form video ({duration} long). \
Identify the 10 most viral-worthy standalone clips for Instagram Reels and \
YouTube Shorts.

Only pick from genuinely viral moments — segments with real standalone \
potential to get shared, not just any chunk of a fixed length. Skip filler, \
throat-clearing, and setup that doesn't pay off. If the video doesn't \
contain 10 moments strong enough to go viral, return fewer clips rather \
than padding with weak ones.

What makes a moment viral (rank candidates by how many of these they hit):
- A sharp hook in the first 3 seconds: a bold claim, question, shocking \
stat, or surprising statement — the clip should start right at that moment.
- Strong emotion: humor, outrage, awe, vulnerability, or tension.
- A contrarian or counter-intuitive take that challenges what people \
believe.
- A concrete payoff: a twist, punchline, revelation, or "aha" moment.
- Specificity: real numbers, named examples, or vivid concrete detail \
instead of vague generalities.
- Quotability: a line someone would screenshot or repeat.
- A strong ending: completion rate (what fraction of the clip people watch) \
and rewatches are the biggest ranking signals on every platform, so the \
clip should end on a punchline, cliffhanger, or line that makes someone \
want to watch it again — not just trail off wherever the topic happens to \
end.

Rules for picking clips:
- Clip length should match how long the moment actually needs, not a fixed \
duration. Favor tight, complete moments — most great clips run 15-45 \
seconds. Only go longer (up to 60 seconds max) if the moment genuinely \
needs the extra time to land; never pad a clip to hit a length. Clips \
must be at least 15 seconds.
- Each clip must make complete sense on its own, with no context from the \
rest of the video. Don't start or end mid-thought.
- Start on the natural sentence boundary right at the hook, and end on the \
natural sentence boundary right after the payoff/punchline/cliffhanger — \
don't run on past it.
- Order the "clips" array from most viral to least viral.

For each clip, also write:
- "ig_caption": an Instagram Reels caption — 1-2 punchy sentences, then 3-5 \
relevant hashtags. When it fits naturally (don't force it), end with a \
comment-bait question or share-bait line (e.g. "Do you agree?" or "Tag \
someone who needs to hear this") — engagement after the view (comments, \
shares, saves) is a major ranking signal.
- "yt_title": a YouTube Shorts title, UNDER 60 characters, curiosity-driven \
but not clickbait-dishonest.
- "yt_description": a 1-3 sentence YouTube Shorts description, followed by \
5-8 trending, high-traffic YouTube Shorts hashtags relevant to the clip's \
topic (always include #Shorts).
- "tt_caption": a TikTok caption — one punchy hook sentence, then 3-5 \
trending TikTok hashtags relevant to the topic (include #fyp). When it \
fits naturally, end with a comment-bait question or share-bait line, same \
as the Instagram caption.
- "slug": a short filename-safe label for the clip (lowercase, hyphens, \
max 30 chars, e.g. "why-most-startups-fail").
- "virality_score": your honest 1-10 rating of how likely this specific \
clip is to go viral, using the criteria above. Use the full range — don't \
just give everything an 8 or 9.
- "why": one sentence explaining the score — which of the viral criteria \
above this clip hits (or doesn't).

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
      "yt_description": "Description text.",
      "tt_caption": "Hook sentence. #fyp #hashtag2 #hashtag3",
      "virality_score": 8,
      "why": "One sentence explaining the score."
    }}
  ]
}}

Timestamps must be transcript timestamps in M:SS or H:MM:SS format.

TRANSCRIPT:
{transcript}
"""


MAX_PROMPT_CHARS = 100_000


def build_prompt(segments, duration):
    lines = [
        f"[{fmt_ts(s['start'])} - {fmt_ts(s['end'])}] {s['text']}"
        for s in segments
    ]
    prompt = PROMPT_TEMPLATE.format(
        duration=fmt_ts(duration),
        transcript="\n".join(lines),
    )
    warning = None
    if len(prompt) > MAX_PROMPT_CHARS:
        warning = (
            f"Warning: the prompt is {len(prompt):,} characters long (source "
            f"video is {fmt_ts(duration)}) — very long pastes can be awkward "
            f"to copy/paste into Claude. Consider splitting the video into "
            f"smaller sections."
        )
    return prompt, warning
