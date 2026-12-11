# Daily Audio Briefing

A desktop + web application that creates personalized audio news briefings from YouTube channels, articles, and newsletters using AI summarization and text-to-speech. Includes an automated scheduler that extracts data on a recurring schedule and exports to Google Sheets.

## Download

**[Download the latest release](https://github.com/wcfcarolina13/News-Summarizer/releases/latest)**

| Platform | Download |
|----------|----------|
| **macOS** | `DailyAudioBriefing-X.X.X-macOS.dmg` |
| **Windows** | `DailyAudioBriefing-X.X.X-Windows-Setup.exe` |

### Installation

**macOS:**
1. Download the `.dmg` file
2. Open it and drag "Daily Audio Briefing" to Applications
3. Launch from Applications folder

**Windows:**
1. Download the `-Setup.exe` file
2. Run the installer
3. Launch from Start Menu or Desktop shortcut

### Requirements

- **A free LLM provider key** (Groq, Cloudflare, Mistral, Ollama Cloud or OpenRouter — see `.env.example`). A Google Gemini key is optional: Gemini is the only paid provider and stays off unless `ENABLE_GEMINI=1`
- **FFmpeg** (optional, for audio compression):
  - macOS: `brew install ffmpeg`
  - Windows: `choco install ffmpeg` or [download manually](https://ffmpeg.org/download.html)

---

## Features

### Core Features
- **YouTube News Aggregation**: Fetches and summarizes videos from configured YouTube channels
- **AI-Powered Summarization**: Uses Google Gemini AI to create concise, audio-friendly summaries
- **Multiple Audio Formats**: Generate audio in both fast (gTTS) and high-quality (Kokoro TTS) modes
- **Date Range Processing**: Fetch news from specific date ranges or recent days
- **Voice Selection**: Choose from multiple voice presets for high-quality audio generation

### Direct Audio Mode
- **Convert Articles to Audio**: Skip summarization and convert article text directly to audio
- **Fetch Articles from URLs**: Paste one or multiple article URLs to fetch their content
- **Auto-fetch URLs**: Automatically detect and fetch URLs pasted in the text area
- **Text Cleaning**: rule-based by default (removes URLs, CTAs, formatting, etc. — no LLM, no key); `DAB_LLM_CLEAN=1` switches to the free LLM chain
- **Smart Filenames**: Audio files named by date and topic (e.g., `2025-12-28_bitcoin-etf-approval.wav`)

### Use it from Claude (or any MCP client)

The app ships an [MCP](https://modelcontextprotocol.io) server so an AI agent on your machine can turn text or article URLs into audio for you — no GUI open required.

1. Install the app (or clone this repo).
2. Register the server once:
   - Installed app (macOS): `"/Applications/Daily Audio Briefing.app/Contents/MacOS/dab-mcp" --install`
   - From source: `python3 daily_audio_briefing/mcp_server.py --install`
3. Restart Claude Code / Claude Desktop. Ask: *"Read this article to me"* with a URL, or paste text and ask for audio. Files land in the app's **Reading List** folder.

`--print-config` shows the JSON for other MCP clients; `--uninstall` removes it; `--check` verifies the install. Tools: `text_to_audio`, `urls_to_audio`, `get_job`, `list_jobs`, `list_voices`. Output lands in the app's Reading List folder only; the MCP server does not upload to Google Drive (removed 2026-12-11 ahead of Google's 2027-02-01 limits on agents calling Workspace APIs). The scheduled daily briefing has its own Drive upload, which runs only when `AUDIO_ENABLED=1` (see "Turning audio back on").

### Data Extraction
- **Newsletter Extraction**: Extract article links from newsletters (Beehiiv, Substack, etc.)
- **Grid Integration**: Match extracted entities to The Grid database
- **LLM Reasoning**: AI-powered suggestions for Grid profile updates
- **CSV Export**: Export extracted data with Grid matching results
- **Google Sheets Export**: Export directly to Google Sheets

### Automated Scheduler
- **Recurring Extraction Tasks**: Schedule data extraction to run hourly, daily, weekly, or on a custom interval
- **Google Sheets Export**: Automatically push extracted data to Google Sheets after each run
- **Task Management**: Enable/disable tasks, edit schedules, run tasks on demand
- **Column Configuration**: Use config defaults or define custom columns for Sheets export
- **Live Preview**: Preview how data will look in your spreadsheet before saving

#### Turning audio back on

The scheduled briefing's audio is **paused by default** (since 2026-12-11). Each daily run still fetches your sources, summarizes them and saves the text to `Week_N_YYYY/<date>_News.txt`, and logs one line saying audio is paused. To turn audio back on, add one line to `.env` (dev mode: `daily_audio_briefing/.env`) or the daemon's environment:

```
AUDIO_ENABLED=1
```

That re-enables, for the scheduled briefing only: the GPU readiness gate, the Kokoro/gTTS render of the MP3, and the Google Drive upload of the briefing (text + audio) to the task's Drive folder. It is read on every run, so no daemon restart is needed. Items summarized while audio is paused are marked processed, so they are not voiced retroactively once you turn it back on. The Audio page, the Reading List and `dab-mcp` are not affected by this switch.

*Future:* simplify the Drive upload setup so anyone can configure it themselves (productizing). Not started.

### Web Dashboard
- **Mobile-Friendly Interface**: Full-featured web app accessible from any device
- **All Desktop Features**: Summarize, extract, generate audio, and manage scheduler from the browser
- **In-App Guide**: Built-in user guide accessible from the header
- **Tooltips**: Hover over any field for helpful guidance

### Cost Controls
- **Monthly Budget Cap**: Set a dollar limit for Gemini API spending — never exceed what you set
- **Cooldown Mode**: When budget is exceeded, pipelines still collect raw data but skip AI summarization
- **Usage Dashboard**: Real-time progress bars showing daily/monthly call counts and cost estimates
- **Per-Task Tracking**: See which scheduled tasks are consuming the most API calls

### Additional Features
- **API Key Management**: Save, view, copy, and manage your API key securely
- **Transcription Support**: Transcribe audio files using faster-whisper (if installed on your system)

---

## Quick Start

1. **Launch the app**
2. **Add a free LLM provider key to `.env`** (the Gemini key field is optional and unused unless `ENABLE_GEMINI=1`)
3. **Configure news sources**: Click "Edit Sources" to add YouTube channels
4. **Fetch news**: Set date range and click "Get YouTube News"
5. **Generate audio**: Choose Fast (gTTS) or Quality (Kokoro) audio generation

---

## Customizing your briefing

This app ships **example** config files. Copy each `*.example.*` to its real name and edit it —
your real configs are gitignored, so they stay private.

| Copy this | To this | What it controls |
|-----------|---------|------------------|
| `.env.example` | `.env` | API keys (you only need ONE free provider to start) |
| `sources.example.json` | `sources.json` | YouTube channels / RSS feeds / newsletters to summarize |
| `custom_instructions.example.txt` | `custom_instructions.txt` | What the summarizer keeps vs. drops |
| `local_sources.example.json` | `local_sources.json` | (Optional) reuse markdown you already summarize elsewhere |

- **New here?** Start with **[CUSTOMIZING.md](CUSTOMIZING.md)** — a step-by-step setup walkthrough.
- **Want to bend the code?** See **[docs/POWER-USER-GUIDE.md](docs/POWER-USER-GUIDE.md)** — architecture,
  the extension seams, and how to customize with an AI assistant.

---

## Building from Source

For developers who want to build the app themselves:

### Prerequisites
- Python 3.10+
- pip

### Setup
```bash
git clone https://github.com/wcfcarolina13/News-Summarizer.git
cd News-Summarizer/daily_audio_briefing
pip install -r requirements-desktop.txt

# Set up your environment
cp .env.example .env          # Then edit .env with a free LLM provider key
cp sources.example.json sources.json  # Then edit with your own sources
```

**You must use your own API keys.** No admin keys are included in the repo.

- **Free LLM provider key** (one is enough): Groq, Cloudflare, Mistral, Ollama Cloud or OpenRouter — see `.env.example`
- **Gemini API key** (optional, paid): ignored unless `ENABLE_GEMINI=1` is set — [aistudio.google.com/apikey](https://aistudio.google.com/apikey)
- **Google Sheets** (optional): Create a [GCP service account](https://console.cloud.google.com/iam-admin/serviceaccounts), download the JSON key, and save it as `google_credentials.json` in this directory
- **Google Drive** (optional): Set up OAuth credentials and save as `drive_client_secret.json`

### Run from Source
```bash
python gui_app.py
```

### Build Installers

**macOS:**
```bash
python build_app.py
./create_dmg.sh
```

**Windows:**
```bash
build_windows.bat
```

Or use GitHub Actions - push a version tag to automatically build both installers:
```bash
git tag v1.0.0
git push --tags
```

---

## Web Dashboard (Server Mode)

The web dashboard provides a mobile-friendly interface for all features, plus an automated scheduler for hands-free data extraction.

### Running Locally

```bash
cd daily_audio_briefing
pip install -r requirements-server.txt
python web_app.py
# Opens at http://localhost:5001
```

### Deploy to Render.com (Free Tier)

1. Push to GitHub (use the `server-deploy` branch)
2. Create a new Web Service on [Render.com](https://render.com)
3. Connect your GitHub repository
4. Configure:
   - **Root Directory**: `daily_audio_briefing`
   - **Build Command**: `pip install -r requirements-server.txt`
   - **Start Command**: `gunicorn web_app:app --bind 0.0.0.0:$PORT --timeout 120 --workers 1`
5. Set environment variables in Render dashboard:
   - `SERVER_MODE=true` — Enables auto-start of scheduler
   - `GEMINI_API_KEY` — Your Google Gemini API key
   - `GOOGLE_CREDENTIALS_JSON` — Full JSON of service account credentials (for Sheets export)
6. Deploy

### Keep-Alive

Render's free tier sleeps after 15 minutes of inactivity. The app includes a built-in self-ping that uses the `RENDER_EXTERNAL_URL` env var (auto-set by Render). For additional reliability, set up [UptimeRobot](https://uptimerobot.com) (free) to ping your `/health` endpoint every 5 minutes.

> **Note**: The web dashboard is currently in alpha testing. You must provide your own API keys and Google credentials (see Setup above). No admin keys are included. There is no authentication on the web interface.

---

## Model Options

| Model | Speed | Limits |
|-------|-------|--------|
| `gemini-2.0-flash-exp` | Fastest | 4000 requests/min |
| `gemini-1.5-flash` | Balanced | 1500 requests/day |
| `gemini-1.5-pro` | Highest quality | 50 requests/day |

---

## Supported Sources

- **YouTube channels** (any public channel)
- **Substack** newsletters
- **Beehiiv** newsletters
- **Medium** articles
- **News sites** (CoinDesk, CoinTelegraph, Bloomberg, etc.)
- **Most article-based websites**

---

## Command Line Guide (Power Users)

For users who prefer command-line tools, several scripts can be run directly:

### ExecSum Newsletter Processor

Process ExecSum newsletters to extract market news for audio briefings:

```bash
cd daily_audio_briefing

# Process a single newsletter URL
python execsum_processor.py "https://execsum.beehiiv.com/p/your-newsletter-url"

# Process multiple URLs at once
python execsum_processor.py "https://url1" "https://url2" "https://url3"

# Process URLs from a file (one URL per line)
python execsum_processor.py --urls-file my_urls.txt

# Skip AI processing (basic extraction only)
python execsum_processor.py "https://url" --no-ai

# Custom output path
python execsum_processor.py "https://url" --output my_output.txt
```

Output files are saved to `Week_X_YYYY/execsum_digest_YYYY-MM-DD_HHMM.txt` by default.

### YouTube News Fetcher

Fetch and summarize videos from configured YouTube channels:

```bash
# Fetch last 7 days of videos
python get_youtube_news.py --days 7

# Fetch specific number of videos
python get_youtube_news.py --videos 10

# Fetch from date range
python get_youtube_news.py --start 2026-01-01 --end 2026-01-15
```

### Audio Generation

Generate audio from text files:

```bash
# Fast generation with gTTS
python make_audio.py input.txt output.mp3

# High-quality with Kokoro TTS
python make_audio_quality.py input.txt output.wav --voice af_sarah
```

### Main GUI Application

```bash
# Launch the desktop app from source
python gui_app.py
```

---

## Troubleshooting

| Problem | Solution |
|---------|----------|
| No summaries generated | Check that sources.json has valid YouTube channel URLs |
| API errors | Verify your API key is correct (click 👁 to check) |
| "API key expired" | Get a new key at aistudio.google.com |
| No audio output | Check gui_log.txt for error details |
| Article fetch failed | Some sites block automated access; try pasting content directly |
| Transcription not available | Install faster-whisper: `pip install faster-whisper` |
| Port 5001 in use (web app) | Set `PORT` env var: `PORT=5002 python web_app.py` |
| Scheduler task disappears (Render) | Render's free tier has ephemeral storage — tasks reset on redeploy |
| Sheets export fails | Ensure `GOOGLE_CREDENTIALS_JSON` is set and the service account has sheet access |

---

## Architecture

| File | Purpose |
|------|---------|
| `gui_app.py` | Main desktop GUI application (Tkinter) |
| `web_app.py` | Flask web dashboard (server mode) |
| `server_scheduler.py` | Flask-integrated scheduler for cloud deployment |
| `scheduler.py` | Automated extraction task scheduler |
| `data_csv_processor.py` | Data extraction and Grid enrichment |
| `source_fetcher.py` | Unified content fetching (YouTube, RSS, articles) |
| `source_processor.py` | Source type routing |
| `execsum_processor.py` | ExecSum newsletter processing |
| `get_youtube_news.py` | YouTube fetching and summarization |
| `sheets_manager.py` | Google Sheets export |
| `audio_generator.py` | Audio generation orchestration |
| `make_audio_quality.py` | High-quality Kokoro TTS |
| `voice_manager.py` | Voice preset management |
| `api_usage_tracker.py` | API call tracking, cost estimation, budget caps |
| `file_manager.py` | File I/O with frozen app support |
| `transcription_service.py` | Audio transcription with system Python detection |

**Config files**: `sources.json`, `instruction_profiles.json`, `scheduled_tasks.json`, `settings.json`
**Extraction configs**: `extraction_instructions/*.json` (per-source extraction rules)

---

## Roadmap

1. **Alpha (Current)** — Self-hosted. Bring your own API keys and credentials. macOS desktop app with budget controls.
2. **User Accounts** — Login system. Per-user API keys and Google credentials. Windows desktop build.
3. **Full Cloud** — Server-side audio generation. All features available via web browser.
4. **SaaS** — Multi-tenant platform. Per-user billing, subscription tiers, mobile apps.

---

## License

This project is provided as-is for personal use.

---

## Contributing

Issues and pull requests welcome at [GitHub](https://github.com/wcfcarolina13/News-Summarizer).
