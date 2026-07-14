"""Auto-upload finished clips to YouTube Shorts, Instagram Reels, and TikTok
via the official APIs, with title/description/hashtags prefilled from the
clip metadata Claude generated.

Credentials live in social_config.json (copy social_config.example.json and
fill it in — see SETUP_UPLOADS.md for the walkthrough). Platforms that
aren't configured just show as "not configured" in the UI; nothing breaks.

Per-platform notes:
- YouTube:   OAuth via a Google Cloud "installed app" client secret file.
             First upload opens a browser consent screen once; the token is
             cached in tokens/youtube_token.json and refreshed automatically.
- Instagram: Graph API resumable upload (media container -> rupload binary
             -> poll -> publish). Needs a Business/Creator IG account linked
             to a Facebook Page, and a long-lived token with
             instagram_content_publish.
- TikTok:    Content Posting API direct post (init -> PUT file -> poll).
             Run scripts/tiktok_auth.py once to get tokens; they're cached
             in tokens/tiktok_token.json and refreshed automatically.
             Until TikTok audits your app, posts are forced to SELF_ONLY
             (only you can see them) — that's a TikTok rule, not a bug.
"""

import json
import time
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "social_config.json"
TOKENS_DIR = BASE_DIR / "tokens"

GRAPH = "https://graph.facebook.com/v21.0"
TIKTOK_API = "https://open.tiktokapis.com/v2"


class UploadError(RuntimeError):
    pass


def load_config():
    if not CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(CONFIG_PATH.read_text())
    except json.JSONDecodeError as e:
        raise UploadError(f"social_config.json is not valid JSON: {e}")


def _is_set(value):
    """True only for real values — empty strings and the PASTE_ placeholders
    from social_config.example.json don't count."""
    return bool(value) and not str(value).startswith("PASTE_")


def configured_platforms():
    cfg = load_config()
    out = {}
    yt = cfg.get("youtube", {})
    out["youtube"] = _is_set(yt.get("client_secret_file"))
    ig = cfg.get("instagram", {})
    out["instagram"] = _is_set(ig.get("access_token")) and _is_set(ig.get("ig_user_id"))
    tt = cfg.get("tiktok", {})
    out["tiktok"] = bool(
        _is_set(tt.get("client_key")) and (TOKENS_DIR / "tiktok_token.json").exists()
    )
    return out


# ---------------------------------------------------------------- YouTube

def upload_youtube(video_path, clip, cfg, log):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    secret = cfg.get("client_secret_file")
    if not secret or not Path(secret).expanduser().exists():
        raise UploadError(
            "YouTube not configured: set youtube.client_secret_file in "
            "social_config.json (see SETUP_UPLOADS.md)."
        )

    TOKENS_DIR.mkdir(exist_ok=True)
    token_path = TOKENS_DIR / "youtube_token.json"
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), scopes)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    elif not creds or not creds.valid:
        log("  YouTube: first-time auth — a browser window will open for consent...")
        flow = InstalledAppFlow.from_client_secrets_file(
            str(Path(secret).expanduser()), scopes)
        creds = flow.run_local_server(port=0)
    token_path.write_text(creds.to_json())

    yt = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": clip["yt_title"][:100] or clip["slug"],
            "description": clip["yt_description"],
            "categoryId": str(cfg.get("category_id", "22")),
        },
        "status": {
            "privacyStatus": cfg.get("privacy", "public"),
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4",
                            resumable=True, chunksize=8 * 1024 * 1024)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        progress, response = req.next_chunk()
        if progress:
            log(f"  YouTube: {int(progress.progress() * 100)}% uploaded")
    vid = response["id"]
    log(f"  YouTube: done — https://youtube.com/shorts/{vid}")
    return f"https://youtube.com/shorts/{vid}"


# ---------------------------------------------------------------- Instagram

def upload_instagram(video_path, clip, cfg, log):
    token = cfg.get("access_token")
    ig_user = cfg.get("ig_user_id")
    if not token or not ig_user:
        raise UploadError(
            "Instagram not configured: set instagram.access_token and "
            "instagram.ig_user_id in social_config.json (see SETUP_UPLOADS.md)."
        )

    video_path = Path(video_path)
    size = video_path.stat().st_size

    # 1. Create a resumable REELS media container
    r = requests.post(f"{GRAPH}/{ig_user}/media", data={
        "media_type": "REELS",
        "upload_type": "resumable",
        "caption": clip["ig_caption"],
        "share_to_feed": "true",
        "access_token": token,
    }, timeout=30)
    j = r.json()
    if "id" not in j:
        raise UploadError(f"Instagram container failed: {j.get('error', j)}")
    container = j["id"]

    # 2. Upload the binary to rupload
    log(f"  Instagram: uploading {size / 1e6:.1f} MB...")
    r = requests.post(
        f"https://rupload.facebook.com/ig-api-upload/v21.0/{container}",
        headers={
            "Authorization": f"OAuth {token}",
            "offset": "0",
            "file_size": str(size),
        },
        data=video_path.read_bytes(),
        timeout=600,
    )
    j = r.json()
    if not j.get("success"):
        raise UploadError(f"Instagram binary upload failed: {j}")

    # 3. Poll until processed
    for _ in range(60):
        r = requests.get(f"{GRAPH}/{container}", params={
            "fields": "status_code", "access_token": token}, timeout=30)
        status = r.json().get("status_code")
        if status == "FINISHED":
            break
        if status == "ERROR":
            raise UploadError("Instagram processing failed (status ERROR).")
        log(f"  Instagram: processing ({status})...")
        time.sleep(5)
    else:
        raise UploadError("Instagram processing timed out.")

    # 4. Publish
    r = requests.post(f"{GRAPH}/{ig_user}/media_publish", data={
        "creation_id": container, "access_token": token}, timeout=30)
    j = r.json()
    if "id" not in j:
        raise UploadError(f"Instagram publish failed: {j.get('error', j)}")
    log(f"  Instagram: published (media id {j['id']})")
    return f"published:{j['id']}"


# ---------------------------------------------------------------- TikTok

def _tiktok_token(cfg, log):
    """Load the cached TikTok token, refreshing if expired."""
    token_path = TOKENS_DIR / "tiktok_token.json"
    if not token_path.exists():
        raise UploadError(
            "TikTok not authorized yet — run:  python scripts/tiktok_auth.py"
        )
    tok = json.loads(token_path.read_text())
    if time.time() > tok.get("obtained_at", 0) + tok.get("expires_in", 0) - 120:
        log("  TikTok: refreshing access token...")
        r = requests.post(f"{TIKTOK_API}/oauth/token/", data={
            "client_key": cfg["client_key"],
            "client_secret": cfg["client_secret"],
            "grant_type": "refresh_token",
            "refresh_token": tok["refresh_token"],
        }, timeout=30)
        j = r.json()
        if "access_token" not in j:
            raise UploadError(f"TikTok token refresh failed: {j}. "
                              "Re-run scripts/tiktok_auth.py.")
        j["obtained_at"] = time.time()
        token_path.write_text(json.dumps(j, indent=2))
        tok = j
    return tok["access_token"]


def upload_tiktok(video_path, clip, cfg, log):
    if not cfg.get("client_key") or not cfg.get("client_secret"):
        raise UploadError(
            "TikTok not configured: set tiktok.client_key and "
            "tiktok.client_secret in social_config.json (see SETUP_UPLOADS.md)."
        )
    token = _tiktok_token(cfg, log)
    video_path = Path(video_path)
    size = video_path.stat().st_size
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Init the direct post (single chunk — clips are ~60s, well under 64MB)
    r = requests.post(f"{TIKTOK_API}/post/publish/video/init/", headers={
        **headers, "Content-Type": "application/json; charset=UTF-8"},
        json={
            "post_info": {
                "title": clip["tt_caption"][:2200],
                "privacy_level": cfg.get("privacy_level", "SELF_ONLY"),
                "disable_duet": False,
                "disable_comment": False,
                "disable_stitch": False,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": size,
                "total_chunk_count": 1,
            },
        }, timeout=30)
    j = r.json()
    data = j.get("data") or {}
    if not data.get("upload_url"):
        raise UploadError(f"TikTok init failed: {j.get('error', j)}")

    # 2. Upload the file
    log(f"  TikTok: uploading {size / 1e6:.1f} MB...")
    r = requests.put(data["upload_url"], headers={
        "Content-Type": "video/mp4",
        "Content-Range": f"bytes 0-{size - 1}/{size}",
    }, data=video_path.read_bytes(), timeout=600)
    if r.status_code not in (200, 201):
        raise UploadError(f"TikTok file upload failed: HTTP {r.status_code}")

    # 3. Poll publish status
    publish_id = data["publish_id"]
    for _ in range(60):
        r = requests.post(f"{TIKTOK_API}/post/publish/status/fetch/", headers={
            **headers, "Content-Type": "application/json; charset=UTF-8"},
            json={"publish_id": publish_id}, timeout=30)
        st = (r.json().get("data") or {}).get("status")
        if st == "PUBLISH_COMPLETE":
            log("  TikTok: published.")
            return f"published:{publish_id}"
        if st in ("FAILED", "PUBLISH_FAILED"):
            raise UploadError(f"TikTok publish failed: {r.json()}")
        log(f"  TikTok: processing ({st})...")
        time.sleep(5)
    raise UploadError("TikTok publish timed out.")


# ---------------------------------------------------------------- dispatcher

UPLOADERS = {
    "youtube": upload_youtube,
    "instagram": upload_instagram,
    "tiktok": upload_tiktok,
}


def upload(platform, video_path, clip, log=print):
    """Upload one clip to one platform. Returns a result string (URL or id).
    Raises UploadError with a human-readable message on failure."""
    if platform not in UPLOADERS:
        raise UploadError(f"Unknown platform: {platform}")
    cfg = load_config().get(platform, {})
    return UPLOADERS[platform](video_path, clip, cfg, log)
