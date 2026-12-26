# SETUP: one-time setup by the owner

These steps need your own accounts, so they can't be automated. Do the **P1** part first (about an hour).
After each step, run `reels-bot doctor`: it checks every item below and prints a fix for anything missing.

Everything here is free. **Never link a billing account or enable a paid tier anywhere** (hard constraint C-1).

---

Keys, sign-ins and the schedule can also be done in Studio, under **Accounts & Keys** and **System & Safety**, instead of editing `.env` and running the commands below.

## P1: post to YouTube automatically

### 1. Install the tools

**The easy way:** double-click `Start reels-bot` in the project folder. It installs everything in the table below with winget, sets up the Python environment and the Remotion packages, and opens the dashboard. Then do steps 2 to 9 and enter what they give you on the dashboard's **Accounts & Keys** page instead of editing `.env` by hand; sign in there too (step 5.4), and turn the schedule on under **System & Safety** (step 11).

**By hand:**

| Tool | How | Check |
| --- | --- | --- |
| Python 3.11 or 3.12 (Kokoro TTS does not support 3.13+ yet) | `winget install Python.Python.3.12` | `py -3.12 --version` |
| Node 20+ | https://nodejs.org (LTS) | `node --version` |
| FFmpeg | `winget install Gyan.FFmpeg` | `ffmpeg -version` |
| espeak-ng (Kokoro needs it for some words) | `winget install eSpeak-NG.eSpeak-NG`, or the `.msi` from https://github.com/espeak-ng/espeak-ng/releases | `espeak-ng --version` |

Open a **new** terminal after installing so PATH updates. Then, in the repo folder:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[all,dev]"
playwright install chromium
cd remotion; npm install; cd ..
copy .env.example .env
reels-bot doctor
```

(`uv sync --all-extras` works too if you prefer uv.)

### 2. YouTube channel

Create a channel for the AI-tools brand on your Google account (https://www.youtube.com/create_channel).
Verify the channel by phone (https://www.youtube.com/verify) so uploads longer than 15 minutes and custom thumbnails are allowed; Shorts work either way.

### 3. Google Cloud project (no billing)

1. https://console.cloud.google.com/projectcreate: create a project, e.g. `reels-bot`. **Do not link a billing account.**
2. APIs & Services > Library: enable **YouTube Data API v3** and **YouTube Analytics API**.

### 4. OAuth consent screen

1. APIs & Services > OAuth consent screen (Google Auth Platform): User type **External**.
2. App name anything; your email as support and developer contact.
3. Audience > Test users: add your own Google account.
4. Audience > Publishing status: **Publish app / In production**. In "Testing" mode refresh tokens expire after 7 days and the bot would stop posting.
   When you sign in later Google shows "Google hasn't verified this app". That's expected for your own app: click *Advanced > Go to … (unsafe)*.

### 5. OAuth client

1. APIs & Services > Credentials > Create credentials > OAuth client ID > **Desktop app**.
2. Download the JSON, save it as e.g. `E:\Monetizing pipeline\client_secret.json` (git-ignored).
3. In `.env`: `YOUTUBE_CLIENT_SECRET_PATH=E:\Monetizing pipeline\client_secret.json`
4. Run `reels-bot auth youtube` and sign in with the channel's account. The token is saved in `data/tokens/` (git-ignored, owner-only permissions).

### 6. Gemini API key

https://aistudio.google.com/apikey: create a key in a project **with no billing** (the free tier). Put it in `.env` as `GEMINI_API_KEY`.
`reels-bot doctor --online` checks that the model IDs in `config.yaml` (`gemini:` section) still exist; Google renames models often, so update them there if doctor complains.

### 7. Stock video (Pixabay) and Product Hunt

- Pixabay: sign up free at https://pixabay.com/accounts/register/, then open https://pixabay.com/api/docs/ while logged in. Your key is shown in green next to `key` under "Parameters" → `PIXABAY_API_KEY`.
- Pexels (optional): if you already have a key from https://www.pexels.com/api/, set `PEXELS_API_KEY` too and the bot searches both. Pexels is not issuing new keys at the moment.
- Product Hunt: https://www.producthunt.com/v2/oauth/applications > add an application (redirect URI `https://localhost/`) > **Create Token** (developer token) → `PRODUCT_HUNT_TOKEN`.
- Optional: a GitHub personal access token with no scopes → `GITHUB_TOKEN` (raises the search rate limit).

### 8. Music

Run `reels-bot add-music`: it makes six calm starter tracks on your computer, with no rights attached. For more variety, add tracks from the YouTube Audio Library (YouTube Studio > Audio library) filtered to **"Attribution not required"** to `assets/music/`. The bot uses a different track each time, brings it to one level and plays it about 16 dB under the voice. These files are git-ignored.

### Channel name and thumbnails

`brand.name` in `config.yaml` (Studio: Settings > Channel name on videos) appears on every thumbnail, opening and closing card. The bot draws a thumbnail for each video and sets it on YouTube after the upload is processed. YouTube only accepts custom thumbnails from verified accounts (https://www.youtube.com/verify); if it refuses one, the post stays up and the log says `thumbnail_refused`.

### 9. Power settings

- Control Panel > Power Options > Change plan settings > Change advanced power settings:
  - Sleep > **Allow wake timers: Enable** (plugged in).
  - Sleep > Sleep after: **Never** (plugged in), or leave it and rely on wake timers.
- Keep the laptop plugged in.

### 10. First live test (AT-7)

1. Set `dry_run: false` in `config.yaml`.
2. Step 2 of the SRS, posting an existing MP4: `reels-bot run-once --publish-now --sample path\to\any_vertical.mp4 --title "Test"`
3. Full pipeline: `reels-bot run-once --publish-now`
4. Check the Short on your channel: title, description with links and the disclosure line, and that it is **public**.
   If YouTube forced it private, the API project needs YouTube's free audit (https://support.google.com/youtube/contact/yt_api_form). Meanwhile turn on Instagram/Facebook (P2).

### 11. Schedule it (AT-8)

From an **elevated** PowerShell in the repo folder:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_tasks.ps1
```

It asks for your Windows password once (needed for "run whether user is logged on or not") and registers four tasks under `ReelsBot` in Task Scheduler: `produce` (01:00), `publish-due` (every 30 min), `collect-stats` (03:00) and `cleanup` (04:00), all with "wake the computer to run". Remove them with `-Uninstall`.

Then leave it alone for 3 days and check `reels-bot status`.

---

## P2: Instagram and Facebook

1. **Instagram professional account**: Instagram app > Settings > Account type and tools > Switch to professional (Creator or Business).
2. **Facebook Page** for the brand: https://www.facebook.com/pages/create. Link the Instagram account to it (Page settings > Linked accounts).
3. **Meta developer app** (https://developers.facebook.com/apps): type *Business* (or "Other > Business").
   - Add **Instagram** > API setup with Instagram login. Copy the *Instagram app ID/secret* → `INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET`.
   - Add **Facebook Login for Business** (for Pages). App settings > Basic: App ID/secret → `META_APP_ID`, `META_APP_SECRET`.
   - In both login products add `https://localhost/` as a valid OAuth redirect URI (or set your own in `META_REDIRECT_URI`).
   - App roles: your own Facebook account is admin; add the Instagram account as an Instagram tester and accept the invite in Instagram (Settings > Website permissions > Apps and websites > Tester invites).
   - The app can stay in Development mode: you only post to your own accounts.
4. **Supabase (needed for Instagram)**: with Instagram Login, Meta only accepts a public `video_url`, so the bot uploads the MP4 to a free Supabase bucket, publishes, then deletes it.
   - https://supabase.com > New project (free plan, no card).
   - Storage > New bucket `reels`, **Public**.
   - Project settings > API: URL → `SUPABASE_URL`, `service_role` key → `SUPABASE_KEY` (keep it secret; it stays in `.env`).
5. Run `reels-bot auth instagram` and `reels-bot auth facebook`. Each prints a link; sign in, then paste the full `https://localhost/?code=…` address from the browser bar back into the terminal (the page itself won't load; that's fine).
6. In `config.yaml`, set `platforms.instagram.enabled: true` and `platforms.facebook.enabled: true`.

Tokens refresh automatically; you get an alert 7 days before one expires.

---

## Any time

- **Affiliates**: join programs for tools you'd genuinely recommend and add them to `affiliates:` in `config.yaml`, keyed by the tool's domain:
  ```yaml
  affiliates:
    notion.so: "https://affiliate.notion.so/yourcode"
  ```
- **Alerts** (kill switch and daily summary):
  - Telegram: message @BotFather > `/newbot` → `TELEGRAM_BOT_TOKEN`. Send your bot a message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` to read your chat id → `TELEGRAM_CHAT_ID`. Set `alerts.channel: telegram`.
  - Or Gmail: turn on 2-Step Verification, create an App password (https://myaccount.google.com/apppasswords) → `SMTP_USER`, `SMTP_APP_PASSWORD`, `ALERT_EMAIL_TO`. Set `alerts.channel: email`.
- **After 14 clean days** you may set `posts_per_day: 2`; the bot only goes above 1 once there has been no kill-switch event for 14 days.

## Day to day

| Command | Use |
| --- | --- |
| `reels-bot status` | Queue, last 10 posts, pause state, today's API usage |
| `reels-bot dashboard` | Opens the Studio pages in your browser at http://127.0.0.1:8765 (what `Start reels-bot` runs) |
| `reels-bot resume` | Lift a policy/account pause after you've checked the platform |
| `reels-bot doctor` | Re-check setup |
| `data/reports/<date>.md` | Weekly report |
| `data/logs/<date>.jsonl` | Logs (14 days) |
