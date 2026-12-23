# reels-bot

An automated pipeline that makes and posts short vertical videos about AI tools to YouTube Shorts, Instagram Reels and Facebook Reels, with no human in the loop and zero running cost.

Each video shows a **real screen recording** of the tool's site, narrated by a local TTS voice, with captions, stock b-roll and music, rendered with Remotion.

```
ideas (HN, Product Hunt, GitHub) → score (Gemini) → script (Gemini) → record (Playwright)
  → voice (Kokoro) → b-roll (Pixabay / Pexels) → captions (faster-whisper) → render (Remotion)
  → QA + score gate + duplicate check + fact check → queue → publish (YouTube / IG / FB)
  → stats → learning
```

## Quick start

Double-click **`Start reels-bot`** in this folder. The first time, it installs what is missing (Python 3.12, Node, FFmpeg, espeak-ng, the Python and Remotion packages and Playwright's browser), adds a desktop shortcut, and opens the dashboard. Later starts take a few seconds.

Everything else happens in the dashboard:

- **Setup**: the health check, your API keys, platform sign-in, posting settings, and turning the Windows schedule on.
- **Run**: make videos, post what's due, collect stats or clean up, with the live output.
- **Videos**: watch, post or reject each video.

Keep the `reels-bot` window open while you use the dashboard; closing it stops the dashboard (the schedule keeps running without it). [SETUP.md](SETUP.md) explains where each key comes from.

To copy reels-bot to another PC, run `powershell -ExecutionPolicy Bypass -File scripts\make_package.ps1`. It builds `dist\reels-bot-<version>-<commit>.zip` from the committed files only, so your keys, tokens, database and videos stay on this PC.

The command line still works for everything:

```powershell
reels-bot doctor                      # check everything
reels-bot run-once --publish-now      # make one video and post it now
powershell -ExecutionPolicy Bypass -File scripts\install_tasks.ps1   # schedule it
```

`config.yaml` starts with `dry_run: true`: the whole pipeline runs but nothing is posted.

## Commands

| Command | What it does |
| --- | --- |
| `reels-bot doctor [--online]` | Checks Python, Node, FFmpeg, espeak-ng, Playwright, Remotion, config, keys and tokens; prints a fix for each problem |
| `reels-bot auth youtube\|instagram\|facebook` | One-time sign-in; saves tokens to `data/tokens/` |
| `reels-bot produce [--count N]` | Runs ideas through to the queue; also refreshes Meta tokens and sends the daily summary |
| `reels-bot publish-due` | Posts queued videos whose slot has passed |
| `reels-bot run-once --publish-now [--sample MP4 --title T]` | Makes one video (or uses a sample) and posts it straight away |
| `reels-bot collect-stats` | Pulls 48-hour and 7-day stats, scores posts, checks for a views drop, writes the weekly report |
| `reels-bot status` | Queue, last 10 posts, pause state, today's API usage |
| `reels-bot dashboard` | Local admin page at http://127.0.0.1:8765 (what `Start reels-bot` opens). **Videos**: watch each video with its scores and reasons, post or reject it, prepare a manual TikTok upload, resume after a pause; posting here is a manual action, so it works even with `dry_run: true`. **Run**: start produce, publish-due, collect-stats or cleanup and watch the output. **Setup**: health check, keys, sign-in, posting settings and the Windows schedule |
| `reels-bot resume` | Lifts a kill-switch pause |
| `reels-bot cleanup` | Deletes old work folders |

## Layout

```
config.yaml            settings (no secrets)      .env            keys (git-ignored)
src/reels_bot/         Python package             remotion/       video templates (4 formats)
  ideas/ script/ record/ voice/ broll/ captions/ render/ qa/ publish/ stats/ ops/ db/
Start reels-bot.cmd    one-click setup and start   scripts/start.ps1    what it runs
scripts/install_tasks.ps1   Windows Task Scheduler setup   scripts/make_package.ps1   zip for another PC
tests/                 offline tests with fakes   data/ work/     runtime (git-ignored)
```

## Development

```powershell
pip install -e ".[all,dev]"
pytest                 # offline, all services faked (~20 s)
ruff check src tests
mypy
cd remotion; npx tsc --noEmit
```

Design choices are listed in [DECISIONS.md](DECISIONS.md).

## Constraints

Free tools and free tiers only; official APIs only; never bypass CAPTCHAs or bot checks; every video contains a real demo of the tool; affiliate links carry a disclosure; AI-made content is labelled on every platform.
