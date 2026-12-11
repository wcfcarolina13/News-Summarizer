# Changelog

All notable changes to the Daily Audio Briefing, newest first. Format follows
[Keep a Changelog](https://keepachangelog.com/). This is an alpha project
deployed from the working tree, so entries are dated rather than tied to release
tags.

## 2026-12-11 (Workspace API change prep)

- **feat(scheduler): scheduled briefing audio paused behind `AUDIO_ENABLED` (default off)** (d542a99). With the switch off, each daily run still fetches, summarizes and saves `Week_N_YYYY/<date>_News.txt`, then stops: no readiness gate, no TTS, no MP3, no Drive upload. It commits the dedup caches (so the same items are not re-summarized every day), drops any stale `pending_render.json`, and logs `[Pipeline] Audio paused (AUDIO_ENABLED is off)` every run. Turn it back on with `AUDIO_ENABLED=1` in `.env` (read every run, no restart); see README "Turning audio back on". The RWA and CryptoSum extraction tasks (Sheets) are unaffected. Nothing in this repo writes to the Pontus vault: the briefing only reads Batch/DanGo notes from it, and vault newsletter processing runs separately (`id.bradleystone.newsletters-catchup`). Tests: `tests/test_audio_switch.py`.
- **feat(mcp)!: removed the agent-triggered Drive upload from `dab-mcp`** (b9dff27). `text_to_audio` / `urls_to_audio` no longer take `upload_to_drive` or `drive_folder`; the server instructions and docstrings now say output lands in the Reading List folder only. `audio_jobs.load_drive_folder_id` and `upload_outputs_to_drive` (MCP-only) are gone with their tests. Reason: from 2027-02-01 Google limits agents calling Workspace REST APIs directly. Old callers that still pass the params get a normal render: FastMCP drops unknown arguments, so nothing breaks and nothing uploads (regression tests assert the schema has no Drive params and that a call with `upload_to_drive=true` never touches `drive_manager`). The scheduled briefing's Drive upload (`scheduler._pipeline_drive_upload`) and Sheets export are untouched.

## 2026-10-01 (paid Gemini off by default)

### Changed
- **The paid Gemini API is unreachable unless `ENABLE_GEMINI=1`** (73d9cc1). Bradley's GCP project kept billing small amounts with the app "disabled". Three gates, one flag: no default path builds a Gemini model (`audio_jobs._configure_gemini`, `SourceFetcher._get_model`, `get_youtube_news.setup_gemini`, `grid_api`, the GUI all return `None`); `llm_fallback` skips the Gemini rung; `api_usage_tracker.tracked_generate` raises `GeminiDisabled` (a `BudgetExceeded` subclass, so existing except-sites fall through to the free chain). A missing Gemini key no longer blocks the daily pipeline, the unified fetch, URL fetching, Direct Audio cleaning, `get_youtube_news` or the web dashboard's summarize endpoint.
- **Reading List / MCP `urls_to_audio` cleaning is rule-based by default** (`audio_jobs.clean_text_rules`): no LLM, no key, offline. `DAB_LLM_CLEAN=1` switches back to the free LLM chain. The profile's free-form `article_instructions` only apply on the LLM path; regexes cannot honour them. The MCP server no longer loads the Gemini key at all unless `DAB_LLM_CLEAN=1`.

### Fixed (review of 73d9cc1)
- **The rule-based cleaner deleted short news sentences.** Any line of 12 words or fewer containing a chrome keyword was dropped, and a short line is the normal shape of a news sentence: "Bitcoin is trending higher this week.", "Apple promoted John Ternus to CEO.", "The cookie ban takes effect in May." all vanished. Two causes: bare keywords (`trending`, `promoted`, `sponsored`, `loading`, `cookies`, `copyright`, `newsletter`, `log in`) matched anywhere in the line, and the union was compiled with `re.I`, so the byline pattern's `[A-Z]` matched lowercase and every short line opening with "By" was a byline ("By Friday the market had recovered."); a leading "Updated"/"Published" was a date stamp. Now two tiers: anchored chrome *shapes* (nav list, a line that opens with a call to action, byline with capitalised names via `(?-i:)`, caption, real date stamp) and a small *label* vocabulary that drops a line only at 4 words or fewer with no sentence-ending punctuation. On two live articles the cleaner now drops zero lines.
- **Slashes, comparisons and currency ranges were mangled.** `/` became " or " everywhere ("24 or 7", "10 or 01 or 2026", "km or h", "TCP or IP"): now only `and/or` and `he/she`-style pairs. The tag stripper ate `x < 5 and y > 3`: now tag-shaped matches only. `$5 – $10` read as "$5, $10": now "$5 to $10". A line opening "2026. " lost the year to the numbered-list rule: now 1-2 digits.
- **`ENABLE_GEMINI` had two readers that could disagree.** `llm_fallback` cached it at import from the script-dir `.env`; the tracker read data-dir then script-dir per call. In a frozen build the documented data-dir setting opened two gates and left the chain's shut. All three gates now call `api_usage_tracker.gemini_enabled()` (the chain fails closed if it cannot). `DAB_LLM_CLEAN` was `os.environ`-only, so the `.env` line that `.env.example` documents was a silent no-op for the MCP server, which is launched with no env block: it now uses the same reader (`env_flag`).
- **A blank key field could erase the stored Gemini key.** With the "key required" guard gone, the GUI's unified fetch called `save_api_key("")`, rewriting `GEMINI_API_KEY=` empty. Saved only when non-empty.
- **Article extraction glued words around inline links** ("Anthropicreleased Claude Opus 4.5this morning"). `_paragraph_text` used `get_text(strip=True)`, which strips every text node; the LLM cleaner used to repair the result, the rule-based one cannot, so the live validation run read it aloud. Whitespace is now collapsed per paragraph instead. Test: `test_paragraph_text_keeps_spaces_around_inline_tags`.
- `scripts/ab_summarize.py --with-gemini` calls the SDK directly, outside the tracker; it now also requires `ENABLE_GEMINI=1`, so the flag is the single paid switch for the whole repo.
- `tests/conftest.py` pins both switches off for the suite so a local `.env` opt-in cannot send an un-stubbed test to the network.

### Verified
- Both MCP tools run end to end (`text_to_audio`, `urls_to_audio` on a live article) with an empty environment, `google.generativeai` un-importable, the Gemini hosts blocked at DNS and key loading set to raise: both jobs `done`, zero LLM-chain calls, zero `tracked_generate` calls, only the article host resolved, `api_usage.json` unchanged. Repeated through the resident `dab-mcp` server. 258 passing. Review fixes: accc9eb, then the extractor fix in the commit that follows it.

## 2026-09-11 (MCP server lifetime)

### Fixed
- **A long-lived `dab-mcp` server now runs current pipeline code.** `_Reloader` in `mcp_server.py` checks the source mtime of `audio_jobs` and the local modules it imports (`llm_fallback`, `source_fetcher`, `text_chunks`, `file_manager`, `convert_to_mp3`) before each job and `importlib.reload`s the set in dependency order when any changed, so `from llm_fallback import ...` inside `audio_jobs` rebinds to the fresh object. A broken edit is logged and the loaded version kept. This is the fix for what actually hurt on 2026-09-11: the 8cde9f0 extractor fix looked broken because the session's server still held the module it imported at startup. Tests: `test_reloader_picks_up_a_source_change`, `test_reloader_keeps_loaded_code_when_the_edit_is_broken`, `test_pipeline_reloader_reloads_audio_jobs_last`, `test_worker_reloads_before_each_job`. 242 passing.

### Investigated, not a bug here
- **Eight resident `dab-mcp` processes (oldest from Sep 6) are not a shutdown bug in this server.** The report guessed a non-daemon worker thread or a FastMCP loop that ignores EOF; neither holds — the worker is `daemon=True`, and a server driven over a pipe then handed a closed stdin exits in 0.07s. The pipe never closes: `lsof` showed the peer of pid 8135's stdin still held on fd 32 of its client, a `claude` CLI process alive for 4d20h, one of **15** such processes resident (one spawned by Obsidian). The client goes silent after the startup `ListTools`/`ListPrompts`/`ListResources` triple, never pings, never closes the pipe. The leak is upstream in Claude's session handling; each stray server pages down to 2–16 MB RSS while idle. The 11 strays (10 servers + 2 `disclaimer --pgroup` wrappers) were killed by hand.
- **An idle-timeout exit was tried and reverted the same day.** MCP has no server-initiated shutdown, so a voluntary exit is indistinguishable from a crash to the client: the panel parked the entry at "Failed — Server disconnected" until the next call respawned it. The respawn worked, but a healthy server showing "Failed" is worse than the leak. No such exit is shipped.

## 2026-09-11 (article extraction)

### Fixed
- **An article whose body is nested in `<aside>` no longer extracts to nothing.** `audio_jobs._extract_article` decomposed `nav/header/footer/aside` *before* choosing the main element, so a Webflow template — which wraps the post body in `<aside>` — lost 167 of its 168 `<p>` tags and failed the job outright with "No article content could be fetched. Check URLs." Compounding it, the main-element chain (`article` -> `main` -> `class~=content|article|post` -> `body`) accepted the first *matching* element rather than the first one holding prose, and Webflow ships a paragraph-less `<div class="content w-container">` for layout that short circuited the chain before `body` was ever reached. Extraction now skips candidates with no qualifying paragraphs, and runs a second pass that keeps `<header>`/`<aside>`, preferring it when it yields more than 2x the chrome-stripped pass (stripping can only remove text, so a large gain means those tags held the article). `<nav>` and `<footer>` moved to the never-prose list so the retry cannot re-admit menus or cookie notices. A live cleansery.com post goes 0 -> 36,193 chars; squareman.substack.com is unchanged at 14,545.
- **An empty `<title>` no longer beats a usable `<h1>`.** Same family as the bug above: `soup.find('title') or soup.find('h1')` falls through only on `None`, so Webflow's `<title></title>` (filled in client-side) won, the article kept its URL as its title, and `combine_articles` then had the URL read aloud as the opening line of the audio. Title selection now takes the first candidate with non-empty text. Verified on the same cleansery.com post: title goes from the raw URL to "Live Shopping + Your Own Beauty Brand = The New Influencer Playbook". Test: `test_empty_title_tag_falls_through_to_h1`.
- Tests: `test_fetch_articles_recovers_body_nested_in_aside`, `test_aside_recovery_still_drops_nav_and_footer`, `test_paragraphless_container_does_not_short_circuit` in `tests/test_audio_jobs.py`. 238 passing.

### Known issues
- **Medium-hosted posts return HTTP 403 to the pipeline's fetcher** (`blog.startupstash.com` reproduced 2026-09-11 — a 5,019-char block page). Unrelated to the extraction bug above and not addressed here; Firecrawl retrieves these fine, so the workaround is to scrape and feed `text_to_audio`.
- **The `dab-mcp` server imports `audio_jobs` once at start and does not hot-reload.** After editing pipeline code, reconnect the MCP server or its jobs keep running the old module — the same trap the scheduler daemon has.

## 2026-09-03 (LLM chain review)

- **refactor(rss): verbatim feeds have one source of truth.** Removed the hardcoded `VERBATIM_FEEDS` domain allowlist and `_is_verbatim_feed()` from `source_fetcher.py`; `_fetch_rss` now honours only the per-source `"verbatim": true` flag (the "Verbatim" checkbox on an RSS row in Edit Content Sources). Before, The Innermost Loop was verbatim via the allowlist while its checkbox showed unchecked. The flag is now set on that feed in both live `sources.json` copies (repo dev-mode file the daemon reads, and Application Support). Behaviour unchanged.
- **fix(gui): 7 pyflakes undefined names in `gui_app.py`.** `estimate_api_usage` returned `model_name`, which was never assigned (`NameError` on the Summarize page's usage estimate); six `except Exception as e:` blocks passed a lambda/closure reading `e` to `self.after(...)`, but Python unbinds `e` when the except block exits, so every one of those error paths raised `NameError` inside the Tk callback instead of showing the message. Each now captures `err = str(e)` before deferring. CI gains a pyflakes undefined-name step over `daily_audio_briefing/*.py`.
- **ci(tests)** — install the light web requirements + `mcp` in the Tests workflow (32a567d); pin `mcp>=1.0,<2` there and in requirements-desktop.txt — CI pulled mcp 2.x, which renamed FastMCP.
- **tests: pin `giveup_hour` in `test_pipeline_gate_defers_and_writes_manifest`** — it read the real clock and gave up instead of deferring after 22:00, so it failed on CI at 22:56Z while passing locally in the afternoon.
- **tests: import hygiene guard** — `tests/test_import_hygiene.py` fails when any module the suite reaches gains a top-level import that the CI job does not install (stdlib, local modules, requirements.txt + mcp only). Turns the workflow's old "tested modules import only the stdlib" comment into a check. `audio_jobs` imports `requests`/`bs4` at load time since 0714565 and the MCP tests import `mcp`, so the pytest-only install failed at collection on all 5 pushes on 2026-09-03.
### Fixed
- **Dev-mode TTS timeout scales with text length.** `audio_jobs.run_tts` ran the Kokoro/gTTS subprocess with a flat `TTS_TIMEOUT` (3600s); a 787,158-char reading-list render (~3h of Kokoro, measured rate 8,746 chars/117s incl. model load) was killed by `subprocess.TimeoutExpired` at the 1h mark. New `tts_timeout_for(chars)` scales the timeout (~2x measured rate + the 1h floor); `text_to_audio` passes it through. Frozen (in-process) mode is unaffected — it has no subprocess timeout.
- **Cerebras removed from the free chain.** Every chat completion has returned `402 payment_required` (param `quota`) since 2026-08-18 while `/v1/models` still answers — the key is valid, the free quota is gone (189 dead hops in the daemon log). Removed from `llm_fallback.py`, `stress_test_providers.py`, `.env.example` and the `free-llm-fallback-chain` skill, as SambaNova was in a0b4e0e. **Groq now leads** (fastest rung; its 10k-token ceiling routes big requests past it) so Cloudflare's 10,000-neuron daily allocation is spent only on what Groq cannot take.
- **Long articles no longer fall through to the 3-minute local floor.** `audio_jobs.clean_text` splits inputs over ~6k tokens on paragraph boundaries (`text_chunks.split_text`, moved out of `source_fetcher`), cleans each chunk with `max_tokens` sized to it (floor 4096, cap 8192) and rejoins; a chunk every provider fails on is kept raw, never dropped. `generate_with_fallback` gains `max_tokens`. Before: a 20k-token article skipped Groq (ceiling), truncated on Cloudflare at the 4096 default (`finish_reason=length`) and went to local Ollama or failed outright — 8 of the Sep 3 MCP reading-list articles were voiced raw.

### Added
- **`DAB_SUMMARIZER=<provider>:<model>` A/B switch** — tried first at the summarizer call sites only (`fetcher._summarize_yt`, `fetcher._summarize_article`, `yt_news.summarize`, `gui._summarize_yt`), then the normal chain. Unset by default; behaviour unchanged.
- **`scripts/ab_summarize.py`** — rebuilds the daemon's exact prompt (same `custom_instructions.txt`) for one day's processed videos, runs Gemini and a candidate on it, writes `docs/ab/<date>_*.md` side by side with cheap omit-rule/readability checks. Zero-spend by default: compares two free-chain models; Gemini only with `--with-gemini`. The first run (`docs/ab/2026-09-02_gemini-vs-groq-openai-gpt-oss-120b.md`, 7 videos) did call Gemini, est. $0.016 — that was a mistake against the zero-spend rule, and the script default was changed so it cannot recur.
- **`docs/llm-call-inventory.md`** — every LLM call site, input sizes, daily volume, what actually answered Aug 12 → Sep 3, live per-provider probe results, candidate shortlist.
- Tests: `tests/test_llm_fallback_chain.py` (chain shape, `max_tokens` plumbing, ceiling routing, override) and chunked-cleaning tests in `tests/test_audio_jobs.py`. 228 passing.

- **OpenRouter free slot fixed.** The chain's OpenRouter model `meta-llama/llama-3.3-70b-instruct:free` was retired from the free tier (404 "unavailable for free"). Tested the free menu on a real briefing excerpt: `google/gemma-4-26b-a4b-it:free` is the only clean non-reasoning prose model (no markdown, numbers written out, ~16 s); GLM-5.2, MiniMax M2.7 and Nemotron 3 Super spend most of the budget on a reasoning channel (Nemotron leaked "the user wants me to…" into content at a small budget). Gemma is now the default; `OPENROUTER_MODEL` overrides. Because free slots go "temporarily rate-limited upstream" for minutes at a time, the OpenRouter rung sends a `models` array (Gemma 4 26B → Gemma 4 31B → Nemotron 3 Super) so OpenRouter routes to the next free model server-side instead of the whole rung failing on one 429 — verified live: Gemma 429'd, Nemotron answered clean in 2.5 s at $0. Key added to the briefing `.env` by Bradley 2026-09-03; chain confirmed seeing it (rungs: groq → cloudflare → openrouter → local). Bradley's OpenRouter key exists in `~/.hermes/.env` but was never in the briefing's `.env` — the chain reads only its own `.env`, so it must be copied there (read per call; no daemon restart needed). Ollama Cloud key in Hermes lists models but 401s on completions — not usable.

### Notes
- Live findings (2026-09-03): Groq `openai/gpt-oss-120b` is 1–2 s per call with an **8,000 tokens/minute** cap shared between input and output, so back-to-back big calls 429 and spill to Cloudflare; Cloudflare's free day was already exhausted by the morning reading-list job. Only Groq, Cloudflare (and the dead Cerebras) have keys in `.env` — Mistral, Ollama Cloud and OpenRouter do not, so the fallback chain is two providers deep plus local Ollama. 12 videos were dropped in the last month when Cloudflare's quota ran out, Groq 429'd and Ollama was not running.
- Gemini has not been called by the pipeline since 2026-06-10 (`ENABLE_GEMINI` unset); the briefing has run on Cloudflare/Groq gpt-oss-120b for three months. Bradley confirmed the goal is zero spend, so Gemini stays off; the only open question is which free model leads, which the A/B script now answers free-vs-free.
- Daemon restarted after these edits (it does not hot-reload).

## 2026-09-03

### Added
- **MCP server (`dab-mcp` / `mcp_server.py`)** — any MCP client (Claude Code, Claude Desktop, Cowork, Cursor) can call `text_to_audio` / `urls_to_audio`, poll `get_job`, and list voices, with the GUI closed. One-line setup via `--install`; `--print-config`, `--uninstall`, `--check` also provided. Jobs run on a single worker thread and persist as JSON under `<data dir>/jobs/`, so a restarted server still reports finished work.
- **`audio_jobs.py`** — the Reading List → Audio and Direct Audio pipeline (fetch → Gemini/fallback clean → combine → Kokoro/gTTS) as Tk-free functions with progress and cancel callbacks. Both GUI dialogs now call it; 364 net lines deleted from `gui_app.py` (450 removed, 86 added) across the two GUI rewires (`_clean_single_article`, `generate_audio_filename`, the inline frozen/dev TTS branch, `get_data_directory` moved to `file_manager`).
- Second PyInstaller executable `dab-mcp` inside the .app / beside the .exe (built 2026-09-03 and installed to /Applications; `dab-mcp --check` verified from inside the bundle).
- **Optional Drive upload of MCP renders** — `text_to_audio` / `urls_to_audio` gain `upload_to_drive` and `drive_folder`, mirroring the scheduler's `_pipeline_drive_upload` guard order (reauth → signed-in → per-file upload) to push the rendered MP3 + TXT into the app's Drive folder; a Drive failure is recorded on the job's `drive` field without failing the render itself.

### Security
- **SSRF guard on `urls_to_audio`.** URLs supplied by an agent are now resolved and rejected when any resulting address is loopback, private, link-local, reserved or multicast (and the literal host `localhost`), so the MCP server cannot be steered at cloud metadata endpoints or localhost-only services; redirects are no longer auto-followed — each `Location` hop (max 3) is re-validated against the same rule. Set `DAB_MCP_ALLOW_PRIVATE_URLS=1` to opt out when pointing it at a local dev server. The GUI path is unchanged (the user typed those URLs).

### Fixed
- **stdout corruption of the MCP stdio transport.** `llm_fallback._log` printed to stdout and debug logging defaulted ON, so any URL job with cleaning enabled wrote `[LLM Fallback] …` straight into the JSON-RPC stream. `build_server()` now sets `DEBUG_FALLBACK=0` and flips `llm_fallback.LOG_TO_STDOUT` to False, routing those messages through the `dab.llm_fallback` logger instead; GUI and daemon behaviour is unchanged.
- MCP job records store only `{url, title, error}` per article instead of the full `content`/`cleaned` bodies, which were rewritten on every progress tick and returned to the agent.
- `list_jobs` clamps `limit` to 1–200; `job_store` tolerates a stray non-job JSON file in the jobs directory.
- Reading List → Audio: a TTS timeout now reports a proper failure instead of a raw error; frozen builds run TTS from the data dir so Kokoro model downloads don't land in `Reading List/`.
- Starting a second MCP server process no longer marks a live sibling's running job as failed; recovery now checks the owning pid.

### Notes
- Reading List → Audio previously mapped the model combo-box label through a stale lookup table and always cleaned with `gemini-2.5-flash` regardless of selection; both the Reading List and Direct Audio paths now use the selected model id via `_selected_gemini_model()`.
- Follow-up filed in the vault: re-evaluate whether Gemini is still the right cleaning/summarizing model given the free-provider chain.

## 2026-08-03 (evening)

### Fixed
- **Briefings re-spoke RSS/article content already delivered.** The Aug 3 briefing was **54%
  verbatim-identical to Aug 2**: of its 4 items, 2 were repeats — and both were RSS items dated
  Aug 2. The YouTube items were correctly deduped (`Skipped by cache: 6` for `@UnchainedCrypto`
  in that run's log), which is what isolated the cause.
  - **Two things compounded.** `scheduler.py` computes `cutoff = datetime.now() - timedelta(hours=24)`,
    but the RSS filter compares `pub_date.date() < cutoff_date.date()` — truncated to **date**
    granularity, so a 24h window covers up to 48h and everything dated "yesterday" is in scope
    regardless of clock time. And RSS items had **no dedup cache at all**: videos had
    `processed_videos.json`, local notes had `voiced_newsletter_notes.json`, articles had nothing.
  - **Intermittent, which is why it went unnoticed.** Across the last 8 briefings only Jul 28 and
    Aug 3 show repeats, both RSS-only — and both follow an unusually *late* run the previous day
    (Jul 27 ran 08:37; Aug 2 was the 18:45 outage recovery). A late run sweeps up same-day items,
    which the next morning's run then re-reads. The Aug 2 recovery maximised the overlap, and with
    only 2 new videos available that morning the repeats went from background noise to half the
    briefing.
  - **Fix:** articles now get exactly the treatment videos already had. `video_cache.py` gains an
    `articles` bucket (same file, same 30-day TTL) keyed by a normalised URL — trailing slash and
    fragment stripped, query kept, since feeds vary those between runs. `_fetch_rss` checks it
    *before* summarizing, so a repeat costs no LLM call. Commit is deferred until the delivery
    verdict via `_pending_articles` / `commit_article_urls`, so a crashed or failed-upload run
    leaves articles eligible for retry — the June lesson, applied to the one source type still
    missing it.
  - **Deferred renders carry articles too.** `pending_render.json` now records `article_urls`
    alongside `video_ids`; without it a GPU-deferred render would deliver its articles and leave
    them uncached, reintroducing the same bug in the resume path.
  - **Hardened the manifest write.** It builds the sidecar inside a `try/except`, so an
    `AttributeError` on any one field silently discarded the *entire* manifest — video IDs
    included. Fields are now read via `getattr`, so a partial fetcher degrades one field instead of
    losing the lot. This surfaced when four existing `test_render_gate_wiring` tests failed against
    a stub fetcher; they pass unmodified against the hardened version.
  - Backward compatible: caches and manifests written by the previous build load fine (verified
    against the live 234-video cache). Verified end-to-end against the real Substack feeds —
    cold run returned 4 items including both articles that duplicated; the same window after a
    delivery commit returned 0.
  - Tests: `tests/test_rss_dedup.py`, `tests/test_render_manifest_articles.py`. 122 pass.

## 2026-08-03 (later)

### Fixed
- **Watchdog was blind to the GUI's run-now paths.** When the task watchdog landed, only the
  daemon's `_execute_task` was converted to `_mark_running`/`_unmark_running`; `backfill_task`,
  `reenrich_task` and `retitle_task` still mutated `_running_tasks` directly, so `_running_since`
  never got an entry and `overdue_tasks()` couldn't see a hang started from the desktop app. All six
  sites now go through the helpers. Guarded by `tests/test_running_state_invariant.py`, which
  asserts structurally that the helpers are the *only* mutators — the behavioural tests can't cover
  it, because those methods do real network work and aren't callable from a unit test.

### Added
- **yt-dlp channel-listing backend** (`fetch_channel_videos_ytdlp`), slotted between RSS and
  scrapetube. The chain is now `DEFAULT_BACKENDS = ("rss", "ytdlp", "scrapetube")` — RSS leads
  because it's cheapest when healthy (<1s), yt-dlp sits ahead of scrapetube because scrapetube is
  the one that hangs. Built because both existing backends failed simultaneously: scrapetube hangs
  YouTube-side, and the RSS feed dropped to ~5% success (failure runs of 5–10 consecutive requests)
  while yt-dlp kept working throughout.
  - **Dates are the whole difficulty.** yt-dlp's flat listing is cheap (~0.4s/15 videos) but carries
    no dates at all — `timestamp`, `upload_date` and `release_timestamp` are all None. A real date
    costs a per-video extract (~1s, measured). That expense is unavoidable, because
    `source_fetcher._fetch_youtube` filters with `if pub_date and pub_date.date() < cutoff_date...`
    — **guarded on `pub_date` being truthy, so an undated video is not filtered** and would be
    summarized however old it is. The backend therefore returns *only* dated videos and drops the
    rest.
  - Cost is bounded twice: `YTDLP_MAX_DATE_LOOKUPS` (8) caps lookups per channel, and the scan stops
    after `YTDLP_STOP_AFTER_OLD` (2) *consecutive* entries older than `YTDLP_MAX_AGE_DAYS` (21).
    Two consecutive rather than one, because channels pin videos — a pinned old video sits at
    position 0 and would otherwise end the scan immediately and return nothing for that channel.
  - `socket_timeout` is set explicitly. The whole incident began with an unbounded socket read.
  - Verified live: 8 dated videos per channel in ~9s across three channels, correct relative-date
    strings. Forced-outage end-to-end: RSS down → yt-dlp covers in ~9s; all three down → returns in
    exactly 25.0s (the scrapetube bound) with no hang.
- `PREFER_RSS` (added earlier the same day) is superseded by `DEFAULT_BACKENDS` and removed — one
  ordering knob rather than two, now that there are three backends. `fetch_channel_videos_with_fallback`
  takes a `backends` tuple; both production callers use the default.

## 2026-08-03

### Changed
- **RSS is now the primary YouTube backend; scrapetube is the fallback** (`PREFER_RSS`).
  scrapetube broke YouTube-side — it hangs on some channels and returns empty on others — so
  leading with it cost ~50s of dead wait per run (two 25s hangs before the circuit breaker opens)
  before reaching the path that actually worked. RSS answered in <1s for every channel tested.
  scrapetube stays as the fallback for channels RSS can't resolve, still timeout-bounded, so the
  hang guard protects it in either position. Flip `PREFER_RSS` to False if scrapetube recovers and
  the ~15-video RSS ceiling starts to bite (it only matters for deep backfills; a daily run is
  nowhere near it).
- **yt-dlp 2025.11.12 → 2026.7.4**, floor in `requirements-desktop.txt` raised from `>=2023.1.0`.
  The stale version 403'd on every subtitle download — 72 in the Aug 2 run alone. Videos without a
  transcript are dropped, so this had been silently shrinking the briefing. Verified after upgrade:
  5/5 subtitle downloads succeeded in ~1s each, zero 403s.

### Fixed
- **RSS feed fetch now retries transient failures** (`RSS_ATTEMPTS`, `RSS_RETRY_BACKOFF`). Promoting
  RSS to primary made its single-shot fetch the weak link. Confirmed non-authoritative failures:
  the *same valid* channel id returned HTTP 404 and then HTTP 200 with 15 entries seconds apart,
  with ids independently verified against yt-dlp's `channel_id` (so this is not the resolver
  picking a wrong id — it isn't). 404 is retried alongside 5xx for that reason.

### Known issue
- **YouTube's feed endpoint was severely degraded when this shipped** (2026-08-03 ~00:40 CST):
  measured 1/10 and 0/10 successful fetches across two channels, with failure runs of 5 and 10
  consecutive requests, identical across four User-Agents and stable over 60s+ — server-side, not
  rate-limiting (no 429) and not client-specific. The same endpoint was 100% reliable earlier the
  same day. `RSS_ATTEMPTS=3` covers brief flaps, not runs that long, so while this persists the
  YouTube portion of a briefing may come up empty (other sources are unaffected; the pipeline
  already tolerates 0-item sources). yt-dlp is currently the only YouTube path that works reliably
  — a yt-dlp-based channel-listing backend is the obvious next move if this doesn't recover.

## 2026-08-02

### Fixed
- **Daemon wedged for ~33h on a timeout-less YouTube read; three days of briefings lost
  (Jul 31 – Aug 2, last delivery `2026-07-30_News.txt`).** `youtube_rss.fetch_channel_videos_with_fallback`
  called `list(scrapetube.get_channel(...))` with no bound. scrapetube passes no `timeout=` to its
  requests session and nothing sets a global socket timeout, so a YouTube-side stall blocked in
  `recv()` **forever** — never returning, never raising, which made the surrounding `try/except`
  and the healthy RSS fallback beneath it both unreachable. Confirmed by stack sample: 2622/2622
  samples in `read()` under `SSL_read_ex` ← `_buffered_readline` ← `gen_iternext`/`list_extend`
  (scrapetube's paginating generator), process at 0% CPU holding an ESTABLISHED socket to a Google IP.
  - **Blast radius was everything, not just the briefing.** `_run_loop` executes tasks *inline*
    (`scheduler.py:606`), so the blocked read stopped the loop reaching its next iteration —
    CryptoSum and RWA died too. On-disk `last_run` froze at Jul 30 because `save_tasks()` is only
    called on completion paths. The separate 60s reload thread stayed alive, re-arming
    `next_run = now+10s` every minute with nothing left to consume it: ~3,600 lines of
    "missed today's run" spam and a 7.9 MB log.
  - **Fix 1 — bounded scrapetube.** It now runs on a throwaway daemon thread with a hard
    `SCRAPETUBE_TIMEOUT` (25s), then falls through to RSS. A blocked thread can't be killed from
    Python, so it is abandoned rather than joined. Plus a per-process circuit breaker
    (`SCRAPETUBE_FAILURE_LIMIT`, 2): when scrapetube breaks it breaks for every channel, and
    12 channels × 25s would add 5 minutes of dead wall-clock to every run.
  - **Fix 2 — task watchdog.** `Scheduler._running_since` records each task's start;
    `overdue_tasks()` reports overruns; `scheduler_daemon._start_task_watchdog` polls every 60s and,
    past `TASK_WATCHDOG_SECONDS` (3h, env-overridable), notifies and `os._exit(1)` so the
    LaunchAgent's `KeepAlive=true` restarts clean and catch-up resumes. `_mark_running`/`_unmark_running`
    keep the mutex and the start-time map from drifting.
  - **Fix 3 — the silence.** `_notify()` fires only from `on_task_complete`, which a hang never
    reaches (it neither returns nor raises). The watchdog is now the path that alerts. This was the
    second multi-day outage in two months found via an empty Drive folder rather than an alert.
  - Not a regression: no code changed since Jul 12 (before the daemon started), clean working tree,
    no dependency changes since December. scrapetube 2.6.0 broke YouTube-side — verified live, it
    hangs on `@WesRoth` and `@UnchainedCrypto` and returns empty for a third channel, while RSS
    returns 15 videos/channel in <1s.
  - Tests: `tests/test_youtube_fetch_timeout.py`, `tests/test_task_watchdog.py`. 85 pass.

## 2026-06-27

### Fixed
- **Reused local notes now read cleanly as audio.** Auditing a live briefing showed the
  local-markdown reuse path voiced notes verbatim, so the TTS read aloud "read-only" artifacts,
  a marketing footer, and dense statistics tables.
  - `local_markdown_source._clean_body` drops the trailing "Connection Points" cross-reference
    block, pipeline meta lines, citation/reference lines, and raw URLs/DOIs; `_clean_title` removes
    a duplicated leading source name (no more "From The Batch, The Batch —").
  - `format_items_for_audio` strips newsletter/subscribe footers ("Thanks for reading… Subscribe
    for free… support my work") from every summary before TTS — the Substack CTA that had leaked
    from an RSS feed. Patterns are anchored to specific footer shapes so editorial "subscribe" /
    "thanks for reading" sentences survive.
  - The scheduler re-voices each local note via `SourceFetcher.rewrite_local_note_for_audio`, which
    keeps the narrative but condenses dense statistic/benchmark/pricing runs into a spoken takeaway
    (a `length_rule` override on `_summarize_article`, reusing the reasoning-leak guard; the free
    fallback chain makes the extra pass ~free). Skipped in cooldown — deterministic cleaning still
    applies, and a failed/leaked rewrite falls back to the cleaned text (never truncated/blank).
  - Tests: artifact stripping + URL false-positive safety (`test_local_markdown_source.py`); footer
    removal + editorial false-positive safety (`test_marketing_strip.py`). 44 pass.

## 2026-06-26

Public-readiness & customization pass: make the app usable out-of-box and
customizable by others without leaking the owner's personal config from this
public repo.

### Added
- **Generic local-markdown reuse adapter** (`local_markdown_source.py`). The old
  `vault_newsletters.py` hardcoded one vault path + newsletter list; it is now
  config-driven via `local_sources.json` (copy `local_sources.example.json`):
  reuse *any* local markdown folder, off by default, no-op when unconfigured.
  `base_dir` resolves from env `LOCAL_MARKDOWN_DIR` → `PONTUS_VAULT_DIR`
  (back-compat) → config. Tests in `tests/test_local_markdown_source.py`.
- **Customization docs:** `CUSTOMIZING.md` (non-technical setup) and
  `docs/POWER-USER-GUIDE.md` (architecture, the extension seams, AI-assisted
  customization), linked from a new README "Customizing your briefing" section.
- **`.example` templates** for every personal config:
  `custom_instructions.example.txt`, `channels.example.txt`,
  `instruction_profiles.example.json`, `local_sources.example.json`.
- **Privacy-regression test** (`tests/test_public_repo_privacy.py`) — fails if
  personal config becomes tracked or owner PII appears in shippable code/config.

### Changed
- **`.env.example` rewritten** for the free multi-provider fallback chain —
  documents every provider key `llm_fallback.py` reads; you only need one; Gemini
  is optional and off by default (`ENABLE_GEMINI=0`).
- **Scheduler** no longer hardcodes `~/pontus/vault`; it calls the generic adapter.

### Security
- **Untracked personal config from the public repo** and gitignored it:
  `custom_instructions.txt`, `channels.txt`, `instruction_profiles.json`, plus
  runtime caches (`voiced_newsletter_notes.json`, `*.bak-*`) and internal planning
  docs (`docs/superpowers/`). Working copies stay on disk so the live daemon is
  unaffected. Going-forward removal — git history not rewritten.
- **Scrubbed maintainer home paths from public prose docs** (`CLAUDE.md`,
  `UX_FLOW_DIAGRAM.txt`, `CUSTOM_INSTRUCTIONS_GUIDE.md`) and removed the stale
  internal `docs/RECOVERY-HANDOFF.md`.

## [Unreleased] — 2026-06-08

### Fixed
- **Daemon log: collapse to a single writer.** `setup_logging` attached a
  `logging.FileHandler` on top of launchd's `StandardOutPath`/`StandardErrorPath`
  redirects — three independent file descriptions writing the same file. Every
  log record was written twice, and the racing offsets left NUL bytes that put
  `grep` into binary mode and silently hid matches during post-mortems. Now logs
  through a single `StreamHandler(sys.stdout)` and folds `stderr` into `stdout`
  (`os.dup2`), so the daemon's logging, its `print()`s, and child processes
  (yt-dlp, TTS) all share one description — no duplicate lines, no NUL gaps.
  Verified live: fds 1 and 2 resolve to the same inode/offset, and the startup
  banner now logs once instead of twice. (`scheduler_daemon.py`)

### Operational
- Restarted the scheduler LaunchAgent to activate `c94e388`. The daemon had run
  continuously since before that commit landed, so the briefing was still
  summarizing on Cloudflare's `@cf/nvidia/nemotron-3-120b-a12b` (leaked reasoning
  + looped on long inputs) whenever Cerebras returned 429 — the cause of recent
  briefings sounding "off." Now back on `@cf/openai/gpt-oss-120b`. No code change.

## 2026-06-05

### Added
- Full-body RSS summaries with per-segment channel attribution. (`c96c37f`)

### Fixed
- Cloudflare fallback pinned to `@cf/openai/gpt-oss-120b`; `nemotron-3-120b`
  leaked reasoning and looped on long inputs. (`c94e388`)

## 2026-06-03

### Added
- Stacked free OpenAI-compatible providers (Cerebras, Cloudflare, Groq,
  SambaNova, …) in the fallback chain — each an independent rate-limit pool, so
  the daily burst no longer 429-drops videos. (`4e50de1`)
- Free-LLM provider stress-test harness with `probe`/`burst`/`simulate` modes.
  (`9439ef8`)
- Per-provider models bumped to the validated-clean 120B tier. (`6fa53c5`)

### Fixed
- Corrected the Cerebras model id to `gpt-oss-120b` (the ported llama id 404'd).
  (`e2a34f7`)
- Block pure-TA channels and post-filter TA-dense summaries. (`363a5bf`)

### Security
- Prompt-injection guard on untrusted transcripts, hardened with per-call nonce
  delimiters and a red-team harness. (`8d233f3`, `eb24100`)

## 2026-05-29

### Added
- Local Ollama fallback tier plus Groq 429 retry; token-aware routing to keep
  oversized requests off low-ceiling providers. (`310d7fa`, `082f678`)

### Fixed
- Apply user content filters; block promos, intraday TA, and the RealVision /
  Raoul Pal Sui-promo segments. (`7ee7dbc`)

## 2026-05-26

### Fixed
- Honour `cooldown_enabled` in the outer pre-flight skip. (`20f2ae0`)

## 2026-05-13

### Changed
- Zero-spend budget semantics: route every Gemini call site through the free
  fallback chain. (`510cff1`)
