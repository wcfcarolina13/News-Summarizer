# Daily Audio Briefing — Project CLAUDE.md

Desktop Python/Tkinter app that creates personalized audio news briefings from YouTube channels, newsletters, and RSS feeds. Uses Google Gemini API for AI summarization, gTTS (fast) and Kokoro ONNX (quality) for text-to-speech. Packaged for distribution via PyInstaller (macOS .dmg, Windows .exe).

## Key Files

All source files are in `daily_audio_briefing/`.

| File | Lines | Purpose |
|------|-------|---------|
| `gui_app.py` | ~11900 | **Main GUI — NEVER read in full.** Sidebar nav + 7 pages (Home, Summarize, Extract, Audio, Scheduler, Settings, Guide). Use grep for targeted searches. |
| `cloud_scheduler_client.py` | ~175 | REST API client for remote scheduler (Render server) |
| `data_csv_processor.py` | ~2100 | Data extraction and Grid enrichment |
| `source_fetcher.py` | ~1600 | Unified content fetching (YouTube, RSS, article archives) |
| `execsum_processor.py` | ~870 | ExecSum newsletter processing |
| `scheduler_daemon.py` | ~610 | Background daemon for scheduled tasks |
| `get_youtube_news.py` | ~580 | YouTube video fetching and AI summarization |
| `source_processor.py` | ~440 | Unified source routing |
| `scheduler.py` | ~720 | Automated task scheduler — extraction + briefing pipeline (Sheets persistence, deferred loading) |
| `audio_generator.py` | ~380 | Audio generation orchestration |
| `make_audio_quality.py` | ~210 | Kokoro TTS high-quality audio |
| `sheets_manager.py` | ~350 | Google Sheets export, tab management, deduplication |
| `file_manager.py` | ~155 | File I/O with frozen app support |
| `api_usage_tracker.py` | ~420 | Gemini API call tracking, daily/monthly limits, dollar budget cap, cooldown mode, cost estimation |
| `web_app.py` | ~2850 | Flask web dashboard (scheduler, extraction, audio) — **NEVER read in full.** Use grep. |
| `server_scheduler.py` | ~80 | Flask-integrated scheduler for cloud deployment |
| `audio_jobs.py` | ~940 | Tk-free audio pipeline core (fetch → clean → combine → TTS); used by GUI dialogs and MCP server. Cleaning is rule-based (`clean_text_rules`) unless `DAB_LLM_CLEAN=1` |
| `mcp_server.py` | ~340 | stdio MCP server (`dab-mcp`): text/urls → audio jobs, status, voices; `--install` writes client config; `_Reloader` re-imports pipeline modules before a job when their source changed |
| `job_store.py` | ~90 | JSON job records under `<data_dir>/jobs/` |
| `mcp_config.py` | ~87 | Builds/merges the MCP client config for Claude Code + Claude Desktop |

Config files: `sources.json` (gitignored, copy from `sources.example.json`), `instruction_profiles.json`, `scheduled_tasks.json`, `settings.json`
Extraction configs: `extraction_instructions/*.json` (execsum, rwa, cryptosum, _template)

## Dual-Mode Architecture

**Second entry point:** `dab-mcp` (`mcp_server.py`) is a headless stdio MCP server shipped alongside the GUI; it shares the same data dir and Reading List output folder, so GUI and agent-driven jobs land in the same place.

**Frozen (PyInstaller) mode:**
- Config files READ from bundle (`sys._MEIPASS`), WRITTEN to data dir
- Output goes to `~/Library/Application Support/Daily Audio Briefing/`
- Scripts run IN-PROCESS via import, not subprocess

**Development mode:**
- All files read/write from script directory (`os.path.dirname(__file__)`)
- Scripts run via subprocess
- Launch with: `Launch Audio Briefing.command`

## ⚠️ Where the daily briefing ACTUALLY runs (read before debugging output)

The scheduled briefing the user listens to is **NOT** produced by the `.app` bundle and
**NOT** by `~/News-Summarizer/` (that is a stale clone — ignore it). It is produced by:

- **This repo**, run live as a LaunchAgent: `~/Library/LaunchAgents/com.dailyaudiobriefing.scheduler.plist`
  (`Label=com.dailyaudiobriefing.scheduler`, `KeepAlive=true`) running
  `scheduler_daemon.py run` under the **system framework Python 3.12** in *development mode*.
- Note `gemini_projects/` is a symlink to `pontus/`, so this repo is reachable as both
  `~/gemini_projects/News-Summarizer-new/` and `~/pontus/News-Summarizer-new/`.
- **Daemon does not hot-reload.** After editing any `.py`, restart it or the next run uses old code:
  `launchctl kickstart -k gui/$(id -u)/com.dailyaudiobriefing.scheduler` (verify new PID in `scheduler_daemon.pid`).
- Live state/output dir: `~/Library/Application Support/Daily Audio Briefing/`
  (`scheduler_daemon.log`, `custom_instructions.txt`, `channels.txt`, `sources.json`, `Week_N_YYYY/`).

### Audio switch
Scheduled briefing audio (gate, TTS, MP3, Drive upload) runs only with `AUDIO_ENABLED=1` (env or `.env`); default off = text only, one "Audio paused" log line per run. `scheduler.audio_enabled()`.

### Briefing summarization path (the one that matters)
`scheduler._execute_pipeline_task()` → `SourceFetcher.fetch_all_sources()` →
`source_fetcher._summarize_youtube()`. The manual "Get Summaries" button uses
`get_youtube_news.summarize_text()` instead — **two separate prompts; keep both in sync.**

### Content-filter gotchas (fixed 2026-05-29)
- `fetch_all_sources()` defaults `youtube_instructions=""`. The scheduler MUST pass the loaded
  `custom_instructions` or **every user omit-rule is silently dropped** (this was the root cause of
  promos + intraday TA leaking into the brief). Load order: `data_dir` → App Support → `script_dir`.
- The summarizer prompts only skipped *whole* TA videos; they had **no rule to strip promo /
  community-invite / sponsor segments or intraday-TA segments from otherwise-kept videos**. Both
  prompts now omit those, and treat `custom_instructions` as MANDATORY (overriding "be comprehensive").
- **Sui / Raoul Pal / Real Vision:** `@RealVisionFinance` and `@RaoulPalTJM` are paid Sui promoters.
  Sui-titled videos from those channels are hard-skipped (`_is_sui_from_promo_channel`), and in-video
  Sui mentions from those channels are dropped via a channel-specific prompt clause.
- Two `custom_instructions.txt` exist (live `script_dir` + App Support). The GUI (frozen) writes App
  Support; the daemon (dev) reads `script_dir` first. **Keep them identical** or filters drift.

## Source Processing Pipeline

- `sources.json`: Schema v2.0 with `type` (youtube|newsletter|rss) and `config` fields
- `source_processor.py`: Loads sources, detects types, routes to appropriate processors
- `extraction_instructions/*.json`: Per-source config with include/exclude patterns, capabilities
- `_template.json`: Documented template for creating new extraction configs

### Capabilities System
Configs enable advanced features via `capabilities` field:
- `csv_export`: CSV output with custom columns
- `grid_enrichment`: Grid/database integration
- `research_articles`: Deep article fetching
- `custom_prompts`: Custom AI extraction prompts

Consumer builds ship with capabilities disabled. Power users enable as needed.

## Config-Based URL Detection

URLs pasted in the audio content textbox are checked against extraction configs:
1. `_categorize_urls_by_config()` checks article URLs against config domains
2. Matched URLs show blue banner with "Extract Data" button
3. "Extract Data" uses Data Extractor logic (filtering, patterns) instead of AI summarization

**Domain mapping** (in `gui_app.py` `_load_extraction_configs()`):
- execsum.co -> execsum.json
- cryptosum.beehiiv.com -> cryptosum.json
- rwaxyz.com -> rwa.json

To add new mappings: add `source_url_patterns` field to config JSON, or update `domain_map` dict.

## Navigation Architecture (Desktop App)

The desktop app uses a **sidebar + page container** layout matching the web app:

```
┌──────────────┬─────────────────────────────────┐
│  Sidebar     │  Page Container                  │
│  (200px)     │  (CTkScrollableFrame per page)   │
│              │                                   │
│  🏠 Home     │  Only one page visible at a time │
│  📰 Summarize│  via grid()/grid_remove()        │
│  📊 Extract  │                                   │
│  🔊 Audio    │                                   │
│  📅 Scheduler│                                   │
│  ⚙️ Settings │                                   │
│  📖 Guide    │                                   │
└──────────────┴─────────────────────────────────┘
```

**Key methods:** `_create_sidebar()`, `_create_pages()`, `_navigate_to(page_name)`
**Color tokens:** `COLORS` dict at module level (matches web app CSS variables)
**Card factory:** `_create_card(parent, title)` — consistent card styling across all pages

**Scheduler modes:** Local (embedded `Scheduler` class) or Cloud (`CloudSchedulerClient` REST wrapper). Switched via segmented button on Scheduler page. `_get_active_scheduler()` returns the active backend.

## Do NOT
- Add a Gemini call that bypasses the paid switch: `ENABLE_GEMINI=1` (read by `api_usage_tracker.gemini_enabled()`) is the only way to spend. Build models via `audio_jobs.gemini_model_or_none`, call via `llm_fallback.generate_with_fallback`
- Break the working development mode (`Launch Audio Briefing.command`)
- Change the output folder structure (`Week_N_YYYY` format)
- Remove any existing functionality
- Read `gui_app.py` in full (~11900 lines) — always use grep/targeted reads
- Commit `.env`, `google_credentials.json`, or API keys

## Server Deployment (Render.com)

> **Note:** Render server is currently suspended due to budget constraints. Desktop app is the primary interface.

The web dashboard (`web_app.py`) includes a Scheduler page for managing automated feed→Sheets tasks.
Deploy to Render.com free tier with keep-alive ping to prevent sleep.

**Key server files:**
- `web_app.py` — Flask app with scheduler dashboard, API endpoints, live preview
- `server_scheduler.py` — Flask-integrated scheduler wrapper (runs as background thread)
- `requirements-server.txt` — Server-only dependencies (no GUI/audio)
- `render.yaml` — Render.com deployment config

**Environment variables (set in Render dashboard):**
- `SERVER_MODE=true` — Enables auto-start of scheduler
- `GEMINI_API_KEY` — For AI summarization
- `GOOGLE_CREDENTIALS_JSON` — Full JSON of service account credentials (for Sheets)
- `SCHEDULER_SHEET_ID` — Spreadsheet ID for task persistence across redeploys

**Keep-alive:** Self-ping built in (pings `/health` every 4 min) + UptimeRobot as backup.

**Render constraints & mitigations:**
- 512MB RAM limit → `yt-dlp` removed from server deps, server mode uses `max_workers=2`, `resolve_redirects=False`
- Ephemeral filesystem → tasks persist to Google Sheets (`_scheduler_config` tab), 3-tier fallback: file → Sheets → env var
- 120s worker timeout → `Scheduler.load_tasks()` deferred to background thread in server mode (Sheets API auth takes 4+ min on cold start)
- `render.yaml` startCommand changes not auto-applied after initial creation → must also update in Render Dashboard → Settings

**Start command (must match both render.yaml and Render Dashboard):**
```
gunicorn web_app:app --bind 0.0.0.0:$PORT --timeout 120 --workers 1 --preload
```

## Current Status

**Alpha testing.** Users must provide their own API keys and Google credentials (no admin keys in repo). The web dashboard is open (no auth). Render server is suspended; desktop app is the primary interface.

**Distribution:** Users clone from GitHub, copy `.env.example` → `.env`, add their own Gemini API key.

## Pending Work

**High Priority:**
1. ~~Rebuild macOS app~~ ✅ Rebuilt with all UX fixes + custom icons (Feb 2026)
2. Test multi-URL feature in GUI
3. ~~Commit outstanding changes~~ ✅ Merged `server-deploy` → `main`, pruned stale branches
4. ~~Deploy to Render.com~~ ✅ Live at https://news-summarizer-zgny.onrender.com
5. ~~Add Guide page, tooltips, alpha banner~~ ✅ Done
6. ~~Update README with web dashboard and server docs~~ ✅ Done
7. ~~Fix config name mapping (display_name vs filename)~~ ✅ Done
8. ~~Desktop app redesign — sidebar nav + 7 pages matching web app~~ ✅ Done
9. ~~Cloud scheduler client — desktop connects to Render server~~ ✅ Done
10. ~~Web app desktop-only badges + download guide~~ ✅ Done
11. ~~First-run wizard + versioning~~ ✅ APP_VERSION, dependency checklist, privacy note
12. ~~Roadmap (desktop Guide, web Guide, README)~~ ✅ 4-phase roadmap
13. ~~Custom app icons~~ ✅ AppIcon.icns/ico from news_summarizer_favicons PNGs

**Desktop UX (completed Feb 2026):**
- ~~Frozen app not clickable~~ ✅ NSPrincipalClass + hook-tk-fix.py + settings path fix
- ~~Calendar click-through~~ ✅ transient/grab_set/lift/topmost
- ~~Window minimum size~~ ✅ minsize(850, 650)
- ~~Navigation speed~~ ✅ Cached ffmpeg (background pre-warm), deferred scheduler init, update_idletasks
- ~~Mouse scroll wheel~~ ✅ _bind_page_mousewheel() for CTkScrollableFrame on macOS
- ~~Cached text reappearing~~ ✅ Removed load_current_summary() from on_toggle_range()
- ~~Setup wizard buttons cut off~~ ✅ Increased geometry to 550x620

**Server/Infra:**
- ~~Set up UptimeRobot keep-alive ping~~ ✅ Self-ping built-in + UptimeRobot
- ~~Test Sheets export via env var credentials~~ ✅ Working
- Verify web app feature parity with desktop version
- ~~Persistent storage (tasks lost on redeploy)~~ ✅ Google Sheets persistence with 3-tier fallback
- ~~Fix Render OOM crashes~~ ✅ Fixed lock contention, task mutex, gc.collect(), 10MB cap, memory monitoring
- ~~Fix worker timeout on cold start~~ ✅ Deferred load_tasks() to background thread
- ~~Sheet tab rename detection~~ ✅ Auto-resolves renamed tabs
- ~~Sheet tab validation + create-tab in web UI~~ ✅ Blue checkmark / amber warning
- ~~Inline config editor in scheduler~~ ✅ Edit columns, patterns, blocked domains
- ~~Auto-dismiss notifications~~ ✅ 5s timeout for success/info
- ~~Favicon serving on Render~~ ✅ Dedicated Flask routes
- ~~Memory leak mitigations~~ ✅ Task TTL eviction (1hr/100 cap), Sheets service caching, GC in self-ping + after subprocess, memory watchdog (450MB warn, 480MB restart), template extraction to Jinja2
- Slow memory leak on free tier — ~2.4MB/hour, OOM every ~12-24h. Service auto-recovers via watchdog. Consider plan upgrade.

**Scheduler Capabilities (completed Feb 2026):**
- ~~Cryptosum scheduled task~~ ✅ Daily extraction from cryptosum.beehiiv.com → Google Sheets
- ~~Grid enrichment in scheduler~~ ✅ `enrich_with_grid` flag on ScheduledTask, runs in _execute_task()
- ~~Research articles in scheduler~~ ✅ `research_articles` flag on ScheduledTask, ecosystem mention detection
- ~~Task editor capabilities UI~~ ✅ Checkboxes for Grid/Research in task editor dialog
- ~~Capability badges in task list~~ ✅ Shows [Grid + Research] badges on task rows

**Roadmap — Web App Scheduler:**
- Port scheduler capabilities UI to web dashboard
- Unified local+cloud task management in web UI
- Re-enable Render deployment when budget allows

**API Cost Protection (completed Feb 2026):**
- ~~API usage rate limiter~~ ✅ `api_usage_tracker.py` with daily/monthly hard caps, `APILimitExceeded` exception
- ~~User-configurable spending limit~~ ✅ Settings page UI with limit entries, enable/disable switch
- ~~Per-task API call tracking~~ ✅ Thread-local task context in scheduler, per-task totals in `api_usage.json`
- ~~Dashboard showing API usage~~ ✅ Desktop Settings card + web dashboard panel with progress bars, cost estimates
- ~~Dollar-based budget cap~~ ✅ `monthly_budget_usd` in tracker, `BudgetExceeded` exception, budget progress bar + status in both desktop and web UI
- ~~Cooldown mode~~ ✅ When over budget: pipelines still collect raw data but skip AI summarization (graceful degradation). Configurable via cooldown toggle in Settings.
- ~~Distribution safety~~ ✅ No admin keys in repo, `sources.json` gitignored, `sources.example.json` template, `.env.example` with setup instructions
- Future: desktop notification + email alerts when approaching limits

**Briefing Pipeline (completed Feb 2026):**
- ~~Automated fetch → summarize → audio → Drive pipeline~~ ✅ New `briefing_pipeline` task type on ScheduledTask
- ~~Pipeline executor in scheduler~~ ✅ `_execute_pipeline_task()` — 6-step chain: load sources → SourceFetcher → format_items_for_audio → save text → TTS subprocess → Drive upload
- ~~Desktop task editor~~ ✅ CTkSegmentedButton type selector, conditional field visibility (extraction vs pipeline), voice selector, source filter, Drive folder config
- ~~Web task editor~~ ✅ Type toggle buttons, pipeline fields, [Pipeline] badge on task cards
- ~~Server mode graceful degradation~~ ✅ Skips audio + Drive steps, saves summary text only
- ~~Pipeline tz-comparison crash (Jun 2026, intermittent — Jun 10/12/13 produced no Drive output)~~ ✅ Root cause: `source_fetcher.fetch_all_sources()` sorted the merged list with `key=lambda x: x.published_date or datetime.min`; YouTube dates are tz-naive ('X days ago' → `datetime.now()`), RSS dates are tz-aware (`dateparser`). When the day's data made the sort compare naive vs aware it raised `TypeError: can't compare offset-naive and offset-aware datetimes`, aborting before TTS + Drive upload. Date *filters* were safe (they compare `.date()`). Fixed: `_normalize_dt_for_compare()` (coerce to naive-UTC) + guarded sort (degrades to unsorted, never aborts). Regression test `tests/test_source_fetcher_sort.py`.
- ~~Silent failures (no alert for days)~~ ✅ `scheduler_daemon._notify()` fires a macOS notification on any task failure, so a missed briefing surfaces same-day instead of via an empty Drive folder.
- ~~Failed runs silently dropped content (cache-before-delivery)~~ ✅ `source_fetcher` used to `save_cache()` newly-processed video IDs *during* fetch; a crash after that (e.g. the Jun 12/13 sort bug) left them stamped 'processed' but undelivered, so the next run skipped them → stub briefings. Fixed: `SourceFetcher.defer_cache` accumulates IDs and `commit_processed_cache()` persists them **only after** `_pipeline_drive_upload` confirms the full briefing (text+audio) reached Drive. A failed/partial run leaves them uncached for retry next run. `_pipeline_drive_upload` now returns a delivery verdict. Tests: `tests/test_cache_commit.py`.
- ~~Reasoning leaked into the audio (gpt-oss CoT read aloud)~~ ✅ In cooldown every summary runs through gpt-oss reasoning models. One looped, never produced a final answer, and `llm_fallback` returned its `reasoning` channel as the summary — read aloud near the end of the Jun 13 briefing. Fixed at two layers: (1) `_http_provider_generate` now returns ONLY `message.content`, and skips the provider on empty content (reasoning-only), `finish_reason=="length"`, or `_looks_degenerate()` (repetition loop) — falling through to the next provider; (2) `SourceFetcher._looks_like_reasoning_leak()` backstop drops leaked summaries (YouTube: drop **without** caching → retry next run; article: discard → falls back to content). Tests: `tests/test_reasoning_leak_guard.py`.
- ~~Briefing not reaching Drive for 2 days (Jul 10-12 2026)~~ ✅ Two independent causes: (1) **Jul 11** — the daily render succeeded (`2026-07-11_News.mp3`) but `_pipeline_drive_upload` hit `The read operation timed out`; nothing landed in Drive that day (content self-healed into Jul 12 via the uncached-rollover design). (2) **Jul 12** — the daemon schedules via an internal `time.sleep()` loop, not launchd's calendar, so when the laptop was in clamshell sleep at 07:00 the slot was missed; it only ran as a catch-up at 13:25 on wake. Local generation was never broken — dev-mode output goes to the **repo** `Week_N_YYYY/`, not App Support.
- ~~GPU/app readiness gate for the audio render~~ ✅ New `briefing_gate.py` holds back the GPU-heavy Kokoro render when OpenMW/Dreamsleeve, a game, or sustained GPU load is present (no-sudo detection: `pgrep` named-app blocklist + `ioreg` `Device Utilization %`; two-sample sustained check; fail-open). Fetch+summarize still run on schedule (cloud free-chain, no local GPU); only the `quality` TTS path is gated. On block: defer with a short retry (`retry_interval_min`, default 15), give up past `giveup_hour` (default 22:00) → skip to tomorrow. Config: `briefing_gate.json` (gitignored, built-in defaults so a missing file ≠ disabled) + `.example`. **Dedup correctness across the cross-run resume**: a deferred render's fetcher is gone by the time a later run delivers, so a sidecar `pending_render.json` manifest carries the processed-video IDs + voiced-note paths and commits them on delivery (`SourceFetcher.commit_video_ids`, `commit_voiced_paths`), date-guarded — without it, YouTube's date-granularity cutoff would re-voice the same videos the next day. **`load_tasks` race fix**: the 60s reload used to reset `next_run` to the daily schedule, which would clobber the 15-min retry (same class as the catch-up race) — `_has_pending_render()` now preserves the short retry while a manifest is live. Gotcha found + fixed: in dev mode `Scheduler.data_dir` is `None` (pipeline uses `FileManager().base_dir`), so pending-render lookups resolve via `_effective_data_dir()`. Tests: `tests/test_briefing_gate.py`, `tests/test_render_gate_wiring.py`.
- ~~Drive-upload same-day retry~~ ✅ A failed Drive upload of a briefing whose audio exists (e.g. the Jul 11 read-timeout) now retries on the same short cadence (`retry_interval_min`) instead of waiting for the next daily run, bounded by `giveup_hour`. Skips permanent/unactionable cases (Drive not configured, not signed in, token expired) so it doesn't spam. Reuses the pending-render manifest + `_maybe_defer_upload_retry()` so the eventual successful upload commits the deferred caches. Wired into both the full-checkpoint (upload-only) path and Step 7.
- ~~Daemon wedged ~33h on a timeout-less YouTube read; 3 days of briefings lost (Jul 31–Aug 2 2026)~~ ✅ `youtube_rss.fetch_channel_videos_with_fallback` called `list(scrapetube.get_channel(...))` unbounded. scrapetube passes no `timeout=` and no global socket timeout is set, so a YouTube-side stall blocked in `recv()` **forever** — never returning, never raising, making the `try/except` *and* the healthy RSS fallback below it unreachable. Stack sample: 2622/2622 in `read()` under `SSL_read_ex`, 0% CPU, ESTABLISHED socket to a Google IP. Because `_run_loop` runs tasks **inline**, it froze all three tasks, not just the briefing; `last_run` froze on disk (only completion paths call `save_tasks()`) while the 60s reload thread re-armed `next_run=now+10s` forever (~3,600 spam lines, 7.9 MB log). Fixed: (1) scrapetube now runs on a throwaway daemon thread with a hard `SCRAPETUBE_TIMEOUT` (25s) then falls through to RSS — a blocked thread can't be killed, so it's abandoned — plus a `SCRAPETUBE_FAILURE_LIMIT` circuit breaker (when scrapetube breaks it breaks for *every* channel; 12 × 25s = 5 min of dead wall-clock/run); (2) `Scheduler._running_since` + `overdue_tasks()` + `scheduler_daemon._start_task_watchdog` — past `TASK_WATCHDOG_SECONDS` (3h, env-overridable) it notifies and `os._exit(1)`, letting `KeepAlive=true` restart clean; (3) that watchdog is now the alert path, because `_notify()` only fires from `on_task_complete`, which **a hang never reaches**. Second multi-day outage in two months surfaced by an empty Drive folder rather than an alert. Tests: `tests/test_youtube_fetch_timeout.py`, `tests/test_task_watchdog.py`.
- ~~scrapetube-first ordering + stale yt-dlp (Aug 3 2026)~~ ✅ **RSS is now the primary YouTube backend** (`youtube_rss.PREFER_RSS`); scrapetube is the fallback, still timeout-bounded so the hang guard protects it in either position. scrapetube broke YouTube-side, so leading with it cost ~50s of dead wait per run before reaching the path that worked. Flip `PREFER_RSS=False` if it recovers and the ~15-video RSS ceiling starts to bite (deep backfills only). **yt-dlp 2025.11.12 → 2026.7.4** (floor raised from `>=2023.1.0`): the stale version 403'd on *every* subtitle download — 72 in the Aug 2 run — silently dropping transcript-less videos from the briefing; 5/5 succeed after upgrade. RSS feed fetch now retries transient failures (`RSS_ATTEMPTS`) — the *same valid* channel id was observed returning 404 then 200/15-entries seconds apart, ids cross-checked against yt-dlp's `channel_id`, so 404 is retried alongside 5xx. ⚠️ **Known issue:** YouTube's feed endpoint was measured at 1/10 and 0/10 success (failure runs of 5 and 10) on 2026-08-03 ~00:40 CST — server-side, identical across 4 User-Agents, no 429 — after being 100% reliable earlier the same day. While that persists the YouTube portion may come up empty. yt-dlp is the only reliably-working YouTube path right now; a yt-dlp-based channel-listing backend is the next move if it doesn't recover.
- ~~Both YouTube backends failing at once (Aug 3 2026)~~ ✅ Added a **yt-dlp channel-listing backend** (`youtube_rss.fetch_channel_videos_ytdlp`); chain is now `DEFAULT_BACKENDS = ("rss", "ytdlp", "scrapetube")` (RSS cheapest when healthy; yt-dlp ahead of scrapetube because scrapetube is the one that hangs). Built because scrapetube hangs *and* the RSS feed fell to ~5% success the same night, while yt-dlp kept working. **The hard part is dates:** yt-dlp's flat listing is fast (~0.4s/15) but returns `timestamp`/`upload_date`/`release_timestamp` all None, and a real date costs ~1s/video — unavoidable, because `source_fetcher._fetch_youtube` filters with `if pub_date and ...`, **guarded on pub_date being truthy, so an undated video is NOT filtered** and would be summarized at any age. So the backend returns only dated videos. Cost bounded twice: `YTDLP_MAX_DATE_LOOKUPS` (8) and early exit after `YTDLP_STOP_AFTER_OLD` (2) *consecutive* entries past `YTDLP_MAX_AGE_DAYS` — two, not one, because a pinned old video at position 0 would otherwise end the scan and return nothing. `socket_timeout` set explicitly. Verified live: 8 videos/channel in ~9s; forced outage → yt-dlp covers in ~9s; all three down → returns in exactly 25.0s (scrapetube bound), no hang. `PREFER_RSS` superseded by `DEFAULT_BACKENDS` and removed. Tests: `tests/test_youtube_ytdlp_backend.py`.
- ~~Briefings re-spoke already-delivered RSS content (Aug 3 2026 was 54% verbatim Aug 2)~~ ✅ Of Aug 3's 4 items, 2 were repeats — both RSS, both dated Aug 2; YouTube deduped correctly (`Skipped by cache: 6`), which isolated it. Two causes compounded: `scheduler.py` sets `cutoff = now - 24h`, but the RSS filter compares `pub_date.date() < cutoff_date.date()` — **date granularity, so a 24h window spans up to 48h** — and RSS had **no dedup cache** (videos had `processed_videos.json`, notes had `voiced_newsletter_notes.json`, articles nothing). Intermittent: only Jul 28 + Aug 3 in 8 briefings, both following an unusually *late* run the day before (a late run sweeps same-day items that the next morning re-reads; the Aug 2 18:45 recovery maximised it). Fixed: `video_cache.py` gains an `articles` bucket (same file/TTL) keyed by normalised URL (trailing slash + fragment stripped, query kept); `_fetch_rss` checks it **before** summarizing so repeats cost no LLM call; commit deferred to the delivery verdict via `_pending_articles`/`commit_article_urls`. `pending_render.json` carries `article_urls` so deferred renders don't reintroduce it on resume. Also hardened `_pipeline_write_render_manifest` — it built the sidecar inside a `try/except`, so one `AttributeError` discarded the **whole** manifest incl. video IDs; fields now read via `getattr`. Backward compatible (verified vs the live 234-video cache). Verified end-to-end on the real feeds: cold run 4 items incl. both duplicated articles, same window post-delivery 0. Tests: `tests/test_rss_dedup.py`, `tests/test_render_manifest_articles.py`.
- Future: optional meeting/calendar gate (deferred — user opted out for now)
- Future: source filter UI in web app, pipeline progress notifications

**High Priority — New Features:**
- Summary quality audit + cross-source deduplication: audit whether custom instructions are followed, add toggle for post-summary processing step to combine/deduplicate similar info across sources

**Pipeline UX Improvements (completed Feb 2026):**
- ~~Drive folder pre-fill~~ ✅ "Use from Settings" button in pipeline task editor when Settings has a folder configured
- ~~Drive folder quick-link~~ ✅ 📁 button on pipeline tasks opens Google Drive folder in browser
- ~~Kokoro voice samples~~ ✅ All 12 voices shown in 3-column grid with radio buttons, descriptions, and individual play buttons
- ~~Pipeline backfill dialog~~ ✅ Date range picker: auto-detect, 7/30/90 days, full archive, or custom date
- ~~Backfill safety warnings~~ ✅ Dynamic warning banner for long-running backfills (90d, full archive)
- ~~Task execution feedback~~ ✅ macOS desktop notifications on task start/complete + status bar updates from any page
- ~~Cryptosum scheduler bug~~ ✅ Root cause: daily tasks with missed run times were pushed to tomorrow. Fixed: catch-up detection runs missed tasks within 10s of daemon start
- ~~Pipeline audio timeout~~ ✅ Root cause: 600s timeout too short for Kokoro TTS (~1s/sentence × 636+ sentences). Fixed: 1800s timeout, Popen with process group kill, sentence count estimate logging, TTS progress prints
- ~~Catch-up race condition~~ ✅ Root cause: load_tasks() every 60s replaced task objects, resetting catch-up next_run before _run_loop could fire. Fixed: reduced catch-up delay from 60s to 10s
- ~~Task-name filenames~~ ✅ Pipeline outputs include sanitized task name + week number (e.g., News_Summarizer_Pipeline_W9_2026-02-24.txt)
- ~~Pipeline sources not found~~ ✅ Root cause: dev mode `FileManager.base_dir` = script dir (no sources.json, gitignored), fell back to `sources.example.json` with placeholder URL. Fixed: added Application Support as fallback in source-loading chain

**Future — Desktop/Web Sync:**
- Login/registration system for cloud features
- API key gating — require auth to use cloud scheduler API
- Bidirectional sync between desktop settings and cloud
- Shared source lists between desktop and web
- Desktop app auto-update mechanism

**Future — Multi-tenant SaaS:**
- Add authentication to web dashboard (currently open)
- Per-client API keys and Sheets credentials
- Task isolation (client A can't see/modify client B's tasks)
- Rate limiting per client
- Progress indicator for multi-URL extraction
- Save/load URL lists for recurring newsletter batches
- Keyboard shortcuts for common actions

## Build Instructions

```bash
cd daily_audio_briefing
python3 build_app.py
# Then close existing app and copy from dist/ to /Applications/
rm -rf "/Applications/Daily Audio Briefing.app"
cp -R "dist/Daily Audio Briefing.app" /Applications/
```

## Development History

See `Ralph.archive.md` at project root for detailed session-by-session history with problem/solution narratives and root cause analysis.
