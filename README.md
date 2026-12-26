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

- **Accounts & Keys**: your API keys and platform sign-in.
- **System & Safety**: the health check, and turning the Windows schedule on.
- **Settings**: posting times, platforms, quality scores and limits.
- **Videos**: watch, edit, post or remove each video.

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
| `reels-bot import-history FOLDER` | Copy posted videos from another reels-bot copy, so tools are not repeated |
| `reels-bot auth youtube\|instagram\|facebook` | One-time sign-in; saves tokens to `data/tokens/` |
| `reels-bot produce [--count N]` | Runs ideas through to the queue; also refreshes Meta tokens and sends the daily summary |
| `reels-bot retry VIDEO_ID...` | Restarts failed, rejected or interrupted videos (same as Retry in Studio) |
| `reels-bot make IDEA_ID... [--format F] [--voice V]` | Makes one video from ideas you choose (same as Make video in Studio) |
| `reels-bot publish VIDEO_ID` | Posts one queued video now, whatever its slot |
| `reels-bot publish-due` | Posts queued videos whose slot has passed |
| `reels-bot run-once --publish-now [--sample MP4 --title T]` | Makes one video (or uses a sample) and posts it straight away |
| `reels-bot collect-stats` | Pulls 48-hour and 7-day stats, scores posts, checks for a views drop, writes the weekly report |
| `reels-bot status` | Queue, last 10 posts, pause state, today's API usage |
| `reels-bot dashboard` | Opens the Studio pages in your browser at http://127.0.0.1:8765 (what `Start reels-bot` runs) |
| `reels-bot resume` | Lifts a kill-switch pause |
| `reels-bot cleanup` | Deletes old work folders |

## Controlling the process in Studio

| Where | What you can do |
| --- | --- |
| Any video | Edit its script, rebuild it from any step, change its voice, remove it, or queue it despite a low score |
| Queued video | Change its posting time, approve it, post it now |
| Ideas Bank | Add your own tool, skip or restore ideas, make a video from a chosen idea, format and voice |
| Running bar | Stop now, or stop after the current video |
| Settings | Posting times, platforms, formats, voices, quality scores, idea filters and safety limits (saved to `config.yaml`) |

Two settings make the bot wait for you: **Ask me before filming** (`review_scripts`) and **Ask me before posting** (`require_approval`). Both are off by default.

### Setup, schedule and TikTok

- **Accounts & Keys**: enter keys, add the YouTube client file and sign in to YouTube, Instagram and Facebook.
- **System & Safety**: turn the Windows schedule on or off.
- **A video's page > Upload to TikTok yourself**: copies a caption, opens the video's folder and lets you mark it as posted.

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
