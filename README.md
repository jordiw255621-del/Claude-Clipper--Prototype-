# ClipApp

Turn a long-form video into 5 short-form clips for Instagram Reels and
YouTube Shorts — entirely locally, entirely free.

No API keys. Where an AI call would normally happen, the app copies a
ready-made prompt to your clipboard; you paste it into your Claude Pro chat
in the browser, then paste the JSON answer back into the app.

## Pipeline

1. Drop an `.mp4` on http://localhost:5000 and click **Process**
2. Whisper (`small` model) transcribes it locally
3. The app builds a clip-selection prompt and copies it to your clipboard
4. You paste it into Claude Pro, copy the JSON reply, paste it back
5. ffmpeg cuts the 5 clips, reframes them to vertical 9:16 centered on the
   detected face (OpenCV Haar cascade), and burns in subtitles
6. Finished clips land in `./output/`, with captions/titles shown in the UI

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
  transcribe.py           Whisper transcription
  build_prompt.py         builds the copy-paste prompt for Claude
  parse_response.py       tolerant JSON parsing of your pasted reply
  cut_and_reframe.py      ffmpeg cut + face-centered 9:16 crop + subtitles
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
