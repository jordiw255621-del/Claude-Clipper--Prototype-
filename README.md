# ClipApp

Turn a long-form video into up to 10 short-form clips for Instagram Reels and
YouTube Shorts — entirely locally, entirely free.

No API keys. Where an AI call would normally happen, the app copies a
ready-made prompt to your clipboard; you paste it into your Claude Pro chat
in the browser, then paste the JSON answer back into the app.

## Pipeline

1. Drop an `.mp4` on http://localhost:5000, pick a caption style, click
   **Process**
2. Whisper (`small` model) transcribes it locally with per-word timestamps
3. The app builds a clip-selection prompt and copies it to your clipboard
4. You paste it into Claude Pro, copy the JSON reply, paste it back
5. ffmpeg cuts the clips and reframes them to vertical 9:16 with dynamic
   face tracking: the crop follows the face as it moves, detects which
   face is talking via lip-motion analysis when there are several (e.g. a
   streamer facecam over gameplay guests), and cuts between speakers like
   a real edit. Then it burns in word-by-word captions
   in the standard short-form style (bold caps, white + black outline,
   spoken word highlighted, lower-middle third)
6. Finished clips land in `./output/`, with captions/titles shown in the UI
7. Optional: one-click auto-upload to YouTube Shorts, Instagram Reels, and
   TikTok with title/description/hashtags prefilled — see
   [SETUP_UPLOADS.md](SETUP_UPLOADS.md) for the one-time credential setup

### Caption styles

- **Yellow highlight** (default): 3-word phrases, ALL CAPS, active word in
  yellow with a pop animation — the dominant look on TikTok/Reels/Shorts
- **Green highlight**: same, green accent
- **Word pop**: one big word at a time
- **Classic sentences**: the old full-sentence subtitles

Captions render in Montserrat ExtraBold if installed (the de-facto
short-form caption font — free from Google Fonts); otherwise the system
substitutes a bold sans.

## Setup

```bash
# 1. ffmpeg (one time) — the -full variant matters: Homebrew's plain
#    'ffmpeg' formula is built WITHOUT libass, which subtitle burn-in needs
brew install ffmpeg-full

# 2. Python environment
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Notes:

- The first run downloads the Whisper `small` model (~460 MB) to
  `~/.cache/whisper/`. After that it's fully offline.
- `openai-whisper` pulls in PyTorch, so the install is a couple of GB.
- `opencv-python` is pinned `<5` because OpenCV 5 removed the Haar cascade
  face detector this app uses (chosen over YOLO for licensing reasons).

## Run

```bash
source venv/bin/activate
python app.py
```

Then open the URL it prints — normally **http://localhost:5000**, but on
most Macs port 5000 is taken by AirPlay Receiver, so the app automatically
falls back to **http://localhost:5001** (or disable AirPlay Receiver in
System Settings → General → AirDrop & Handoff to free up 5000).

The app checks on startup that ffmpeg, whisper, opencv, and pyperclip are
available and prints install instructions if anything is missing.

## Layout

```
app.py                    Flask server + job state + routes
pipeline/
  transcribe.py           Whisper transcription (word-level timestamps)
  build_prompt.py         builds the copy-paste prompt for Claude
  parse_response.py       tolerant JSON parsing of your pasted reply
  captions.py             word-by-word styled .ass caption generation
  face_track.py           face tracking + active-speaker (lip motion) detection
  cut_and_reframe.py      ffmpeg cut + animated 9:16 crop + captions
  uploader.py             auto-upload to YouTube / Instagram / TikTok
scripts/tiktok_auth.py    one-time TikTok OAuth helper
social_config.json        your upload credentials (copy the .example file)
static/                   single-page UI (vanilla HTML/JS/CSS)
uploads/                  raw uploads
output/                   finished clips
```

## Troubleshooting

- **Bad paste?** The app tries to auto-extract the JSON even if Claude wrapped
  it in prose or code fences. If parsing still fails you'll see the error in
  the UI — fix the paste and hit Continue again; nothing is lost.
- **No face in the video?** It falls back to a center crop.
- **Clipboard copy failed?** Use the "Copy prompt again" button in the UI.

⚠️ Only clip content you have permission to clip and monetize (e.g. it's
enrolled in the clipping/affiliate campaign you're working under).
