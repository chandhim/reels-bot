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

See **[SETUP.md](SETUP.md)** for the one-time account setup. Then:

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
| `reels-bot dashboard` | Local admin page at http://127.0.0.1:8765: watch every video, see its scores and the reasons, post it to YouTube or reject it, resume after a pause. Its TikTok button copies a TikTok caption and opens the file for a manual upload in TikTok Studio (TikTok's API posts privately only). Posting from the dashboard is a manual action, so it works even with `dry_run: true` |
| `reels-bot resume` | Lifts a kill-switch pause |
| `reels-bot cleanup` | Deletes old work folders |

## Layout

```
config.yaml            settings (no secrets)      .env            keys (git-ignored)
src/reels_bot/         Python package             remotion/       video templates (4 formats)
  ideas/ script/ record/ voice/ broll/ captions/ render/ qa/ publish/ stats/ ops/ db/
scripts/install_tasks.ps1   Windows Task Scheduler setup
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
