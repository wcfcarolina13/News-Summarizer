"""AUDIO_ENABLED switch for the scheduled briefing pipeline.

Runs the real Scheduler._execute_pipeline_task end to end with fetch, TTS and
Drive stubbed (no network, no LLM, no paid APIs). With the switch off (the
default) the run must still fetch, summarize, save the text and commit the
dedup caches, and must never reach the readiness gate, TTS or Drive.
"""
import datetime as dt
import os
import subprocess
import sys
import types

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import scheduler as scheduler_mod  # noqa: E402
from scheduler import Scheduler, ScheduledTask, audio_enabled  # noqa: E402


# --- audio_enabled() --------------------------------------------------------

def test_audio_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("AUDIO_ENABLED", raising=False)
    monkeypatch.setattr(scheduler_mod, "__file__", str(tmp_path / "scheduler.py"))
    assert audio_enabled(str(tmp_path)) is False


@pytest.mark.parametrize("line,expected", [
    ("AUDIO_ENABLED=1", True),
    ("AUDIO_ENABLED=true", True),
    ("AUDIO_ENABLED='yes'  # comment", True),
    ("AUDIO_ENABLED=0", False),
    ("AUDIO_ENABLED=", False),
])
def test_audio_enabled_reads_dotenv(tmp_path, monkeypatch, line, expected):
    monkeypatch.delenv("AUDIO_ENABLED", raising=False)
    monkeypatch.setattr(scheduler_mod, "__file__", str(tmp_path / "scheduler.py"))
    (tmp_path / ".env").write_text(f"GEMINI_API_KEY=x\n{line}\n")
    assert audio_enabled(str(tmp_path)) is expected


def test_env_var_overrides_dotenv(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("AUDIO_ENABLED=1\n")
    monkeypatch.setenv("AUDIO_ENABLED", "0")
    assert audio_enabled(str(tmp_path)) is False


# --- full pipeline run with audio off ---------------------------------------

class _Item:
    def __init__(self, title):
        self.title = title
        self.summary = f"{title} summary."
        self.content = self.summary
        self.metadata = {}


class _FakeFetcher:
    instances = []

    def __init__(self, *a, **kw):
        self.committed = False
        self.defer_cache = False
        _FakeFetcher.instances.append(self)

    def fetch_all_sources(self, enabled, cutoff, **kw):
        return [_Item("Video one"), _Item("Article two")]

    def rewrite_local_note_for_audio(self, title, content, instructions):
        return None

    def commit_processed_cache(self):
        self.committed = True
        return 1

    def pending_cache_count(self):
        return 0


AUDIO_CALLS = []


def _boom(*a, **kw):
    # Recorded as well as raised: the pipeline swallows gate/TTS exceptions
    # (fail-open), so the list is what the tests assert on.
    AUDIO_CALLS.append(a)
    raise AssertionError("audio path must not run while AUDIO_ENABLED is off")


@pytest.fixture
def pipeline_env(tmp_path, monkeypatch):
    import file_manager
    import source_fetcher
    import local_markdown_source
    import api_usage_tracker

    monkeypatch.delenv("AUDIO_ENABLED", raising=False)
    monkeypatch.delenv("ENABLE_GEMINI", raising=False)
    monkeypatch.setattr(scheduler_mod, "__file__", str(tmp_path / "scheduler.py"))
    (tmp_path / ".env").write_text("GEMINI_API_KEY=dummy-not-used\n")

    orig_init = file_manager.FileManager.__init__

    def fm_init(self, base_dir=None):
        orig_init(self, base_dir=base_dir or str(tmp_path))
    monkeypatch.setattr(file_manager.FileManager, "__init__", fm_init)

    src = types.SimpleNamespace(name="S", enabled=True)
    monkeypatch.setattr(source_fetcher, "load_sources", lambda *a: [src])
    monkeypatch.setattr(source_fetcher, "SourceFetcher", _FakeFetcher)
    monkeypatch.setattr(source_fetcher, "format_items_for_audio",
                        lambda items: " ".join(i.summary for i in items))

    note = _Item("Vault note")
    voiced = []
    monkeypatch.setattr(local_markdown_source, "load_local_markdown_items",
                        lambda data_dir, defer_commit=False: [note])
    monkeypatch.setattr(local_markdown_source, "commit_voiced_items",
                        lambda data_dir, items: voiced.extend(items))

    monkeypatch.setattr(api_usage_tracker, "get_tracker",
                        lambda: types.SimpleNamespace(is_over_budget=lambda: False, _data={}))

    # Anything audio-side explodes.
    monkeypatch.setattr(subprocess, "Popen", _boom)
    monkeypatch.setattr(Scheduler, "_pipeline_drive_upload", _boom)
    monkeypatch.setitem(sys.modules, "drive_manager", types.SimpleNamespace(
        upload_file=_boom, is_signed_in=_boom, is_reauth_needed=_boom))
    monkeypatch.setitem(sys.modules, "briefing_gate", types.SimpleNamespace(
        render_blocked=_boom, load_gate_config=_boom))

    _FakeFetcher.instances.clear()
    AUDIO_CALLS.clear()
    s = Scheduler.__new__(Scheduler)
    s._on_progress = None
    s.server_mode = False
    task = ScheduledTask(id="t1", name="News Summarizer Pipeline",
                         task_type="briefing_pipeline", audio_quality="quality",
                         upload_to_drive=True, drive_folder_id="folder123")
    return s, task, tmp_path, voiced


def _summary_path(tmp_path):
    today = dt.date.today()
    year, week, _ = today.isocalendar()
    return tmp_path / f"Week_{week}_{year}" / f"{today.isoformat()}_News.txt"


def test_pipeline_with_audio_off_saves_text_and_skips_audio(pipeline_env, capsys):
    s, task, tmp_path, voiced = pipeline_env
    (tmp_path / "pending_render.json").write_text('{"date": "2000-01-01"}')

    result = s._execute_pipeline_task(task)

    out = capsys.readouterr().out
    assert result is None
    assert "Audio paused (AUDIO_ENABLED is off)" in out
    summary = _summary_path(tmp_path)
    assert summary.exists()
    text = summary.read_text()
    assert "Video one" in text and "Vault note" in text   # vault notes still processed
    assert not list(summary.parent.glob("*.mp3"))
    assert task.last_result.startswith("OK (audio paused): 3 items")
    assert _FakeFetcher.instances[0].committed
    assert [n.title for n in voiced] == ["Vault note"]
    assert not (tmp_path / "pending_render.json").exists()
    assert AUDIO_CALLS == []


def test_control_audio_on_reaches_audio_path(pipeline_env, monkeypatch):
    """Positive control: the same run with AUDIO_ENABLED=1 does hit gate/TTS/Drive."""
    s, task, tmp_path, _ = pipeline_env
    monkeypatch.setenv("AUDIO_ENABLED", "1")
    with pytest.raises(AssertionError):
        s._execute_pipeline_task(task)
    assert AUDIO_CALLS, "audio path was never reached with the switch on"


def test_second_run_same_day_with_audio_off_does_not_resume_tts(pipeline_env, capsys):
    s, task, tmp_path, _ = pipeline_env
    summary = _summary_path(tmp_path)
    summary.parent.mkdir(parents=True)
    summary.write_text("already saved")

    s._execute_pipeline_task(task)

    assert "Audio paused" in capsys.readouterr().out
    assert task.last_result == "OK (audio paused): today's summary already saved"
    assert _FakeFetcher.instances == []
    assert AUDIO_CALLS == []
