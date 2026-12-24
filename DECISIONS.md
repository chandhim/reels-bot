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
29. **Filming (FR-REC-1..3).** Pages are photographed frame by frame instead of screen-recorded: live capture fell to about 4 fps while scrolling and compressed text to about 0.75 Mbps. Each section is filmed for as long as its narration needs, so a recording is no longer held to 20-35 s (limit 60 s).
30. **Opening and closing shots (FR-BRL, FR-RND-3).** The video opens on the tool's own page with the hook above it, because the reviewer kept marking down generic stock openings. Stock clips are now the blurred background of the opening and closing shots.
31. **Captions (FR-RND-1).** On-screen captions use the script's spelling with the transcriber's timing. The raw transcript is still what QA compares with the script.
32. **Manual control.** A script edited by hand is never rewritten by the score gate; a low score rejects the video and Studio offers to queue it anyway. Edited scripts are not fact-checked. Approvals, held scripts and the stop request live in the key/value table, so no database migration was needed.
33. **Daily free limits.** When Gemini's daily limit (or the bot's own) is used up, the run ends, the video keeps its place without losing one of its 3 attempts, and unscored ideas stay new. The next run carries on.
34. **Hashtags.** At most 5: the tool's name, then topics from the script, then `channel_hashtags`. YouTube tags use the same list.
35. **TikTok is manual.** TikTok's API only posts privately until an app passes an audit, so Studio prepares the caption and opens the folder. Hand-made TikTok posts do not count for the kill switch and do not take a video out of the queue.
36. **Setup in Studio.** Keys are written to `.env` and only their last characters are ever sent to the page. Setup requests are refused from other computers and other websites. The schedule switch runs `install_tasks.ps1` as admin, so Windows asks for permission and the password; Studio never sees it.
37. **Imported history.** `import-history` copies only posted videos, matched by their post ID, and only reads the other copy. Their files stay there.
38. **Product introduction.** The last spoken part says "This is <name>, <what it is>." before the call to action, and the closing card shows the same. The name must appear on the product's page or in its address, because idea names are often news headlines. Word limit raised from 110 to 130 to make room. Scripts saved earlier have no introduction and still work.
39. **Help links.** The description links the product's documentation, or else its own GitHub repository, taken from links on the product's page and opened once to check they work. Nothing is guessed. YouTube does not make links in Shorts descriptions clickable, so the address is also shown on the closing card.
40. **Thumbnails.** One Remotion layout: channel name, a few words from the script, the product name and its page; the colour follows the format. YouTube gets it only after processing, as its API asks for Shorts. A refused thumbnail never changes the post.
41. **Music.** Starter tracks are computed on this computer (`reels-bot add-music`). Every track is brought to the voice's loudness first and then played at 16%, so quiet and loud tracks sit equally far under the voice.
42. **On-screen action (FR-REC-3).** In each section the bot does the most telling thing the page offers: it opens tabs, accordions and toggles with a visible cursor, else plays the product's own demo video, else points at the lines being read out. It leaves alone forms, links, menus and labels that sound like an account, a purchase or a deletion, and touches no controls on pages that are not in English. While it films, the page cannot be left and nothing can be sent. What it opened is closed again before the next section. A failed action only leaves a plainer shot. The render goes in close where the cursor acts, and the product stays in view during its introduction. The pass mark is unchanged.
43. **What the judge sees (FR-GATE-1).** 24 frames with their times instead of 6, because six stills cannot show movement, plus a plain log of what is seen being done on the page. The log lists each action once, only when it is visible in the finished video, and the judge is told not to count what the frames do not show. Split screens and older recordings have no log. Criteria and pass mark are unchanged.
44. **Using the real tool (FR-REC-3).** For videos about one product, the bot looks on the homepage and up to 4 same-site pages for a tool that works without an account. It types a sample into a number or text field and keeps the tool only if the page then shows a result. Labels that sound personal, like a login or a payment, are left alone, and the page can neither send nor fetch anything while the bot types, so tools that need the site's server or a late download are not used. The script gets what the page really showed as facts, and exactly one point is about it. In that point the tool is filmed in a tab of its own. Without a usable tool, the homepage is filmed as before. If the tool shows something else by filming time, a new script is written without it; a script edited by hand is kept.
