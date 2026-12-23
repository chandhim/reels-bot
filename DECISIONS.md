# DECISIONS

Choices made where the SRS was unclear or where current platform docs differ from it (SRS §11: "pick the simplest choice that keeps the constraints, and list it here"). Checked against vendor docs in December 2026.

## Platforms and APIs

1. **Instagram upload path.** Meta's resumable upload (`upload_type=resumable` + `rupload.facebook.com`) only works for apps using *Facebook Login for Business*; with *Instagram Login* it must be a public `video_url`. The publisher tries resumable first and falls back to a temporary public file in a free Supabase bucket, deleted after publishing (FR-PUB-IG, AT-10). In practice Supabase is required for Instagram, and SETUP.md says so.
2. **Graph API version** is pinned to `v27.0` in `publish/meta.py` (`GRAPH_VERSION`).
3. **Instagram publishing limit** is read at runtime from `content_publishing_limit` (`config.quota_total`) instead of hard-coding a number.
4. **AI label.** The voice is synthetic (Kokoro), so every post is labelled as AI-made: YouTube `status.containsSyntheticMedia=true`, Instagram and Facebook `is_ai_generated=true`. Controlled by `ai_label.synthetic_voice_counts_as_ai`.
5. **`share_to_feed`** is no longer in Meta's Reels docs; it is still sent (default true, `platforms.instagram.share_to_feed`) because the API accepts it, and can be turned off in config.
6. **Meta sign-in** uses a "paste the redirect URL" flow (`https://localhost/?code=…`) instead of running a local HTTPS server, so no certificate is needed. `INSTAGRAM_APP_ID/SECRET` and `META_REDIRECT_URI` were added to the `.env` keys in SRS §8.2 because Instagram Login uses its own app ID.
7. **Crash recovery (AT-2).** Before uploading, a post row is written with status `uploading`. If a run dies after the upload, the next run calls `find_existing()`, which looks for the `utm_content=<video_id>` marker in the platform's recent uploads, and records it instead of uploading again.
8. **Post statuses** are `uploading`, `posted`, `failed` and `skipped` (`skipped` = platform daily limit reached, retried next slot). `posts.attempts` and `posts.verified` were added.
9. **Gemini model IDs** live in `config.yaml` (`gemini-3.5-flash-lite` for text, `gemini-3.6-flash` for the judge, `gemini-embedding-001` for embeddings), from AI Studio's model list. `reels-bot doctor --online` verifies they still exist. Daily call counts are capped by `gemini.max_calls_per_day` (free tier).

## Pipeline

10. **State history.** A `state_changes` table records every transition (AT-1 asks that "every state change is recorded"); `videos.last_good_state` is what `resume_unfinished` restarts from.
11. **Retries.** A stage that fails 3 times marks the video `rejected` with the reason (AT-3).
12. **Score gate retry (AT-11).** On the first fail the script is rewritten with the judge's feedback and the video goes back to `scripted` (so it is re-voiced and re-rendered). A second fail rejects it.
13. **Multi-tool formats** (`three_tools`, `tool_vs_tool`) store their tools in `videos.tools_json`.
14. **Timeline in Python.** The shot list is built in `render/timeline.py`, not only in Remotion, so the "recording ≥ 50% of runtime" rule (FR-QA-4, AT-5) is checked before rendering and tested offline.
15. **Silence check** runs on the voice track at -40 dB and on the final mix at -50 dB (music keeps the final mix from being truly silent).
16. **Format choice (FR-FMT-2/3).** Follow Gemini's `suggested_format` unless it equals the last format or has been used in both of the last 2 videos while another enabled format is overdue; otherwise use the least recently used format.
17. **FR-GATE-5 (2 posts a day).** `posts_per_day` in config is the ceiling (max 2); the bot only uses 2 once it has posted for 14 days with no kill-switch event.
18. **Views-drop pause** (FR-KILL-1, ">70% drop") is treated as temporary: it lifts after 24 hours. Policy and account pauses need `reels-bot resume`.
19. **Missed slots (FR-SCH-3).** If the PC was off, `publish-due` posts at most one late video per run and reschedules the rest to the next free slots.
20. **`run-once --sample PATH --title`** was added so SRS step 2 (live YouTube test with an existing MP4) can run before the rest of the pipeline.

## Tooling

21. **Database migrations.** The first Alembic revision calls `Base.metadata.create_all`; later schema changes get normal revisions.
22. **Token files** in `data/tokens/` are restricted to the current user with `icacls` on Windows (chmod 600 elsewhere).
23. **pip + venv** is documented as the default install because uv was not installed on the target PC; `uv sync` works as well.
24. **Cost guard (NFR-1, AT-6)** scans config, `src/` and Remotion sources for paid model names and billing settings. Remotion is free for individuals and companies of up to 3 people.
25. **mypy** runs in strict mode on `src/reels_bot` (the package). Tests are linted with ruff but not type-checked strictly.
26. **Scheduled tasks** use the PC's local time (`produce` at 01:00 assumes the PC is set to Asia/Colombo, matching `timezone_local`). Slot times are always computed in `audience_timezone`.
27. **Python 3.12.** Kokoro (the TTS) only supports Python 3.10–3.12, so the venv uses 3.12 even though the rest of the code runs on newer versions.
28. **Pixabay for b-roll.** Pexels stopped issuing new API keys (December 2026), so stock video comes from Pixabay's free video API, with Pexels used too when a key is set. Either key satisfies FR-BRL. Most Pixabay clips are landscape, so the 4K file is cropped to vertical; files under 1280 px tall are skipped. Clips are tracked as `<site>:<id>` so the last-30-videos rule works across both sites, and the caption credits each clip's creator and site.
29. **Hook on the recording, b-roll only at the CTA.** FR-RND-3 put stock b-roll under the hook (0–3 s). In the end-to-end dry run the score gate judged 15 videos, and its hook reasons kept naming the generic stock opening; its visual reasons asked to see the tool itself. So the hook now plays over the tool's screen recording, and one b-roll clip (still FR-BRL) plays under the CTA. The gate thresholds (average 7, no score under 5) stay as specified.
30. **TikTok is a manual upload from the dashboard.** TikTok's Content Posting API only posts privately (SELF_ONLY, with the whole account set to private) until TikTok audits the app, and its sharing guidelines rule out tools that post only to the owner's own accounts, so an audit is unlikely. The dashboard's TikTok button instead copies a link-free caption (TikTok captions cannot hold links; `#TechTok` is added), opens the file's folder and links to TikTok Studio, where an upload is public right away. "Mark as posted on TikTok" records a `tiktok` post with no remote id, which stats collection skips.
31. **Page capture by screenshots, not screen recording.** Playwright's `record_video`, `page.screencast` and CDP `Page.startScreencast` all capture at CSS pixels (540x960), so every recording was upscaled 2x and looked soft. `page.screenshot` honours `device_scale_factor=2` and gives a true 1080x1920 frame. The recorder now steps the scroll once per 30 fps frame and screenshots each step (holds re-shoot every 6th frame and repeat it otherwise); FFmpeg joins the frames with per-frame durations. Scrolls stop above the page footer. Encodes use x264 `slow` at CRF 17. Captions are 1–3 word phrases, hidden while the hook and CTA text is on screen.
32. **One-click start, and the dashboard as the control panel.** The project is packaged as its own folder plus `Start reels-bot.cmd`, not as a single .exe: Kokoro, faster-whisper, Playwright's Chromium and Node/Remotion would make a frozen exe several GB, slow to start and fragile. On first run `scripts/start.ps1` installs Python 3.12, Node, FFmpeg and espeak-ng with winget, builds `.venv` and installs the packages; a stamp file (`data/setup-stamp.json`) skips finished steps afterwards. The dashboard then covers the CLI: jobs run the CLI in a separate process (so they take the same file locks as the scheduled tasks and a crash cannot take the dashboard down), keys are written to `.env` and only shown by their last characters, `config.yaml` edits keep comments (ruamel.yaml) and are validated before the file is replaced, Instagram/Facebook sign-in pauses for the pasted redirect address, and turning the schedule on runs `install_tasks.ps1` elevated so Windows asks for the password itself. `scripts/make_package.ps1` zips committed files only, so keys, tokens, the database and videos never leave the PC.
