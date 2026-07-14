# Auto-upload setup

One-time credential setup per platform. Start by copying the config template:

```bash
cp social_config.example.json social_config.json
```

Fill in only the platforms you want — unconfigured ones simply show
"not set up" in the app. Do not commit `social_config.json` or `tokens/`
(both are gitignored).

## YouTube Shorts (~15 min, works same day)

1. Go to https://console.cloud.google.com → create a project (any name).
2. APIs & Services → Library → enable **YouTube Data API v3**.
3. APIs & Services → OAuth consent screen → External → fill in app name +
   your email. Add yourself as a **test user** (that's enough; no
   verification needed for personal use).
4. APIs & Services → Credentials → Create credentials → **OAuth client ID**
   → Application type **Desktop app** → download the JSON.
5. Put the downloaded file's path into `social_config.json` under
   `youtube.client_secret_file`.

First upload opens a browser consent screen once; after that the token in
`tokens/youtube_token.json` refreshes itself. Default privacy is `public`
(change `youtube.privacy` to `private` or `unlisted` to test safely first).
Quota note: uploads cost 1600 units of the daily 10,000 default quota, so
~6 uploads/day unless you request a quota increase.

## Instagram Reels (~30 min, needs a Business/Creator account)

Requirements: your Instagram account must be a **Business or Creator**
account (free switch in the IG app: Settings → Account type) and linked to
a Facebook Page.

1. Go to https://developers.facebook.com → Create App → type **Business**.
2. Add the **Instagram Graph API** product.
3. Open Graph API Explorer (Tools menu): select your app, request the
   permissions `instagram_basic`, `instagram_content_publish`,
   `pages_show_list`, then Generate Access Token and approve.
4. Exchange it for a long-lived (60-day) token:
   `GET https://graph.facebook.com/v21.0/oauth/access_token?grant_type=fb_exchange_token&client_id=APP_ID&client_secret=APP_SECRET&fb_exchange_token=SHORT_TOKEN`
5. Find your IG user id:
   `GET https://graph.facebook.com/v21.0/me/accounts` → page id →
   `GET /{page-id}?fields=instagram_business_account`.
6. Put the long-lived token and the IG user id into `social_config.json`.

Limits: 25 API posts per 24 h; API-published Reels max ~90 s (our clips
are 60 s, fine). The long-lived token needs re-exchanging every ~60 days.

## TikTok (setup is quick; public posting needs TikTok's audit)

1. Go to https://developers.tiktok.com → register → Create app.
2. Add the **Content Posting API** product and the scopes
   `video.publish` + `video.upload`.
3. Set a Redirect URI (any HTTPS URL you control — it only has to receive
   the browser redirect so you can copy the address; it doesn't need to be
   a real server). Put `client_key`, `client_secret`, and `redirect_uri`
   into `social_config.json`.
4. Authorize once:

   ```bash
   python scripts/tiktok_auth.py
   ```

   Open the printed URL, approve, paste the redirected URL back. The token
   is cached in `tokens/tiktok_token.json` and auto-refreshed.

Important: until TikTok approves your app's audit (apply in the developer
portal; usually days–weeks), all API posts are forced to **SELF_ONLY** —
they upload fine but only you can see them. After approval, change
`tiktok.privacy_level` to `PUBLIC_TO_EVERYONE` in `social_config.json`.

## What gets uploaded

Each clip goes up with metadata Claude already wrote during clip selection:

| Platform  | Title                | Description/Caption                    |
|-----------|----------------------|----------------------------------------|
| YouTube   | `yt_title`           | `yt_description` (includes #Shorts tags) |
| Instagram | —                    | `ig_caption` (includes hashtags)        |
| TikTok    | `tt_caption` as title (hook + #fyp hashtags) | — |
