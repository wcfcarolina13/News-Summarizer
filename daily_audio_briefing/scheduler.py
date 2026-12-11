"""
Scheduler Module - Background extraction and export automation

This module provides:
1. Scheduled task management (create, edit, delete, enable/disable)
2. Background thread that runs tasks at configured intervals
3. Auto-extraction from configured sources
4. Auto-export to Google Sheets
"""

import gc
import os
import sys
import json
import threading
import time
from datetime import datetime, timedelta
from typing import List, Dict, Optional, Callable
from dataclasses import dataclass, field, asdict
from enum import Enum


# --- Audio switch ---------------------------------------------------------
# The scheduled briefing's audio side (readiness gate, Kokoro/gTTS render, MP3,
# Drive upload) runs only when AUDIO_ENABLED is truthy. Default is OFF.
# Fetch + summarize + the saved text still run every day either way.
# Set AUDIO_ENABLED=1 in the environment or in the .env next to the data
# (dev mode: daily_audio_briefing/.env) to turn audio back on.
AUDIO_ENABLED_ENV = "AUDIO_ENABLED"
_TRUTHY = ("1", "true", "yes", "on")


def audio_enabled(data_dir: Optional[str] = None) -> bool:
    """True when AUDIO_ENABLED is set truthy in the environment or a .env file.

    Lookup order: process env, then <data_dir>/.env, then the script-dir .env.
    Read on every call so an edit to .env takes effect on the next run without
    restarting the daemon.
    """
    val = os.environ.get(AUDIO_ENABLED_ENV)
    if val is None:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        for env_path in dict.fromkeys(p for p in (
                os.path.join(data_dir, ".env") if data_dir else None,
                os.path.join(script_dir, ".env")) if p):
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith(AUDIO_ENABLED_ENV + "="):
                            val = line.split("=", 1)[1].split("#", 1)[0].strip().strip("'\"")
                            break
            except OSError:
                continue
            if val is not None:
                break
    return (val or "").strip().lower() in _TRUTHY


class ScheduleInterval(Enum):
    """Supported scheduling intervals."""
    HOURLY = "hourly"
    EVERY_6_HOURS = "every_6_hours"
    EVERY_12_HOURS = "every_12_hours"
    DAILY = "daily"
    WEEKLY = "weekly"
    CUSTOM_HOURS = "custom_hours"


@dataclass
class ScheduledTask:
    """A scheduled extraction task."""
    id: str
    name: str
    enabled: bool = True

    # Source configuration
    source_url: str = ""  # URL to extract from (Telegram, newsletter, etc.)
    config_name: str = "Default"  # Extraction config to use

    # Schedule settings
    interval: str = "daily"  # ScheduleInterval value
    custom_hours: int = 24  # For custom_hours interval
    run_at_time: str = "09:00"  # Time to run (HH:MM format) for daily/weekly
    run_on_day: int = 0  # Day of week (0=Monday) for weekly

    # Export settings
    export_to_sheets: bool = False
    spreadsheet_id: str = ""
    sheet_name: str = "Sheet1"
    include_headers: bool = False  # Only include headers on first export
    custom_columns: Optional[List[str]] = None  # Per-task column override (None = use config default)

    # Capabilities (optional enrichment steps during task execution)
    enrich_with_grid: bool = False  # Run Grid entity matching after extraction
    research_articles: bool = False  # Run article research for ecosystem mentions

    # Pipeline settings (only used when task_type == "briefing_pipeline")
    task_type: str = "extraction"  # "extraction" or "briefing_pipeline"
    audio_quality: str = "quality"  # "fast" (gTTS) or "quality" (Kokoro)
    audio_voice: str = "af_heart"  # Kokoro voice name
    upload_to_drive: bool = False
    drive_folder_id: str = ""
    source_filter: Optional[List[str]] = None  # None = all enabled sources

    # Runtime state (not persisted)
    last_run: Optional[str] = None  # ISO format datetime
    next_run: Optional[str] = None  # ISO format datetime
    last_result: str = ""  # Success/error message
    items_extracted: int = 0

    def to_dict(self) -> dict:
        """Convert to dictionary for JSON serialization."""
        return {
            "id": self.id,
            "name": self.name,
            "enabled": self.enabled,
            "source_url": self.source_url,
            "config_name": self.config_name,
            "interval": self.interval,
            "custom_hours": self.custom_hours,
            "run_at_time": self.run_at_time,
            "run_on_day": self.run_on_day,
            "export_to_sheets": self.export_to_sheets,
            "spreadsheet_id": self.spreadsheet_id,
            "sheet_name": self.sheet_name,
            "include_headers": self.include_headers,
            "custom_columns": self.custom_columns,
            "enrich_with_grid": self.enrich_with_grid,
            "research_articles": self.research_articles,
            "task_type": self.task_type,
            "audio_quality": self.audio_quality,
            "audio_voice": self.audio_voice,
            "upload_to_drive": self.upload_to_drive,
            "drive_folder_id": self.drive_folder_id,
            "source_filter": self.source_filter,
            "last_run": self.last_run,
            "next_run": self.next_run,
            "last_result": self.last_result,
            "items_extracted": self.items_extracted,
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'ScheduledTask':
        """Create from dictionary."""
        return cls(
            id=data.get("id", ""),
            name=data.get("name", "Untitled Task"),
            enabled=data.get("enabled", True),
            source_url=data.get("source_url", ""),
            config_name=data.get("config_name", "Default"),
            interval=data.get("interval", "daily"),
            custom_hours=data.get("custom_hours", 24),
            run_at_time=data.get("run_at_time", "09:00"),
            run_on_day=data.get("run_on_day", 0),
            export_to_sheets=data.get("export_to_sheets", False),
            spreadsheet_id=data.get("spreadsheet_id", ""),
            sheet_name=data.get("sheet_name", "Sheet1"),
            include_headers=data.get("include_headers", False),
            custom_columns=data.get("custom_columns"),
            enrich_with_grid=data.get("enrich_with_grid", False),
            research_articles=data.get("research_articles", False),
            task_type=data.get("task_type", "extraction"),
            audio_quality=data.get("audio_quality", "quality"),
            audio_voice=data.get("audio_voice", "af_heart"),
            upload_to_drive=data.get("upload_to_drive", False),
            drive_folder_id=data.get("drive_folder_id", ""),
            source_filter=data.get("source_filter"),
            last_run=data.get("last_run"),
            next_run=data.get("next_run"),
            last_result=data.get("last_result", ""),
            items_extracted=data.get("items_extracted", 0),
        )


def get_scheduler_config_path(data_dir: Optional[str] = None) -> str:
    """Get path to scheduler configuration file.

    Args:
        data_dir: Override data directory (used in server mode).
                  If None, uses frozen app or development mode paths.
    """
    if data_dir:
        os.makedirs(data_dir, exist_ok=True)
        return os.path.join(data_dir, "scheduled_tasks.json")
    elif getattr(sys, 'frozen', False):
        # Running as frozen app
        if sys.platform == 'darwin':
            app_support = os.path.expanduser("~/Library/Application Support/Daily Audio Briefing")
        elif sys.platform == 'win32':
            app_support = os.path.join(os.environ.get("APPDATA", ""), "Daily Audio Briefing")
        else:
            app_support = os.path.expanduser("~/.daily-audio-briefing")
        os.makedirs(app_support, exist_ok=True)
        return os.path.join(app_support, "scheduled_tasks.json")
    else:
        # Development mode
        return os.path.join(os.path.dirname(__file__), "scheduled_tasks.json")


class Scheduler:
    """Background scheduler for automated extraction tasks."""

    def __init__(self, on_task_complete: Optional[Callable] = None,
                 on_progress: Optional[Callable] = None,
                 on_task_start: Optional[Callable] = None,
                 server_mode: bool = False, data_dir: Optional[str] = None):
        """
        Initialize the scheduler.

        Args:
            on_task_complete: Callback function(task, success, message) called after each task runs
            on_progress: Callback function(task_id, message) called with progress log lines during execution
            on_task_start: Callback function(task) called when a task begins executing
            server_mode: If True, log to stdout and skip OS-level daemon operations
            data_dir: Override data directory for config/task files (used in server mode)
        """
        self.tasks: List[ScheduledTask] = []
        self.running = False
        self.server_mode = server_mode
        self.data_dir = data_dir
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._on_task_complete = on_task_complete
        self._on_task_start = on_task_start
        self._on_progress = on_progress
        self._lock = threading.Lock()
        self._running_tasks: set = set()  # Per-task mutex: track running task IDs
        # task_id -> (start_epoch, task_name). Feeds overdue_tasks() so the
        # daemon's watchdog can spot a task that hung and will never return.
        self._running_since: Dict[str, tuple] = {}
        self._tasks_loaded = False

        # In server mode, defer load_tasks() to the background thread so
        # Sheets API calls don't block gunicorn worker boot (120s timeout).
        if not server_mode:
            self.load_tasks()
            self._tasks_loaded = True

    def load_tasks(self):
        """Load scheduled tasks with multi-tier fallback.

        Priority:
        1. Config file on disk (always preferred if it exists)
        2. Google Sheets _scheduler_config tab (survives Render redeploys)
        3. SCHEDULED_TASKS_JSON env var (initial seed / emergency fallback)
        """
        config_path = get_scheduler_config_path(self.data_dir)
        loaded_from = None

        # Snapshot current in-memory last_run before replacing self.tasks.
        # If a task is mid-execution, its last_run was already set to now (before
        # execution started) but save_tasks() hasn't been called yet.  Preserving
        # the more-recent in-memory value prevents load_tasks() from re-scheduling
        # a catch-up for a task that is already running today.
        in_memory_last_run = {t.id: t.last_run for t in self.tasks}

        if os.path.exists(config_path):
            try:
                with open(config_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self.tasks = [ScheduledTask.from_dict(t) for t in data.get("tasks", [])]
                    loaded_from = "file"
            except Exception as e:
                print(f"[Scheduler] Error loading tasks from file: {e}")
                self.tasks = []

        # Restore in-memory last_run where it is more recent than what's on disk
        now_date = datetime.now().date()
        for task in self.tasks:
            mem_lr = in_memory_last_run.get(task.id)
            if mem_lr:
                try:
                    mem_dt = datetime.fromisoformat(mem_lr)
                    disk_dt = datetime.fromisoformat(task.last_run) if task.last_run else None
                    if disk_dt is None or mem_dt > disk_dt:
                        task.last_run = mem_lr
                except (ValueError, TypeError):
                    pass

        # Fallback 1: Google Sheets persistence (server mode)
        if not self.tasks and self.server_mode:
            sheet_data = self._load_from_sheets()
            if sheet_data:
                try:
                    self.tasks = [ScheduledTask.from_dict(t) for t in sheet_data.get("tasks", [])]
                    loaded_from = "sheets"
                    self._write_tasks_to_file(config_path)
                except Exception as e:
                    print(f"[Scheduler] Error parsing tasks from Sheets: {e}")
                    self.tasks = []

        # Fallback 2: env var (initial seed / emergency)
        if not self.tasks:
            env_tasks = os.environ.get('SCHEDULED_TASKS_JSON')
            if env_tasks:
                try:
                    data = json.loads(env_tasks)
                    self.tasks = [ScheduledTask.from_dict(t) for t in data.get("tasks", [])]
                    loaded_from = "env:SCHEDULED_TASKS_JSON"
                    self._write_tasks_to_file(config_path)
                except Exception as e:
                    print(f"[Scheduler] Error loading tasks from env var: {e}")
                    self.tasks = []

        # Recalculate next run times
        now = datetime.now()
        for task in self.tasks:
            if task.enabled:
                # A briefing whose GPU-heavy render was deferred (waiting for the GPU
                # to free up) keeps a SHORT retry cadence — don't reset it to the daily
                # schedule. load_tasks() runs every 60s, so without this the +15min
                # retry set by the readiness gate would be clobbered within a minute
                # (the same class of bug as the catch-up race). The pending-render
                # sidecar manifest is the durable signal.
                if self._has_pending_render(task):
                    valid_future = False
                    if task.next_run:
                        try:
                            nr = datetime.fromisoformat(task.next_run)
                            valid_future = now < nr <= now + timedelta(hours=1)
                        except (ValueError, TypeError):
                            valid_future = False
                    if not valid_future:
                        # Overdue / missing (e.g. woke from sleep) → fire promptly.
                        task.next_run = (now + timedelta(seconds=10)).isoformat()
                    continue

                # Check if task was never run OR was last run on a previous day
                # and its scheduled time already passed today — run it soon to catch up
                task_missed = False
                if task.interval == "daily" and task.run_at_time:
                    try:
                        hour, minute = map(int, task.run_at_time.split(":"))
                        scheduled_today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                        if scheduled_today <= now:
                            # Scheduled time already passed today
                            if not task.last_run:
                                # Never ran — definitely missed
                                task_missed = True
                            else:
                                try:
                                    last_run_dt = datetime.fromisoformat(task.last_run)
                                    if last_run_dt.date() < now.date():
                                        # Last ran on a previous day — missed today's run
                                        task_missed = True
                                except (ValueError, TypeError):
                                    task_missed = True
                    except (ValueError, TypeError):
                        pass

                if task_missed:
                    # Schedule to run in 10 seconds to catch up
                    # (must be shorter than _run_loop's 30s check interval
                    #  to avoid race with periodic load_tasks() resetting next_run)
                    catchup_time = now + timedelta(seconds=10)
                    task.next_run = catchup_time.isoformat()
                    print(f"[Scheduler] Task '{task.name}' missed today's run — scheduling catch-up in 10s")
                else:
                    task.next_run = self._calculate_next_run(task)

        if loaded_from and self.tasks:
            print(f"[Scheduler] Loaded {len(self.tasks)} task(s) from {loaded_from}")

    def _write_tasks_to_file(self, config_path: str):
        """Write tasks to file (internal helper)."""
        try:
            data = {"tasks": [t.to_dict() for t in self.tasks]}
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            print(f"[Scheduler] Error writing tasks to file: {e}")

    def save_tasks(self):
        """Save scheduled tasks to config file and (in server mode) to Google Sheets."""
        config_path = get_scheduler_config_path(self.data_dir)
        data = {"tasks": [t.to_dict() for t in self.tasks]}

        self._write_tasks_to_file(config_path)

        # In server mode, persist to Google Sheets (survives redeploys)
        if self.server_mode:
            self._save_to_sheets(data)

    # --- Google Sheets persistence helpers ---

    def _get_persistence_sheet_id(self) -> Optional[str]:
        """Get the spreadsheet ID used for config persistence."""
        return os.environ.get('SCHEDULER_SHEET_ID')

    def _save_to_sheets(self, data: dict):
        """Write tasks JSON to the _scheduler_config tab of the persistence sheet."""
        sheet_id = self._get_persistence_sheet_id()
        if not sheet_id:
            return

        try:
            from sheets_manager import is_sheets_available, get_sheets_service
            if not is_sheets_available():
                return

            service = get_sheets_service()
            json_str = json.dumps(data, indent=2)

            # Ensure the _scheduler_config tab exists
            try:
                service.spreadsheets().values().get(
                    spreadsheetId=sheet_id,
                    range='_scheduler_config!A1'
                ).execute()
            except Exception:
                # Tab doesn't exist — create it
                try:
                    service.spreadsheets().batchUpdate(
                        spreadsheetId=sheet_id,
                        body={'requests': [{'addSheet': {'properties': {'title': '_scheduler_config'}}}]}
                    ).execute()
                except Exception:
                    pass  # Tab might already exist in a race

            # Write JSON to cell A1
            service.spreadsheets().values().update(
                spreadsheetId=sheet_id,
                range='_scheduler_config!A1',
                valueInputOption='RAW',
                body={'values': [[json_str]]}
            ).execute()
            print(f"[Scheduler] Saved {len(data.get('tasks', []))} task(s) to Sheets persistence")
        except Exception as e:
            print(f"[Scheduler] Warning: Could not save to Sheets: {e}")

    def _load_from_sheets(self) -> Optional[dict]:
        """Read tasks JSON from the _scheduler_config tab of the persistence sheet."""
        sheet_id = self._get_persistence_sheet_id()
        if not sheet_id:
            return None

        try:
            from sheets_manager import is_sheets_available, get_sheets_service
            if not is_sheets_available():
                return None

            service = get_sheets_service()
            result = service.spreadsheets().values().get(
                spreadsheetId=sheet_id,
                range='_scheduler_config!A1'
            ).execute()
            values = result.get('values', [])
            if values and values[0]:
                data = json.loads(values[0][0])
                print(f"[Scheduler] Read config from Sheets persistence")
                return data
        except Exception as e:
            print(f"[Scheduler] Could not load from Sheets: {e}")
        return None

    def add_task(self, task: ScheduledTask) -> bool:
        """Add a new scheduled task."""
        with self._lock:
            # Generate unique ID if not set
            if not task.id:
                task.id = f"task_{int(time.time() * 1000)}"

            # Calculate next run time
            if task.enabled:
                task.next_run = self._calculate_next_run(task)

            self.tasks.append(task)
            self.save_tasks()
            return True

    def update_task(self, task_id: str, updates: dict) -> bool:
        """Update an existing task."""
        with self._lock:
            for task in self.tasks:
                if task.id == task_id:
                    for key, value in updates.items():
                        if hasattr(task, key):
                            setattr(task, key, value)
                    # Recalculate next run if schedule changed
                    if task.enabled:
                        task.next_run = self._calculate_next_run(task)
                    self.save_tasks()
                    return True
            return False

    def delete_task(self, task_id: str) -> bool:
        """Delete a scheduled task."""
        with self._lock:
            for i, task in enumerate(self.tasks):
                if task.id == task_id:
                    del self.tasks[i]
                    self.save_tasks()
                    return True
            return False

    def get_task(self, task_id: str) -> Optional[ScheduledTask]:
        """Get a task by ID."""
        for task in self.tasks:
            if task.id == task_id:
                return task
        return None

    def _calculate_retry_run(self, minutes: int) -> str:
        """A short retry time `minutes` from now, for a briefing whose GPU-heavy
        render was deferred (machine busy). Distinct from the daily _calculate_next_run
        so the deferral re-fires soon instead of waiting until tomorrow."""
        try:
            minutes = max(1, int(minutes))
        except (TypeError, ValueError):
            minutes = 15
        return (datetime.now() + timedelta(minutes=minutes)).isoformat()

    def _calculate_next_run(self, task: ScheduledTask) -> str:
        """Calculate the next run time for a task."""
        now = datetime.now()

        if task.interval == "hourly":
            # Next hour, at the start
            next_run = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

        elif task.interval == "every_6_hours":
            # Find next 6-hour mark (0, 6, 12, 18)
            current_hour = now.hour
            next_hour = ((current_hour // 6) + 1) * 6
            if next_hour >= 24:
                next_run = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            else:
                next_run = now.replace(hour=next_hour, minute=0, second=0, microsecond=0)

        elif task.interval == "every_12_hours":
            # Find next 12-hour mark (0, 12)
            current_hour = now.hour
            if current_hour < 12:
                next_run = now.replace(hour=12, minute=0, second=0, microsecond=0)
            else:
                next_run = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)

        elif task.interval == "daily":
            # Run at specified time
            try:
                hour, minute = map(int, task.run_at_time.split(":"))
            except:
                hour, minute = 9, 0
            next_run = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if next_run <= now:
                next_run += timedelta(days=1)

        elif task.interval == "weekly":
            # Run on specified day at specified time
            try:
                hour, minute = map(int, task.run_at_time.split(":"))
            except:
                hour, minute = 9, 0
            days_ahead = task.run_on_day - now.weekday()
            if days_ahead < 0 or (days_ahead == 0 and now.hour * 60 + now.minute >= hour * 60 + minute):
                days_ahead += 7
            next_run = now.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=days_ahead)

        elif task.interval == "custom_hours":
            # Run every N hours from now
            next_run = now + timedelta(hours=task.custom_hours)

        else:
            # Default to daily
            next_run = now + timedelta(days=1)

        return next_run.isoformat()

    def start(self):
        """Start the background scheduler thread."""
        if self.running:
            return

        self.running = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        print("[Scheduler] Started")

    def stop(self):
        """Stop the background scheduler thread."""
        if not self.running:
            return

        self.running = False
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        print("[Scheduler] Stopped")

    def _run_loop(self):
        """Main scheduler loop - checks for tasks to run."""
        # In server mode, load tasks here (background thread) instead of __init__
        # to avoid blocking gunicorn worker boot with slow Sheets API calls.
        if not self._tasks_loaded:
            try:
                self.load_tasks()
                self._tasks_loaded = True
            except Exception as e:
                print(f"[Scheduler] Error loading tasks in background: {e}")

        # Log API budget status on startup so Render logs show protection state
        try:
            from api_usage_tracker import get_tracker
            tracker = get_tracker()
            stats = tracker.get_stats()
            budget = stats.get('monthly_budget_usd', 0)
            cost = stats.get('monthly_cost_estimate', 0)
            daily = stats.get('daily_calls', 0)
            daily_limit = stats.get('daily_limit', 500)
            enabled = stats.get('limits_enabled', True)
            cooldown = stats.get('cooldown_enabled', True)
            if cooldown:
                cap_str = f"${budget:.2f}" if budget > 0 else "$0 (zero-spend → Groq fallback)"
            else:
                cap_str = "uncapped (cooldown OFF)"
            print(f"[Scheduler] API budget status: "
                  f"daily={daily}/{daily_limit}, "
                  f"monthly_cost=${cost:.4f}/{cap_str}, "
                  f"limits={'ON' if enabled else 'OFF'}, "
                  f"cooldown={'ON' if cooldown else 'OFF'}")
            if not cooldown:
                print(f"[Scheduler] WARNING: cooldown disabled — Gemini spend is uncapped. "
                      f"Set API_COOLDOWN_ENABLED=true to re-enable the dollar cap.")
        except Exception:
            pass

        while not self._stop_event.is_set():
            try:
                now = datetime.now()

                # Collect tasks due to run (under lock), then execute outside lock
                tasks_to_run = []
                with self._lock:
                    for task in self.tasks:
                        if not task.enabled or not task.next_run:
                            continue
                        try:
                            next_run = datetime.fromisoformat(task.next_run)
                            if now >= next_run:
                                tasks_to_run.append(task)
                        except Exception as e:
                            print(f"[Scheduler] Error checking task {task.name}: {e}")

                # Execute outside lock so other operations aren't blocked
                for task in tasks_to_run:
                    if self._stop_event.is_set():
                        break
                    self._execute_task(task)

                # Check every 30 seconds
                self._stop_event.wait(30)

            except Exception as e:
                print(f"[Scheduler] Error in run loop: {e}")
                self._stop_event.wait(60)

    def _log(self, task_id: str, message: str):
        """Print and optionally forward progress to the GUI callback."""
        print(message)
        if self._on_progress:
            try:
                self._on_progress(task_id, message)
            except Exception:
                pass

    def _mark_running(self, task_id: str, task_name: str = ""):
        """Register a task as running.

        Keeps the per-task mutex and the watchdog's start-time map in lockstep;
        they must never drift, or the watchdog either misses a hang or reports
        a phantom one.
        """
        self._running_tasks.add(task_id)
        self._running_since[task_id] = (time.time(), task_name)

    def _unmark_running(self, task_id: str):
        """Clear a task's running state. Safe for a task that never started."""
        self._running_tasks.discard(task_id)
        self._running_since.pop(task_id, None)

    def overdue_tasks(self, max_seconds: float) -> List[tuple]:
        """Return (task_id, name, elapsed_seconds) for tasks running too long.

        A hung task never returns and never raises, so it reaches no completion
        callback and nothing in the normal path can report it (2026-08: a
        timeout-less socket read held the daemon for ~33h in silence). The
        daemon polls this instead. See tests/test_task_watchdog.py.
        """
        now = time.time()
        overdue = []
        for task_id, (started, name) in list(self._running_since.items()):
            elapsed = now - started
            if elapsed > max_seconds:
                overdue.append((task_id, name, elapsed))
        return overdue

    def _execute_task(self, task: ScheduledTask):
        """Execute a scheduled task. Guarded by mutex to prevent concurrent runs."""
        # Per-task mutex: skip if THIS task is already running
        if task.id in self._running_tasks:
            print(f"[Scheduler] Skipping '{task.name}' — already running")
            return
        self._mark_running(task.id, task.name)

        # Notify listeners that task is starting
        if self._on_task_start:
            try:
                self._on_task_start(task)
            except Exception:
                pass

        # Pre-flight budget check: only hard-skip when cooldown is disabled.
        # With cooldown enabled (the default), tasks must be allowed to run so
        # the Gemini→Groq fallback chain can handle calls — budget=0 is the
        # configured "literal zero-spend, route everything to Groq" mode.
        # See api_usage_tracker.py:497 and _execute_pipeline_task's inner check.
        from api_usage_tracker import set_current_task, clear_current_task, get_tracker
        tracker = get_tracker()
        if tracker.is_cooldown_active():
            limits = tracker._data.get("limits", {})
            cooldown_enabled = limits.get("cooldown_enabled", True)
            if not cooldown_enabled:
                stats = tracker.get_stats()
                cost = stats.get('monthly_cost_estimate', 0)
                budget = stats.get('monthly_budget_usd', 0)
                msg = f"Skipped — API budget exhausted (${cost:.4f} / ${budget:.2f})"
                self._log(task.id, f"[Scheduler] Task '{task.name}': {msg}")
                task.last_result = msg
                task.next_run = self._calculate_next_run(task)
                self.save_tasks()
                self._unmark_running(task.id)
                if self._on_task_complete:
                    self._on_task_complete(task, False, msg)
                return
            # Cooldown enabled: fall through. Pipeline tasks handle cooldown
            # at scheduler.py:845; extraction tasks rely on generate_with_fallback
            # to route BudgetExceeded → Groq.
            self._log(
                task.id,
                f"[Scheduler] Task '{task.name}': budget exhausted but cooldown active — proceeding with fallback chain",
            )
        if not tracker.check_limit():
            stats = tracker.get_stats()
            daily = stats.get('daily_calls', 0)
            monthly = stats.get('monthly_calls', 0)
            msg = f"Skipped — API call limit reached (daily={daily}, monthly={monthly})"
            self._log(task.id, f"[Scheduler] Task '{task.name}': {msg}")
            task.last_result = msg
            task.next_run = self._calculate_next_run(task)
            self.save_tasks()
            self._unmark_running(task.id)
            if self._on_task_complete:
                self._on_task_complete(task, False, msg)
            return

        # Set task context for API usage attribution
        set_current_task(task.id, task.name)

        self._log(task.id, f"[Scheduler] Running task: {task.name}")
        task.last_run = datetime.now().isoformat()

        try:
            # Route to pipeline executor for briefing tasks
            if task.task_type == "briefing_pipeline":
                pipeline_result = self._execute_pipeline_task(task)

                if pipeline_result == "__DEFER__":
                    # The render was held back (GPU busy). _execute_pipeline_task
                    # already set a short retry next_run; DON'T overwrite it with the
                    # daily schedule, and don't fire the completion callback — the
                    # briefing is still pending, not done.
                    self._sync_task_state(task)
                    self.save_tasks()
                    return

                # Calculate next run and save
                task.next_run = self._calculate_next_run(task)
                self._sync_task_state(task)
                self.save_tasks()

                if self._on_task_complete:
                    is_success = not task.last_result.startswith("Error")
                    self._on_task_complete(task, is_success, task.last_result)
                return

            # Import here to avoid circular imports
            from data_csv_processor import DataCSVProcessor, ExtractionConfig, load_custom_instructions

            # Create processor — use lean config in server mode (512MB limit)
            config = ExtractionConfig()
            if self.server_mode:
                config.max_workers = 2
                config.resolve_redirects = False
            processor = DataCSVProcessor(config)

            # Load custom instructions if not default
            custom_instructions = None
            if task.config_name != "Default":
                config_file = task.config_name.lower().replace(" ", "_") + ".json"
                config_path = os.path.join(os.path.dirname(__file__), "extraction_instructions", config_file)
                if os.path.exists(config_path):
                    custom_instructions = load_custom_instructions(config_path)
                    self._log(task.id, f"[Scheduler] Loaded config: {task.config_name}")

            # Normalize URL - ensure it has a scheme
            source_url = task.source_url.strip()
            if source_url and not source_url.startswith(('http://', 'https://')):
                source_url = 'https://' + source_url

            self._log(task.id, f"[Scheduler] Fetching: {source_url[:80]}...")

            # Extract items
            items = processor.process_url(source_url, custom_instructions)
            task.items_extracted = len(items)
            self._log(task.id, f"[Scheduler] Extracted {len(items)} items")

            # Enrich with Grid entity matching (if enabled)
            if task.enrich_with_grid and items:
                try:
                    self._log(task.id, f"[Scheduler] Enriching {len(items)} items with Grid data...")
                    items = processor.enrich_with_grid(items)
                    matched = sum(1 for i in items if i.custom_fields.get('grid_matched'))
                    self._log(task.id, f"[Scheduler] Grid enrichment: {matched}/{len(items)} items matched")
                except Exception as e:
                    self._log(task.id, f"[Scheduler] Grid enrichment error (continuing): {e}")

            # Research articles for ecosystem mentions (if enabled)
            if task.research_articles and items:
                try:
                    self._log(task.id, f"[Scheduler] Researching articles for {len(items)} items...")
                    items = processor.research_articles(items, all_items=True)
                    self._log(task.id, f"[Scheduler] Article research complete")
                except Exception as e:
                    self._log(task.id, f"[Scheduler] Article research error (continuing): {e}")

            # Export to Google Sheets if enabled
            if task.export_to_sheets and items and task.spreadsheet_id:
                try:
                    from sheets_manager import (
                        export_items_to_sheet, is_sheets_available, resolve_sheet_name,
                        deduplicate_sheet, sort_sheet_by_date
                    )

                    if is_sheets_available():
                        self._log(task.id, f"[Scheduler] Exporting to Google Sheets...")
                        # Auto-detect renamed sheet tabs
                        resolved_name = resolve_sheet_name(task.spreadsheet_id, task.sheet_name)
                        if resolved_name and resolved_name != task.sheet_name:
                            self._log(task.id, f"[Scheduler] Sheet tab renamed: '{task.sheet_name}' → '{resolved_name}'")
                            task.sheet_name = resolved_name

                        if not resolved_name:
                            task.last_result = (
                                f"Extracted {len(items)} items, "
                                f"Sheets error: tab '{task.sheet_name}' not found"
                            )
                        else:
                            # Get columns: task override > config default
                            columns = task.custom_columns
                            if not columns and custom_instructions:
                                columns = custom_instructions.get('csv_columns')

                            result = export_items_to_sheet(
                                items=items,
                                spreadsheet_id=task.spreadsheet_id,
                                sheet_name=task.sheet_name,
                                columns=columns,
                                include_headers=task.include_headers
                            )

                            updated = result.get('updates', {}).get('updatedRows', len(items))
                            task.last_result = f"Success: {len(items)} items → {updated} rows to Sheets"
                            self._log(task.id, f"[Scheduler] {task.last_result}")

                            # Auto-deduplicate and sort the sheet after each export
                            try:
                                dedup_result = deduplicate_sheet(
                                    task.spreadsheet_id, task.sheet_name
                                )
                                removed = dedup_result.get('removed_count', 0) if isinstance(dedup_result, dict) else 0
                                if removed > 0:
                                    self._log(task.id, f"[Scheduler] Cleaned {removed} duplicate/empty rows")
                                sort_sheet_by_date(
                                    task.spreadsheet_id, task.sheet_name
                                )
                            except Exception as dedup_err:
                                self._log(task.id, f"[Scheduler] Dedup/sort warning: {dedup_err}")
                    else:
                        task.last_result = f"Extracted {len(items)} items (Sheets not configured)"
                        self._log(task.id, f"[Scheduler] {task.last_result}")
                except Exception as e:
                    task.last_result = f"Extracted {len(items)} items, Sheets error: {str(e)[:50]}"
                    self._log(task.id, f"[Scheduler] {task.last_result}")
            else:
                task.last_result = f"Success: Extracted {len(items)} items"
                self._log(task.id, f"[Scheduler] {task.last_result}")

            # Calculate next run
            task.next_run = self._calculate_next_run(task)
            self._sync_task_state(task)
            self.save_tasks()

            # Callback
            if self._on_task_complete:
                self._on_task_complete(task, True, task.last_result)

        except Exception as e:
            task.last_result = f"Error: {str(e)[:100]}"
            task.next_run = self._calculate_next_run(task)
            self._sync_task_state(task)
            self.save_tasks()

            if self._on_task_complete:
                self._on_task_complete(task, False, task.last_result)

            self._log(task.id, f"[Scheduler] Task failed: {e}")

        finally:
            clear_current_task()
            self._unmark_running(task.id)
            # Force garbage collection after task to reclaim memory (512MB limit)
            gc.collect()

    def _sync_task_state(self, task: ScheduledTask):
        """Sync a task's mutable state back into self.tasks by ID.

        load_tasks() replaces self.tasks every 60s. If a task is mid-execution
        when that happens, save_tasks() would write the stale version loaded from
        disk (with yesterday's last_run), causing the catch-up loop to re-trigger
        forever. This method ensures the in-memory task state wins before we save.
        """
        with self._lock:
            for t in self.tasks:
                if t.id == task.id:
                    t.last_run = task.last_run
                    t.next_run = task.next_run
                    t.last_result = task.last_result
                    t.items_extracted = task.items_extracted
                    break

    def _execute_pipeline_task(self, task: ScheduledTask):
        """Execute a briefing pipeline task: fetch → summarize → audio → Drive.

        Steps 5-6 (plus the readiness gate) run only when AUDIO_ENABLED is on;
        with it off (the default) the run stops after saving the text.

        Steps:
            1. Load and filter sources from sources.json
            2. Fetch + AI-summarize via SourceFetcher
            3. Format text for audio narration
            4. Save summary text to Week_N_YYYY folder
            5. Generate audio via TTS subprocess (skip in server mode)
            6. Upload audio to Google Drive (if configured)
        """
        from source_fetcher import load_sources, SourceFetcher, format_items_for_audio
        from local_markdown_source import load_local_markdown_items, commit_voiced_items
        from file_manager import FileManager

        fm = FileManager()

        # --- Audio switch (AUDIO_ENABLED, default off): one log line every run. ---
        audio_on = audio_enabled(fm.base_dir)
        if not audio_on:
            self._log(task.id, "[Pipeline] Audio paused (AUDIO_ENABLED is off): fetch + summarize + "
                               "save text only; no TTS, no MP3, no Drive upload. "
                               "Set AUDIO_ENABLED=1 in .env to resume.")

        # Summarising runs on llm_fallback's FREE chain (Groq/Cloudflare/.../local
        # Ollama). A Gemini key is optional and is only handed to SourceFetcher
        # under ENABLE_GEMINI=1; without the flag the key is not even loaded, so
        # the paid API is unreachable from this pipeline.
        from api_usage_tracker import gemini_enabled
        api_key = (fm.load_api_key() or os.environ.get("GEMINI_API_KEY", "")) if gemini_enabled() else ""
        if not api_key:
            self._log(task.id, "[Pipeline] Gemini off (ENABLE_GEMINI unset, or no key) — summarising on the free chain only")

        # --- Pre-flight budget check ---
        from api_usage_tracker import get_tracker
        tracker = get_tracker()
        _cooldown_active = False
        if tracker.is_over_budget():
            limits = tracker._data.get("limits", {})
            if not limits.get("cooldown_enabled", True):
                # Cooldown disabled + over budget = skip entirely
                task.last_result = "Skipped: monthly budget exceeded (cooldown disabled)"
                self._log(task.id, f"[Pipeline] {task.last_result}")
                return
            else:
                # Cooldown enabled = run but Gemini calls will gracefully degrade
                _cooldown_active = True
                self._log(
                    task.id,
                    "[Pipeline] Budget exceeded — running in cooldown mode (raw content only)",
                )

        # --- Step 1: Load and filter sources ---
        script_dir = os.path.dirname(os.path.abspath(__file__))
        data_dir = fm.base_dir
        sources_json = os.path.join(data_dir, "sources.json")
        channels_txt = os.path.join(data_dir, "channels.txt")

        # Platform-specific Application Support path (user data from frozen app)
        if sys.platform == "darwin":
            _app_support = os.path.expanduser("~/Library/Application Support/Daily Audio Briefing")
        elif sys.platform == "win32":
            _app_support = os.path.join(os.environ.get("APPDATA", ""), "Daily Audio Briefing")
        else:
            _app_support = os.path.expanduser("~/.daily-audio-briefing")

        # Fallback chain: data_dir -> App Support -> bundled -> example
        if not os.path.exists(sources_json):
            _app_sources = os.path.join(_app_support, "sources.json")
            if os.path.exists(_app_sources):
                sources_json = _app_sources
        if not os.path.exists(sources_json):
            sources_json = os.path.join(script_dir, "sources.json")
            if getattr(sys, "frozen", False):
                sources_json = os.path.join(sys._MEIPASS, "sources.json")
        if not os.path.exists(sources_json):
            example_json = os.path.join(script_dir, "sources.example.json")
            if os.path.exists(example_json):
                sources_json = example_json

        # Same fallback for channels.txt
        if not os.path.exists(channels_txt):
            _app_channels = os.path.join(_app_support, "channels.txt")
            if os.path.exists(_app_channels):
                channels_txt = _app_channels
        if not os.path.exists(channels_txt):
            channels_txt = os.path.join(script_dir, "channels.txt")
            if getattr(sys, "frozen", False):
                channels_txt = os.path.join(sys._MEIPASS, "channels.txt")

        self._log(task.id, f"[Pipeline] Loading sources from: {sources_json}")
        sources = load_sources(sources_json, channels_txt)

        if task.source_filter:
            sources = [s for s in sources if s.name in task.source_filter]

        enabled = [s for s in sources if s.enabled]
        if not enabled:
            task.last_result = "Error: No enabled sources found"
            self._log(task.id, f"[Pipeline] {task.last_result}")
            return

        self._log(task.id, f"[Pipeline] Fetching from {len(enabled)} sources...")

        # --- Checkpoint: skip fetch/summarize/TTS if output already exists ---
        import datetime as dt_module
        today = dt_module.date.today()
        year, week, _ = today.isocalendar()
        week_folder = os.path.join(data_dir, f"Week_{week}_{year}")
        summary_path = os.path.join(week_folder, f"{today.isoformat()}_News.txt")
        audio_path = os.path.join(week_folder, f"{today.isoformat()}_News.mp3")

        if not audio_on:
            # A render deferred before the pause must not keep the 15-min retry alive.
            self._pipeline_discard_render_manifest(data_dir)
            if os.path.exists(summary_path):
                task.last_result = "OK (audio paused): today's summary already saved"
                self._log(task.id, f"[Pipeline] {task.last_result}")
                return

        # Full checkpoint: both summary + audio already done → just upload.
        if os.path.exists(summary_path) and (self.server_mode or os.path.exists(audio_path)):
            self._log(task.id, f"[Pipeline] Checkpoint: summary+audio already exist, skipping to Drive upload")
            audio_file = audio_path if os.path.exists(audio_path) else None
            delivered = self._pipeline_drive_upload(task, summary_path, audio_file, data_dir, 0)
            # If a previously-deferred render finally reaches Drive here, commit the
            # caches its (now-gone) fetcher was holding, so today's videos aren't
            # re-fetched tomorrow.
            if delivered:
                self._pipeline_commit_render_manifest(data_dir, today, task.id)
                return
            # Upload failed again (e.g. Drive timeout) — retry soon rather than waiting
            # for the next daily run. fetcher is None on this checkpoint path.
            retry = self._maybe_defer_upload_retry(task, data_dir, today, None, [])
            return retry if retry else None

        # Partial checkpoint: summary text exists but audio is missing (e.g. previous
        # TTS run timed out). Resume from the TTS step using the saved text instead
        # of re-fetching from sources and re-summarizing (which would waste API quota).
        fetcher = None
        local_items = []   # local-markdown notes voiced this run; cache-committed only on delivery
        resume_from_tts = False
        if os.path.exists(summary_path):
            try:
                with open(summary_path, "r", encoding="utf-8") as f:
                    text = f.read()
                if text.strip():
                    self._log(task.id, f"[Pipeline] Checkpoint: summary exists but audio missing — resuming at TTS ({len(text)} chars)")
                    resume_from_tts = True
                    items = []  # unknown; count not available on resume
            except Exception as e:
                self._log(task.id, f"[Pipeline] Could not read existing summary ({e}), will regenerate")

        if not resume_from_tts:
            # --- Step 2: Fetch + summarize ---
            # Load the user's custom instructions so the summarizer actually applies
            # them (omit promos, intraday TA, etc.). Same fallback chain as sources:
            # data_dir -> App Support -> script_dir. Without this, fetch_all_sources
            # defaults youtube_instructions="" and silently ignores all user filters.
            custom_instructions = ""
            for _ci_path in (
                os.path.join(data_dir, "custom_instructions.txt"),
                os.path.join(_app_support, "custom_instructions.txt"),
                os.path.join(script_dir, "custom_instructions.txt"),
            ):
                try:
                    if os.path.exists(_ci_path):
                        with open(_ci_path, "r", encoding="utf-8") as _cf:
                            _content = _cf.read().strip()
                        if _content:
                            custom_instructions = _content
                            self._log(task.id, f"[Pipeline] Loaded custom instructions from: {_ci_path}")
                            break
                except Exception as _e:
                    self._log(task.id, f"[Pipeline] Could not read {_ci_path}: {_e}")
            if not custom_instructions:
                self._log(task.id, "[Pipeline] No custom instructions found — using built-in filters only")

            fetcher = SourceFetcher(api_key=api_key, model_name="gemini-2.5-flash", data_dir=data_dir)
            # Defer the processed-videos cache commit until the briefing is
            # delivered, so a crash/timeout/failed-upload can't mark videos
            # 'processed' yet never deliver them.
            fetcher.defer_cache = True
            cutoff_hours = task.custom_hours if task.custom_hours else 24
            cutoff = datetime.now() - timedelta(hours=cutoff_hours)
            items = fetcher.fetch_all_sources(
                enabled, cutoff,
                youtube_instructions=custom_instructions,
                article_instructions=custom_instructions,
            )

            # Reuse already-summarized local markdown notes (e.g. newsletters processed by
            # another pipeline) instead of re-fetching/re-summarizing — each note voiced once
            # via cache. Configured via local_sources.json; a no-op when absent. See
            # local_markdown_source.py / local_sources.example.json.
            try:
                # defer_commit: notes are marked voiced ONLY after the delivery verdict
                # (step 7) — a crash in rewrite/TTS/upload leaves them unvoiced for retry.
                local_items = load_local_markdown_items(data_dir, defer_commit=True)
                # The notes are already summaries but read poorly aloud (stat tables, dense
                # benchmarks). Re-voice each for audio: keep the narrative, condense statistic
                # runs, apply the omit-filter. Skipped in cooldown (no AI) — the deterministic
                # cleaning in load_local_markdown_items still applies on its own.
                if local_items and fetcher is not None and not _cooldown_active:
                    for _li in local_items:
                        rewritten = fetcher.rewrite_local_note_for_audio(
                            _li.title, _li.content, custom_instructions)
                        if rewritten:
                            _li.summary = rewritten
                            _li.content = rewritten
                if local_items:
                    items.extend(local_items)
                    self._log(task.id, f"[Pipeline] Added {len(local_items)} local markdown item(s)")
            except Exception as _ve:
                self._log(task.id, f"[Pipeline] local markdown inject skipped: {_ve}")

            if not items:
                task.last_result = "No items found from sources"
                task.items_extracted = 0
                self._log(task.id, f"[Pipeline] {task.last_result}")
                return

            self._log(task.id, f"[Pipeline] Fetched {len(items)} items, formatting for audio...")

            # --- Step 3: Format for audio ---
            text = format_items_for_audio(items)
            if not text.strip():
                task.last_result = f"Fetched {len(items)} items but text was empty"
                task.items_extracted = len(items)
                self._log(task.id, f"[Pipeline] {task.last_result}")
                return

            # --- Step 4: Save summary text ---
            os.makedirs(week_folder, exist_ok=True)
            with open(summary_path, "w", encoding="utf-8") as f:
                f.write(text)
            self._log(task.id, f"[Pipeline] Saved summary ({len(text)} chars) to {week_folder}")

            if not audio_on:
                # Audio paused: the saved text is today's deliverable. Commit the
                # dedup caches so the same videos/articles/notes are not
                # re-summarized every day while audio stays off.
                task.items_extracted = len(items)
                fetcher.commit_processed_cache()
                if local_items:
                    commit_voiced_items(data_dir, local_items)
                task.last_result = (f"OK (audio paused): {len(items)} items summarized, "
                                    f"text saved to {os.path.basename(summary_path)}")
                self._log(task.id, f"[Pipeline] {task.last_result}")
                return
        else:
            os.makedirs(week_folder, exist_ok=True)

        # --- Readiness gate: hold back the GPU-heavy Kokoro render when the machine
        # is busy (OpenMW/Dreamsleeve, a game, or sustained GPU load). Fetch +
        # summarize already ran above (cloud free-chain, no local GPU) so today's
        # text is durably saved; the retry resumes at the TTS step. Only the
        # 'quality' (Kokoro/Metal) path is gated — 'fast' gTTS is CPU/network. The
        # processed-videos cache is NOT committed on defer, so undelivered content
        # rolls into the next run and is never silently lost. ---
        if not self.server_mode and task.audio_quality == "quality":
            try:
                from briefing_gate import render_blocked, load_gate_config
                _gate_cfg = load_gate_config(data_dir)
                if _gate_cfg.get("enabled", True):
                    _blocked, _reason = render_blocked(config=_gate_cfg)
                    if _blocked:
                        _giveup_hour = int(_gate_cfg.get("giveup_hour", 22))
                        if datetime.now().hour >= _giveup_hour:
                            # Past cutoff: give up for today, skip to tomorrow. Discard
                            # the manifest and leave the cache uncommitted so today's
                            # content rolls into the next run.
                            self._pipeline_discard_render_manifest(data_dir)
                            task.last_result = f"Skipped: {_reason}; past {_giveup_hour}:00 cutoff — rolled to tomorrow"
                            self._log(task.id, f"[Pipeline] Audio render blocked ({_reason}); past {_giveup_hour}:00 cutoff — skipping today, content rolls forward.")
                            return
                        # Persist what THIS render will deliver so a later run (whose
                        # fetcher is gone) can still commit the caches on delivery, AND
                        # so load_tasks() knows a render is pending and keeps the short
                        # retry cadence. A fresh fetch writes the authoritative manifest;
                        # a resume-defer (fetcher None) just ensures one exists without
                        # clobbering the real video/note IDs.
                        if fetcher is not None:
                            self._pipeline_write_render_manifest(data_dir, today, fetcher, local_items, task.id)
                        elif not os.path.exists(self._render_manifest_path(data_dir)):
                            self._pipeline_write_render_manifest(data_dir, today, None, [], task.id)
                        _retry_min = int(_gate_cfg.get("retry_interval_min", 15))
                        task.next_run = self._calculate_retry_run(_retry_min)
                        task.last_result = f"Deferred: {_reason} (audio pending, retry ~{_retry_min}min)"
                        self._log(task.id, f"[Pipeline] Audio render deferred — {_reason}. Text saved; retry at {task.next_run}.")
                        return "__DEFER__"
            except Exception as _ge:
                # Fail-open: a gate failure must never block the briefing.
                self._log(task.id, f"[Pipeline] Readiness gate error (proceeding with render): {_ge}")

        # --- Step 5: Generate audio (skip in server mode) ---
        audio_file = None
        if not self.server_mode:
            audio_filename = f"{today.isoformat()}_News.mp3"
            output_path = os.path.join(week_folder, audio_filename)

            # Estimate duration from sentence count
            import re as _re
            sentences = [s for s in _re.split(r"(?<=[.!?])\s+", text) if s.strip()]
            est_seconds = len(sentences) * 3 + 60  # ~2-3s/sentence (Kokoro quality) + init/ffmpeg
            self._log(task.id, f"[Pipeline] Audio: ~{len(sentences)} sentences, est. ~{est_seconds}s ({est_seconds / 60:.0f}min)")
            self._log(task.id, f"[Pipeline] Generating audio ({task.audio_quality})...")

            AUDIO_TIMEOUT = max(3600, est_seconds + 300)  # dynamic: estimated time + 5min buffer, min 60min

            if getattr(sys, "frozen", False):
                # FROZEN MODE: Run audio generation in-process via module import
                # (subprocess can't access bundled .py scripts)
                try:
                    import importlib
                    import io
                    import threading
                    from contextlib import redirect_stdout, redirect_stderr

                    old_argv = sys.argv
                    old_cwd = os.getcwd()
                    stdout_capture = io.StringIO()
                    stderr_capture = io.StringIO()
                    audio_error = [None]  # mutable container for thread result

                    if task.audio_quality == "fast":
                        sys.argv = ["make_audio_fast.py",
                                    "--input", summary_path,
                                    "--output", output_path]
                        module_name = "make_audio_fast"
                    else:
                        sys.argv = ["make_audio_quality.py",
                                    "--input", summary_path,
                                    "--voice", task.audio_voice,
                                    "--output", output_path,
                                    "--format", "mp3"]
                        module_name = "make_audio_quality"

                    os.chdir(fm.base_dir)

                    def _run_audio():
                        try:
                            mod = importlib.import_module(module_name)
                            importlib.reload(mod)
                            with redirect_stdout(stdout_capture), redirect_stderr(stderr_capture):
                                mod.main()
                        except SystemExit:
                            pass  # argparse or script called sys.exit(0)
                        except Exception as e:
                            audio_error[0] = e

                    audio_thread = threading.Thread(target=_run_audio, daemon=True)
                    audio_thread.start()
                    audio_thread.join(timeout=AUDIO_TIMEOUT)

                    sys.argv = old_argv
                    os.chdir(old_cwd)

                    if audio_thread.is_alive():
                        self._log(task.id, f"[Pipeline] Audio generation timed out ({AUDIO_TIMEOUT}s, frozen)")
                    elif audio_error[0]:
                        self._log(task.id, f"[Pipeline] Audio error (frozen): {audio_error[0]}")
                    else:
                        # Check if file was created (may be .wav if MP3 conversion failed)
                        if os.path.exists(output_path):
                            audio_file = output_path
                        elif os.path.exists(output_path.replace(".mp3", ".wav")):
                            audio_file = output_path.replace(".mp3", ".wav")

                        if audio_file:
                            size_mb = os.path.getsize(audio_file) / (1024 * 1024)
                            self._log(task.id, f"[Pipeline] Audio generated: {os.path.basename(audio_file)} ({size_mb:.1f}MB)")
                        else:
                            out = stdout_capture.getvalue() + stderr_capture.getvalue()
                            self._log(task.id, f"[Pipeline] Audio generation failed (frozen): {out[:200]}")

                except Exception as audio_err:
                    self._log(task.id, f"[Pipeline] Audio error (frozen): {audio_err}")
            else:
                # DEVELOPMENT MODE: Run audio script via subprocess
                try:
                    import subprocess as sp
                    import signal

                    if task.audio_quality == "fast":
                        script_name = "make_audio_fast.py"
                    else:
                        script_name = "make_audio_quality.py"

                    script_path = os.path.join(script_dir, script_name)
                    cmd = [sys.executable, script_path,
                           "--input", summary_path, "--output", output_path]
                    if task.audio_quality == "quality":
                        cmd += ["--voice", task.audio_voice, "--format", "mp3"]

                    proc = sp.Popen(
                        cmd, stdout=sp.PIPE, stderr=sp.PIPE,
                        text=True, cwd=script_dir,
                        start_new_session=True,  # own process group for clean kill
                    )
                    try:
                        stdout, stderr = proc.communicate(timeout=AUDIO_TIMEOUT)
                    except sp.TimeoutExpired:
                        # Kill entire process group (Kokoro + ffmpeg children)
                        try:
                            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                            proc.wait(timeout=10)
                        except Exception:
                            proc.kill()
                        self._log(task.id, f"[Pipeline] Audio generation timed out ({AUDIO_TIMEOUT}s)")
                        stdout, stderr = None, None

                    if stdout is not None:
                        # Check if file was created (may be .wav if MP3 conversion failed)
                        if os.path.exists(output_path):
                            audio_file = output_path
                        elif os.path.exists(output_path.replace(".mp3", ".wav")):
                            audio_file = output_path.replace(".mp3", ".wav")

                        if audio_file:
                            size_mb = os.path.getsize(audio_file) / (1024 * 1024)
                            self._log(task.id, f"[Pipeline] Audio generated: {os.path.basename(audio_file)} ({size_mb:.1f}MB)")
                        else:
                            error_msg = (stderr or stdout or "Unknown error")[:200]
                            self._log(task.id, f"[Pipeline] Audio generation failed: {error_msg}")

                except Exception as audio_err:
                    self._log(task.id, f"[Pipeline] Audio error: {audio_err}")
        else:
            self._log(task.id, "[Pipeline] Server mode — skipping audio generation")

        # --- Step 6: Upload to Drive + update task result ---
        task.items_extracted = len(items)
        delivered = self._pipeline_drive_upload(task, summary_path, audio_file, data_dir, len(items), cooldown=(0, _cooldown_active))

        # --- Step 7: Commit the processed-videos cache ONLY now that the briefing
        # is delivered. If fetch happened but delivery failed, leave the videos
        # uncached so the next run re-fetches them (duplication beats silent loss —
        # the failure mode that produced empty briefings on Jun 12-13). ---
        if fetcher is not None:
            pending = fetcher.pending_cache_count()
            if delivered:
                fetcher.commit_processed_cache()
            elif pending:
                self._log(task.id, f"[Pipeline] Delivery incomplete — leaving {pending} videos uncached for retry next run")
        # Same deferred-commit rule for reused local-markdown notes (see local_markdown_source).
        if local_items:
            if delivered:
                commit_voiced_items(data_dir, local_items)
            else:
                self._log(task.id, f"[Pipeline] Delivery incomplete — leaving {len(local_items)} local note(s) unvoiced for retry next run")

        # If THIS run delivered a render that a PRIOR run deferred (fetcher is None
        # on the resume tick), commit the caches carried in the sidecar manifest so
        # today's videos/notes aren't re-fetched tomorrow. Date-guarded + always
        # cleans up a stale manifest.
        if delivered:
            self._pipeline_commit_render_manifest(data_dir, today, task.id)
        elif audio_file:
            # Audio was generated but didn't reach Drive (e.g. read timeout). Retry the
            # upload on the short cadence instead of waiting for the next daily run.
            retry = self._maybe_defer_upload_retry(task, data_dir, today, fetcher, local_items)
            if retry:
                return retry

    def _render_manifest_path(self, data_dir) -> str:
        return os.path.join(data_dir, "pending_render.json")

    def _effective_data_dir(self):
        """The dir the pipeline reads/writes its files in — matches the data_dir that
        _execute_pipeline_task computes (FileManager().base_dir). In dev mode
        self.data_dir is None, so we can't rely on it here."""
        try:
            from file_manager import FileManager
            base = FileManager().base_dir
            if base:
                return base
        except Exception:
            pass
        return self.data_dir

    def _has_pending_render(self, task) -> bool:
        """True if this pipeline task has a render deferred *today* (sidecar manifest
        exists for today's date). Used by load_tasks() to keep the short retry cadence
        instead of resetting next_run to the daily schedule."""
        if getattr(task, "task_type", None) != "briefing_pipeline":
            return False
        data_dir = self._effective_data_dir()
        if not data_dir:
            return False
        path = self._render_manifest_path(data_dir)
        if not os.path.exists(path):
            return False
        try:
            with open(path, encoding="utf-8") as f:
                m = json.load(f)
            return isinstance(m, dict) and m.get("date") == datetime.now().date().isoformat()
        except Exception:
            return False

    def _pipeline_write_render_manifest(self, data_dir, today, fetcher, local_items, task_id=""):
        """Persist which videos/articles/notes a deferred render will deliver.

        On a GPU-deferred render the original fetcher is gone by the time a later
        run finishes delivery, so the deferred-commit IDs must survive in a sidecar.
        Articles ride along too — without them a deferred render delivers its RSS
        items and leaves them uncached, so the next run speaks them again.
        """
        try:
            from local_markdown_source import voiced_paths_for_items

            def _stash(name):
                # getattr, not a direct call: this whole block is wrapped in a
                # try/except, so one missing attribute would discard the ENTIRE
                # manifest — including the video IDs — and silently reintroduce
                # the duplication the manifest exists to prevent.
                if fetcher is None:
                    return []
                fn = getattr(fetcher, name, None)
                return list(fn()) if callable(fn) else []

            manifest = {
                "date": today.isoformat(),
                "video_ids": _stash("stash_pending_cache"),
                "article_urls": _stash("stash_pending_articles"),
                "note_paths": voiced_paths_for_items(local_items or []),
            }
            with open(self._render_manifest_path(data_dir), "w", encoding="utf-8") as f:
                json.dump(manifest, f)
        except Exception as e:
            self._log(task_id, f"[Pipeline] Could not write render manifest ({e})")

    def _pipeline_commit_render_manifest(self, data_dir, today, task_id=""):
        """Commit the caches a deferred render carried, once it has been delivered.

        Only honors a manifest for *today's* briefing; a stale one (different date)
        is discarded without committing, so it can't wrongly stamp a new day's
        content as processed. Always removes the file. Returns (videos, notes).

        Tolerates a manifest written by an older build (no "article_urls" key) —
        one can be live on disk across an upgrade."""
        path = self._render_manifest_path(data_dir)
        if not os.path.exists(path):
            return (0, 0)
        v = n = a = 0
        try:
            with open(path, encoding="utf-8") as f:
                m = json.load(f)
            if isinstance(m, dict) and m.get("date") == today.isoformat():
                from source_fetcher import SourceFetcher
                from local_markdown_source import commit_voiced_paths
                v = SourceFetcher.commit_video_ids(data_dir, m.get("video_ids") or [])
                a = SourceFetcher.commit_article_urls(data_dir, m.get("article_urls") or [])
                n = commit_voiced_paths(data_dir, m.get("note_paths") or [])
        except Exception as e:
            self._log(task_id, f"[Pipeline] Could not commit render manifest ({e})")
        try:
            os.remove(path)
        except Exception:
            pass
        if v or n or a:
            self._log(task_id, f"[Pipeline] Committed deferred caches on delivery: "
                               f"{v} video(s), {a} article(s), {n} note(s)")
        return (v, n)

    def _pipeline_discard_render_manifest(self, data_dir):
        """Drop a pending-render manifest (giveup-at-cutoff / roll to tomorrow)."""
        try:
            path = self._render_manifest_path(data_dir)
            if os.path.exists(path):
                os.remove(path)
        except Exception:
            pass

    def _upload_retry_is_worthwhile(self, task) -> bool:
        """True if a just-failed Drive upload is worth retrying soon (transient, e.g.
        a read timeout) rather than waiting for the next daily run. False for
        permanent/unactionable cases (Drive not configured, not signed in, token
        expired) — those need the user, so retrying every 15min would just spam."""
        if not (task.upload_to_drive and task.drive_folder_id):
            return False
        try:
            from drive_manager import is_reauth_needed, is_signed_in
            if is_reauth_needed() or not is_signed_in():
                return False
        except Exception:
            return False
        return True

    def _maybe_defer_upload_retry(self, task, data_dir, today, fetcher, local_items):
        """After a failed Drive upload of a briefing whose audio EXISTS, schedule a
        short retry (return the defer sentinel) instead of waiting for the next daily
        run — bounded by the same giveup_hour as the GPU gate. Returns None to fall
        through to the daily schedule (permanent error, or past cutoff).

        Ensures a pending-render manifest exists so load_tasks() keeps the short retry
        cadence and the eventual successful upload commits the deferred caches."""
        if not self._upload_retry_is_worthwhile(task):
            return None
        from briefing_gate import load_gate_config
        cfg = load_gate_config(data_dir)
        giveup_hour = int(cfg.get("giveup_hour", 22))
        if datetime.now().hour >= giveup_hour:
            # Give up for today; content rolls forward via the uncommitted cache.
            self._pipeline_discard_render_manifest(data_dir)
            return None
        # A fresh fetch writes the authoritative manifest (carries its video IDs); a
        # resume/checkpoint run (fetcher None) just ensures one exists as the signal.
        if fetcher is not None:
            self._pipeline_write_render_manifest(data_dir, today, fetcher, local_items, task.id)
        elif not os.path.exists(self._render_manifest_path(data_dir)):
            self._pipeline_write_render_manifest(data_dir, today, None, local_items or [], task.id)
        retry_min = int(cfg.get("retry_interval_min", 15))
        task.next_run = self._calculate_retry_run(retry_min)
        task.last_result = f"{task.last_result} — retrying upload ~{retry_min}min"
        self._log(task.id, f"[Pipeline] Drive upload failed; retry at {task.next_run} (before {giveup_hour}:00 cutoff).")
        return "__DEFER__"

    def _pipeline_drive_upload(self, task, summary_path, audio_file, data_dir, item_count, cooldown=(0, False)):
        """Upload pipeline output to Google Drive and update task result.

        Shared by both the normal pipeline flow and the checkpoint-resume path.
        """
        drive_uploaded = False
        txt_ok = False
        audio_ok = False
        drive_error_msg = ''
        if task.upload_to_drive and task.drive_folder_id:
            try:
                from drive_manager import upload_file, is_signed_in, extract_folder_id_from_url, is_reauth_needed, flag_reauth_needed
                if is_reauth_needed():
                    drive_error_msg = 'Drive token expired — re-authenticate in Settings'
                    self._log(task.id, f'[Pipeline] {drive_error_msg}')
                elif is_signed_in():
                    folder_id = extract_folder_id_from_url(task.drive_folder_id)
                    uploaded_files = []

                    # Upload summary text
                    txt_result = upload_file(summary_path, folder_id)
                    if txt_result.get('status') in ('uploaded', 'skipped'):
                        txt_ok = True
                        uploaded_files.append(f"summary ({txt_result['status']})")
                    else:
                        drive_error_msg = f"txt: {txt_result.get('reason', 'unknown')}"
                        self._log(task.id, f'[Pipeline] Summary upload failed: {drive_error_msg}')

                    # Upload audio file
                    if audio_file:
                        audio_result = upload_file(audio_file, folder_id)
                        if audio_result.get('status') in ('uploaded', 'skipped'):
                            audio_ok = True
                            uploaded_files.append(f"audio ({audio_result['status']})")
                        else:
                            drive_error_msg = f"audio: {audio_result.get('reason', 'unknown')}"
                            self._log(task.id, f'[Pipeline] Audio upload failed: {drive_error_msg}')
                    elif not self.server_mode:
                        self._log(task.id, '[Pipeline] No audio file to upload')

                    if uploaded_files:
                        drive_uploaded = True
                        self._log(task.id, f"[Pipeline] Uploaded to Drive: {', '.join(uploaded_files)}")
                else:
                    drive_error_msg = 'Drive not signed in'
                    self._log(task.id, f'[Pipeline] {drive_error_msg} — skipping upload')
            except Exception as drive_err:
                self._log(task.id, f'[Pipeline] Drive upload error: {drive_err}')

        # Update task result
        parts = []
        if item_count:
            parts.append(f'{item_count} items')
        if audio_file:
            parts.append('audio generated')
        elif self.server_mode:
            parts.append('audio skipped (server)')
        else:
            parts.append('audio failed')
        if drive_uploaded:
            parts.append('uploaded to Drive')
        elif task.upload_to_drive and task.drive_folder_id:
            parts.append('Drive upload failed')
        task.last_result = f"OK: {', '.join(parts)}"
        if cooldown and cooldown[1]:
            task.last_result += ' [cooldown]'
        self._log(task.id, f'[Pipeline] Complete: {task.last_result}')

        # Delivery verdict used to decide whether to commit the processed-videos
        # cache. The briefing only counts as delivered if the user can get it:
        #  - server mode: summary text reached Drive (no audio produced)
        #  - Drive target set: BOTH the text and the audio reached Drive
        #  - no Drive target: the audio was generated locally
        if self.server_mode:
            return txt_ok
        if task.upload_to_drive and task.drive_folder_id:
            return bool(audio_file) and txt_ok and audio_ok
        return bool(audio_file)

    def backfill_task(self, task_id: str, stop_flag: Optional[Callable] = None,
                      since_date: Optional[str] = None) -> bool:
        """
        Backfill historical data for a task by crawling the archive.

        Finds the last date_published in the target sheet, then processes all
        newsletter issues from that date forward, one at a time, with dedup.

        Args:
            task_id: ID of the task to backfill
            stop_flag: Optional callable that returns True to abort mid-backfill
            since_date: Optional date string (YYYY-MM-DD) to start backfill from.
                       If provided, overrides the auto-detected since_date.
                       Use None for auto-detect (from sheet), or "" for full archive.

        Returns:
            True if started successfully
        """
        task = self.get_task(task_id)
        if not task:
            return False

        def _run_backfill():
            if task.id in self._running_tasks:
                self._log(task.id, "[Backfill] Skipping — this task is already running")
                return
            self._mark_running(task.id, task.name)

            from api_usage_tracker import set_current_task, clear_current_task
            set_current_task(task.id, task.name)

            try:
                from data_csv_processor import DataCSVProcessor, ExtractionConfig, load_custom_instructions
                from sheets_manager import (
                    export_items_to_sheet, is_sheets_available, resolve_sheet_name,
                    get_last_date_in_sheet, get_covered_dates_in_sheet,
                    deduplicate_sheet, sort_sheet_by_date
                )

                # Load extraction config
                custom_instructions = None
                if task.config_name != "Default":
                    config_file = task.config_name.lower().replace(" ", "_") + ".json"
                    config_path = os.path.join(os.path.dirname(__file__), "extraction_instructions", config_file)
                    if os.path.exists(config_path):
                        custom_instructions = load_custom_instructions(config_path)

                # Determine the source URL base
                source_url = task.source_url.strip()
                if source_url and not source_url.startswith(('http://', 'https://')):
                    source_url = 'https://' + source_url

                # Find the extractor for this URL
                config = ExtractionConfig()
                processor = DataCSVProcessor(config)
                extractor = processor._get_extractor(source_url)

                if not hasattr(extractor, 'get_archive_posts'):
                    self._log(task.id, "[Backfill] This source type doesn't support archive backfill")
                    if self._on_task_complete:
                        self._on_task_complete(task, False, "Backfill not supported for this source type")
                    return

                # Check Sheets
                if not task.export_to_sheets or not task.spreadsheet_id:
                    self._log(task.id, "[Backfill] Task has no Sheets export configured")
                    return

                if not is_sheets_available():
                    self._log(task.id, "[Backfill] Google Sheets not configured")
                    return

                # Resolve sheet name
                resolved_name = resolve_sheet_name(task.spreadsheet_id, task.sheet_name)
                if not resolved_name:
                    self._log(task.id, f"[Backfill] Sheet tab '{task.sheet_name}' not found")
                    return
                if resolved_name != task.sheet_name:
                    task.sheet_name = resolved_name

                # Clean up duplicates and empty rows first
                self._log(task.id, "[Backfill] Cleaning up duplicates and empty rows...")
                dedup_result = deduplicate_sheet(task.spreadsheet_id, task.sheet_name)
                removed = dedup_result.get('removed_count', 0) if isinstance(dedup_result, dict) else 0
                if removed > 0:
                    self._log(task.id, f"[Backfill] Removed {removed} duplicate/empty rows")

                # Get dates already covered in the sheet
                covered_dates = get_covered_dates_in_sheet(task.spreadsheet_id, task.sheet_name)

                # Determine the since_date for archive fetching
                if since_date is not None:
                    # Caller explicitly provided a since_date override
                    if since_date == "":
                        # Empty string = full archive
                        bf_since = None
                        self._log(task.id, "[Backfill] Fetching entire archive (user requested)")
                    else:
                        bf_since = since_date
                        self._log(task.id, f"[Backfill] Fetching from {since_date} (user requested)")
                elif covered_dates:
                    earliest = min(covered_dates)
                    latest = max(covered_dates)
                    self._log(task.id, f"[Backfill] Sheet has {len(covered_dates)} dates covered ({earliest} to {latest})")
                    # Fetch archive from the earliest date — to find gaps
                    bf_since = earliest
                else:
                    self._log(task.id, "[Backfill] Sheet is empty — fetching entire archive")
                    bf_since = None

                # Get all archive posts
                posts = extractor.get_archive_posts(
                    source_url,
                    since_date=bf_since,
                    on_progress=lambda msg: self._log(task.id, msg)
                )

                if not posts:
                    self._log(task.id, "[Backfill] No posts found to backfill")
                    task.last_result = "Backfill: No new posts found"
                    self.save_tasks()
                    if self._on_task_complete:
                        self._on_task_complete(task, True, task.last_result)
                    return

                # Filter to only posts whose dates are NOT already in the sheet
                # Posts without dates are included (we can't know if they're covered)
                if covered_dates:
                    missing_posts = [
                        p for p in posts
                        if not p.get('date') or p['date'] not in covered_dates
                    ]
                    skipped = len(posts) - len(missing_posts)
                    if skipped > 0:
                        self._log(task.id, f"[Backfill] Skipping {skipped} posts (dates already in sheet)")
                    posts = missing_posts

                if not posts:
                    self._log(task.id, "[Backfill] All dates are already covered — nothing to backfill")
                    task.last_result = "Backfill: All dates covered"
                    self.save_tasks()
                    if self._on_task_complete:
                        self._on_task_complete(task, True, task.last_result)
                    return

                self._log(task.id, f"[Backfill] Processing {len(posts)} missing posts...")

                # Get columns: task override > config default
                columns = task.custom_columns
                if not columns and custom_instructions:
                    columns = custom_instructions.get('csv_columns')

                total_items = 0
                total_new_rows = 0
                errors = 0

                for i, post in enumerate(posts, 1):
                    # Check stop flag
                    if stop_flag and stop_flag():
                        self._log(task.id, f"[Backfill] Stopped by user after {i-1}/{len(posts)} posts")
                        break

                    post_url = post['url']
                    post_date = post.get('date', '?')
                    self._log(task.id, f"[Backfill] [{i}/{len(posts)}] {post_date}: {post_url[-50:]}...")

                    try:
                        # Extract items from this single post
                        items = processor.process_url(post_url, custom_instructions)
                        if not items:
                            self._log(task.id, f"[Backfill]   → 0 items (empty)")
                            continue

                        total_items += len(items)

                        # Grid enrichment
                        if task.enrich_with_grid:
                            try:
                                items = processor.enrich_with_grid(items)
                            except Exception:
                                pass

                        # Research articles
                        if task.research_articles:
                            try:
                                items = processor.research_articles(items, all_items=True)
                            except Exception:
                                pass

                        # Export to Sheets (dedup handles overlap)
                        result = export_items_to_sheet(
                            items=items,
                            spreadsheet_id=task.spreadsheet_id,
                            sheet_name=task.sheet_name,
                            columns=columns,
                            include_headers=task.include_headers
                        )

                        new_rows = result.get('updates', {}).get('updatedRows', 0)
                        if isinstance(new_rows, dict):
                            new_rows = 0
                        total_new_rows += new_rows
                        self._log(task.id, f"[Backfill]   → {len(items)} items, {new_rows} new rows")

                    except Exception as e:
                        errors += 1
                        self._log(task.id, f"[Backfill]   → Error: {str(e)[:80]}")

                    # Brief pause between posts to avoid hammering APIs
                    import time as _time
                    _time.sleep(1)

                    # Garbage collection every 5 posts
                    if i % 5 == 0:
                        gc.collect()

                task.last_result = f"Backfill: {total_items} items from {len(posts)} posts → {total_new_rows} new rows"
                if errors:
                    task.last_result += f" ({errors} errors)"
                self._log(task.id, f"[Backfill] Complete: {task.last_result}")

                # Final dedup + sort
                try:
                    dedup_result = deduplicate_sheet(task.spreadsheet_id, task.sheet_name)
                    removed = dedup_result.get('removed_count', 0) if isinstance(dedup_result, dict) else 0
                    if removed > 0:
                        self._log(task.id, f"[Backfill] Final cleanup: {removed} duplicate/empty rows removed")
                    sort_sheet_by_date(task.spreadsheet_id, task.sheet_name)
                    self._log(task.id, "[Backfill] Sheet sorted by date")
                except Exception as cleanup_err:
                    self._log(task.id, f"[Backfill] Cleanup warning: {cleanup_err}")

                task.last_run = datetime.now().isoformat()
                self.save_tasks()

                if self._on_task_complete:
                    self._on_task_complete(task, True, task.last_result)

            except Exception as e:
                self._log(task.id, f"[Backfill] Fatal error: {e}")
                task.last_result = f"Backfill error: {str(e)[:100]}"
                self.save_tasks()
                if self._on_task_complete:
                    self._on_task_complete(task, False, task.last_result)
            finally:
                clear_current_task()
                self._unmark_running(task.id)
                gc.collect()

        threading.Thread(target=_run_backfill, daemon=True).start()
        return True

    def reenrich_task(self, task_id: str, stop_flag: Optional[Callable] = None) -> bool:
        """Re-enrich existing sheet rows that are missing Grid data.

        Reads rows from the sheet, identifies those without grid_matched,
        runs Grid enrichment on them, and writes grid columns back.

        Args:
            task_id: The task to re-enrich
            stop_flag: Optional callable that returns True to stop

        Returns:
            True if re-enrichment started successfully.
        """
        task = self.get_task(task_id)
        if not task:
            return False

        if task.id in self._running_tasks:
            self._log(task.id, "[Re-enrich] This task is already running")
            return False

        if not task.spreadsheet_id:
            self._log(task.id, "[Re-enrich] No spreadsheet configured")
            return False

        self._mark_running(task.id, task.name)

        def _run_reenrich():
            from api_usage_tracker import set_current_task, clear_current_task
            set_current_task(task.id, task.name)

            try:
                from sheets_manager import (
                    get_sheets_service, get_sheet_headers,
                    sort_sheet_by_date
                )
                from data_csv_processor import DataCSVProcessor, ExtractionConfig, ExtractedItem

                self._log(task.id, "[Re-enrich] Reading sheet data...")

                service = get_sheets_service()
                result = service.spreadsheets().values().get(
                    spreadsheetId=task.spreadsheet_id,
                    range=f"'{task.sheet_name}'!A:Z"
                ).execute()

                rows = result.get('values', [])
                if len(rows) < 2:
                    self._log(task.id, "[Re-enrich] No data rows found")
                    return

                headers = rows[0]
                data_rows = rows[1:]

                # Find column indices
                url_idx = headers.index('url') if 'url' in headers else -1
                desc_idx = headers.index('description') if 'description' in headers else -1
                source_idx = headers.index('source_name') if 'source_name' in headers else -1
                date_idx = headers.index('date_published') if 'date_published' in headers else -1
                skip_idx = headers.index('SKIP') if 'SKIP' in headers else -1
                grid_matched_idx = headers.index('grid_matched') if 'grid_matched' in headers else -1

                if url_idx < 0 or desc_idx < 0:
                    self._log(task.id, "[Re-enrich] Missing url or description column")
                    return

                # Find grid column indices for writing back
                grid_cols = [h for h in headers if h.startswith('grid_')]
                grid_col_indices = {h: headers.index(h) for h in grid_cols}
                comments_idx = headers.index('comments') if 'comments' in headers else -1

                self._log(task.id, f"[Re-enrich] Sheet has {len(data_rows)} rows, {len(grid_cols)} grid columns")

                # Identify rows needing enrichment (grid_matched is empty or missing)
                unenriched = []
                for row_num, row in enumerate(data_rows, start=2):  # row 2 = first data row
                    # Skip if SKIP=TRUE
                    if skip_idx >= 0 and len(row) > skip_idx:
                        if str(row[skip_idx]).strip().upper() == 'TRUE':
                            continue

                    # Check if grid_matched is empty
                    has_grid = False
                    if grid_matched_idx >= 0 and len(row) > grid_matched_idx:
                        val = str(row[grid_matched_idx]).strip().upper()
                        if val in ('TRUE', 'FALSE'):
                            has_grid = True

                    if not has_grid:
                        url_val = row[url_idx] if len(row) > url_idx else ''
                        desc_val = row[desc_idx] if len(row) > desc_idx else ''
                        source_val = row[source_idx] if source_idx >= 0 and len(row) > source_idx else ''
                        date_val = row[date_idx] if date_idx >= 0 and len(row) > date_idx else ''

                        if url_val.strip():
                            unenriched.append({
                                'row_num': row_num,
                                'url': url_val.strip(),
                                'description': desc_val,
                                'source_name': source_val,
                                'date_published': date_val,
                            })

                self._log(task.id, f"[Re-enrich] Found {len(unenriched)} unenriched rows")

                if not unenriched:
                    self._log(task.id, "[Re-enrich] All rows already enriched — nothing to do")
                    return

                # Process in batches of 50
                config = ExtractionConfig()
                processor = DataCSVProcessor(config)
                batch_size = 50
                total_matched = 0
                total_processed = 0

                for batch_start in range(0, len(unenriched), batch_size):
                    if stop_flag and stop_flag():
                        self._log(task.id, "[Re-enrich] Stopped by user")
                        break

                    batch = unenriched[batch_start:batch_start + batch_size]

                    # Create ExtractedItem objects
                    items = []
                    for entry in batch:
                        item = ExtractedItem(
                            url=entry['url'],
                            description=entry['description'],
                            source_name=entry['source_name'],
                            date_published=entry['date_published'],
                            title=entry['description'][:80] if entry['description'] else '',
                        )
                        items.append(item)

                    # Enrich with Grid
                    try:
                        items = processor.enrich_with_grid(items)
                    except Exception as e:
                        self._log(task.id, f"[Re-enrich] Grid error on batch {batch_start}: {e}")
                        continue

                    # Helper: convert 0-based column index to A1 notation letter(s)
                    def _col_letter(idx):
                        """Convert 0-based column index to spreadsheet column letter (A, B, ..., Z, AA, AB, ...)."""
                        result = ''
                        while True:
                            result = chr(65 + idx % 26) + result
                            idx = idx // 26 - 1
                            if idx < 0:
                                break
                        return result

                    # Write grid columns back to sheet
                    updates = []
                    for item, entry in zip(items, batch):
                        row_num = entry['row_num']
                        item_dict = item.to_dict()

                        for col_name, col_idx in grid_col_indices.items():
                            col_letter = _col_letter(col_idx)
                            val = str(item_dict.get(col_name, ''))
                            updates.append({
                                'range': f"'{task.sheet_name}'!{col_letter}{row_num}",
                                'values': [[val]]
                            })

                        # Also write comments if available
                        if comments_idx >= 0:
                            comments_val = item_dict.get('comments', '')
                            if comments_val:
                                col_letter = _col_letter(comments_idx)
                                updates.append({
                                    'range': f"'{task.sheet_name}'!{col_letter}{row_num}",
                                    'values': [[comments_val]]
                                })

                        if item.custom_fields.get('grid_matched'):
                            total_matched += 1

                    # Batch write to sheet
                    if updates:
                        # Write in sub-batches of 500 cells
                        for i in range(0, len(updates), 500):
                            chunk = updates[i:i + 500]
                            service.spreadsheets().values().batchUpdate(
                                spreadsheetId=task.spreadsheet_id,
                                body={
                                    'valueInputOption': 'RAW',
                                    'data': chunk
                                }
                            ).execute()

                    total_processed += len(batch)
                    self._log(task.id, f"[Re-enrich] Processed {total_processed}/{len(unenriched)} rows ({total_matched} matched so far)")

                    gc.collect()
                    import time as _time
                    _time.sleep(0.5)

                task.last_result = f"Re-enrich: {total_processed} rows processed, {total_matched} matched"
                self._log(task.id, f"[Re-enrich] Complete: {task.last_result}")
                self.save_tasks()

                if self._on_task_complete:
                    self._on_task_complete(task, True, task.last_result)

            except Exception as e:
                self._log(task.id, f"[Re-enrich] Fatal error: {e}")
                task.last_result = f"Re-enrich error: {str(e)[:100]}"
                self.save_tasks()
                if self._on_task_complete:
                    self._on_task_complete(task, False, task.last_result)
            finally:
                clear_current_task()
                self._unmark_running(task.id)
                gc.collect()

        threading.Thread(target=_run_reenrich, daemon=True).start()
        return True

    def retitle_task(self, task_id: str, stop_flag: Optional[Callable] = None) -> bool:
        """Re-fetch source posts and update truncated titles in the sheet.

        For Telegram tasks, paginates through all historical messages to build
        a URL→full_title map, then updates truncated sheet titles.

        Args:
            task_id: The task to re-title
            stop_flag: Optional callable that returns True to stop

        Returns:
            True if retitle started successfully.
        """
        task = self.get_task(task_id)
        if not task:
            return False

        if task.id in self._running_tasks:
            self._log(task.id, "[Re-title] This task is already running")
            return False

        if not task.spreadsheet_id:
            self._log(task.id, "[Re-title] No spreadsheet configured")
            return False

        self._mark_running(task.id, task.name)

        def _run_retitle():
            from api_usage_tracker import set_current_task, clear_current_task
            set_current_task(task.id, task.name)

            try:
                from data_csv_processor import DataCSVProcessor, ExtractionConfig
                from sheets_manager import get_sheets_service, get_sheet_headers

                self._log(task.id, "[Re-title] Fetching source posts page by page...")

                # Manual pagination so we can check stop_flag between pages
                import requests as _requests
                from bs4 import BeautifulSoup

                config = ExtractionConfig()
                processor = DataCSVProcessor(config)

                # Get the Telegram extractor
                extractor = None
                for ext in processor.extractors:
                    if ext.name == 'telegram':
                        extractor = ext
                        break

                if not extractor:
                    self._log(task.id, "[Re-title] No Telegram extractor found")
                    return

                # Preprocess URL to t.me/s/ format
                source_url = extractor.preprocess_url(task.source_url)

                items = []
                seen_urls = set()
                oldest_id = None
                max_pages = 50  # Safety cap

                for page_num in range(max_pages):
                    if stop_flag and stop_flag():
                        self._log(task.id, f"[Re-title] Stopped after {page_num} pages ({len(items)} posts)")
                        break

                    fetch_url = source_url
                    if oldest_id:
                        fetch_url = f"{source_url}?before={oldest_id}"

                    try:
                        resp = _requests.get(fetch_url, timeout=15, headers={
                            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
                        })
                        html = resp.text
                    except Exception as e:
                        self._log(task.id, f"[Re-title] Fetch error on page {page_num}: {e}")
                        break

                    if not html:
                        break

                    page_items = extractor.extract(fetch_url, html)
                    if not page_items:
                        break

                    new_count = 0
                    for item in page_items:
                        if item.url not in seen_urls:
                            seen_urls.add(item.url)
                            items.append(item)
                            new_count += 1

                    # Find oldest message ID for next page
                    soup = BeautifulSoup(html, 'html.parser')
                    msg_ids = []
                    for msg in soup.find_all('div', class_='tgme_widget_message_wrap'):
                        msg_link = msg.find('a', class_='tgme_widget_message_date')
                        if msg_link:
                            href = msg_link.get('href', '')
                            if '/' in href:
                                try:
                                    msg_ids.append(int(href.split('/')[-1]))
                                except ValueError:
                                    pass

                    if not msg_ids:
                        break

                    new_oldest = min(msg_ids)
                    if oldest_id and new_oldest >= oldest_id:
                        break
                    oldest_id = new_oldest

                    self._log(task.id, f"[Re-title] Page {page_num + 1}: {new_count} new posts (total: {len(items)})")

                    import time as _time
                    _time.sleep(0.5)

                self._log(task.id, f"[Re-title] Fetched {len(items)} posts total")

                if stop_flag and stop_flag():
                    self._log(task.id, "[Re-title] Stopped by user")
                    task.last_result = f"Re-title: stopped after fetching {len(items)} posts"
                    self.save_tasks()
                    return

                if not items:
                    self._log(task.id, "[Re-title] No posts fetched — nothing to update")
                    return

                # Build URL → full title map
                url_to_title = {}
                for item in items:
                    if item.url and item.title:
                        url_to_title[item.url.strip()] = item.title
                self._log(task.id, f"[Re-title] Built map of {len(url_to_title)} URL→title pairs")

                # Read sheet data
                service = get_sheets_service()
                headers = get_sheet_headers(task.spreadsheet_id, task.sheet_name)
                if not headers:
                    self._log(task.id, "[Re-title] No headers found in sheet")
                    return

                title_idx = headers.index('title') if 'title' in headers else -1
                url_idx = headers.index('url') if 'url' in headers else -1

                if title_idx < 0 or url_idx < 0:
                    self._log(task.id, "[Re-title] Missing 'title' or 'url' column")
                    return

                # Read all data
                result = service.spreadsheets().values().get(
                    spreadsheetId=task.spreadsheet_id,
                    range=f"'{task.sheet_name}'!A:Z"
                ).execute()

                rows = result.get('values', [])
                if len(rows) < 2:
                    self._log(task.id, "[Re-title] No data rows")
                    return

                data_rows = rows[1:]
                title_col_letter = chr(65 + title_idx) if title_idx < 26 else chr(64 + title_idx // 26) + chr(65 + title_idx % 26)

                # Find truncated titles and match to full titles
                updates = []
                for row_num, row in enumerate(data_rows, start=2):
                    if stop_flag and stop_flag():
                        self._log(task.id, "[Re-title] Stopped by user")
                        break

                    if len(row) <= max(title_idx, url_idx):
                        continue

                    current_title = row[title_idx] if len(row) > title_idx else ''
                    row_url = row[url_idx].strip() if len(row) > url_idx else ''

                    # Only update if title appears truncated
                    if not current_title or '...' not in current_title:
                        continue

                    # Look up full title
                    full_title = url_to_title.get(row_url, '')
                    if full_title and full_title != current_title:
                        updates.append({
                            'range': f"'{task.sheet_name}'!{title_col_letter}{row_num}",
                            'values': [[full_title]]
                        })

                self._log(task.id, f"[Re-title] Found {len(updates)} titles to update")

                if not updates:
                    self._log(task.id, "[Re-title] No truncated titles matched — nothing to update")
                    task.last_result = f"Re-title: 0 titles updated (no matches in {len(url_to_title)} fetched posts)"
                    self.save_tasks()
                    if self._on_task_complete:
                        self._on_task_complete(task, True, task.last_result)
                    return

                # Batch write updates (500 cells per batch)
                total_written = 0
                for i in range(0, len(updates), 500):
                    chunk = updates[i:i + 500]
                    service.spreadsheets().values().batchUpdate(
                        spreadsheetId=task.spreadsheet_id,
                        body={
                            'valueInputOption': 'RAW',
                            'data': chunk
                        }
                    ).execute()
                    total_written += len(chunk)
                    self._log(task.id, f"[Re-title] Updated {total_written}/{len(updates)} titles")

                task.last_result = f"Re-title: {len(updates)} titles updated from {len(url_to_title)} fetched posts"
                self._log(task.id, f"[Re-title] Complete: {task.last_result}")
                self.save_tasks()

                if self._on_task_complete:
                    self._on_task_complete(task, True, task.last_result)

            except Exception as e:
                self._log(task.id, f"[Re-title] Fatal error: {e}")
                import traceback
                traceback.print_exc()
                task.last_result = f"Re-title error: {str(e)[:100]}"
                self.save_tasks()
                if self._on_task_complete:
                    self._on_task_complete(task, False, task.last_result)
            finally:
                clear_current_task()
                self._unmark_running(task.id)
                gc.collect()

        threading.Thread(target=_run_retitle, daemon=True).start()
        return True

    def run_task_now(self, task_id: str) -> bool:
        """Manually trigger a task to run immediately."""
        task = self.get_task(task_id)
        if task:
            # Run in background thread to not block UI
            threading.Thread(target=self._execute_task, args=(task,), daemon=True).start()
            return True
        return False


# Global scheduler instance
_scheduler: Optional[Scheduler] = None


def get_scheduler(on_task_complete: Optional[Callable] = None,
                  on_progress: Optional[Callable] = None,
                  on_task_start: Optional[Callable] = None,
                  server_mode: bool = False, data_dir: Optional[str] = None) -> Scheduler:
    """Get the global scheduler instance."""
    global _scheduler
    if _scheduler is None:
        _scheduler = Scheduler(on_task_complete, on_progress=on_progress,
                               on_task_start=on_task_start,
                               server_mode=server_mode, data_dir=data_dir)
    else:
        if on_task_complete:
            _scheduler._on_task_complete = on_task_complete
        if on_progress:
            _scheduler._on_progress = on_progress
        if on_task_start:
            _scheduler._on_task_start = on_task_start
    return _scheduler
