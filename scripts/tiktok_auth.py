"""One-time TikTok OAuth: prints an authorize URL, you approve in the
browser, paste the redirected URL back here, and the token is cached in
tokens/tiktok_token.json (auto-refreshed by the app afterwards).

Prereq: fill in the "tiktok" section of social_config.json first.
Run:    python scripts/tiktok_auth.py
"""

import base64
import hashlib
import json
import secrets
import sys
import time
import urllib.parse
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

CONFIG = json.loads((BASE_DIR / "social_config.json").read_text())["tiktok"]
TOKENS_DIR = BASE_DIR / "tokens"
SCOPES = "video.publish,video.upload"


def main():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")

    params = {
        "client_key": CONFIG["client_key"],
        "response_type": "code",
        "scope": SCOPES,
        "redirect_uri": CONFIG["redirect_uri"],
        "state": secrets.token_urlsafe(16),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    url = "https://www.tiktok.com/v2/auth/authorize/?" + urllib.parse.urlencode(params)
    print("\n1. Open this URL in your browser and approve access:\n")
    print(url)
    print("\n2. After approving you'll land on your redirect URI.")
    print("   Copy the FULL address from the browser bar and paste it here.\n")
    redirected = input("Redirected URL: ").strip()

    qs = urllib.parse.parse_qs(urllib.parse.urlparse(redirected).query)
    code = (qs.get("code") or [None])[0]
    if not code:
        sys.exit("No ?code= found in that URL — try again.")

    r = requests.post("https://open.tiktokapis.com/v2/oauth/token/", data={
        "client_key": CONFIG["client_key"],
        "client_secret": CONFIG["client_secret"],
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": CONFIG["redirect_uri"],
        "code_verifier": verifier,
    }, timeout=30)
    tok = r.json()
    if "access_token" not in tok:
        sys.exit(f"Token exchange failed: {tok}")

    tok["obtained_at"] = time.time()
    TOKENS_DIR.mkdir(exist_ok=True)
    out = TOKENS_DIR / "tiktok_token.json"
    out.write_text(json.dumps(tok, indent=2))
    print(f"\nDone — token saved to {out.relative_to(BASE_DIR)}.")
    print("TikTok uploads are now available in the app.")


if __name__ == "__main__":
    main()
