"""Drives the MCP server in-process through the SDK client with TTS stubbed."""
import asyncio
import json
import os
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import audio_jobs  # noqa: E402
import mcp_server  # noqa: E402
from mcp.shared.memory import create_connected_server_and_client_session as connect  # noqa: E402


@pytest.fixture
def stubbed(monkeypatch):
    def fake_run_tts(script, args, *, cwd, log_path, timeout=None):
        out = args[args.index("--output") + 1]
        open(out, "wb").write(b"RIFF")
        return 0
    monkeypatch.setattr(audio_jobs, "run_tts", fake_run_tts)
    monkeypatch.setattr(audio_jobs, "check_ffmpeg", lambda: False)
    monkeypatch.setattr(audio_jobs, "load_gemini_api_key", lambda data_dir=None: "")


def _call(server, name, args):
    async def go():
        async with connect(server._mcp_server) as client:
            res = await client.call_tool(name, args)
            return res
    return asyncio.run(go())


def _payload(res):
    """Structured content if present, else parse the first text block."""
    if getattr(res, "structuredContent", None):
        return res.structuredContent
    return json.loads(res.content[0].text)


def _wait_done(server, job_id, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = _payload(_call(server, "get_job", {"job_id": job_id}))
        if job["state"] in ("done", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_list_voices(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path))
    out = _payload(_call(server, "list_voices", {}))
    assert out["default"] == "af_sarah" and "bm_lewis" in out["voices"]


def test_text_to_audio_job_completes(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path))
    out = _payload(_call(server, "text_to_audio", {"text": "Hello there. This is a test.", "title": "Test Piece"}))
    assert out["state"] == "queued" and out["job_id"]
    job = _wait_done(server, out["job_id"])
    assert job["state"] == "done", job
    assert os.path.exists(job["output_path"])
    assert os.path.dirname(job["output_path"]) == os.path.join(str(tmp_path), "Reading List")


def test_urls_to_audio_job_completes(tmp_path, stubbed, monkeypatch):
    from tests.test_audio_jobs import GOOD_HTML, _Resp
    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(GOOD_HTML))
    monkeypatch.setattr(audio_jobs, "is_public_http_url", lambda u: True)
    server = mcp_server.build_server(str(tmp_path))
    out = _payload(_call(server, "urls_to_audio", {"urls": ["https://x.y/1", "https://x.y/2"]}))
    job = _wait_done(server, out["job_id"])
    assert job["state"] == "done" and job["articles"][0]["title"] == "Good Page"
    listed = _payload(_call(server, "list_jobs", {}))
    assert listed["jobs"][0]["job_id"] == out["job_id"]


def test_validation_errors(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path))
    for name, args in [
        ("text_to_audio", {"text": "   "}),
        ("text_to_audio", {"text": "ok text", "voice": "nope"}),
        ("text_to_audio", {"text": "ok text", "quality": "ultra"}),
        ("text_to_audio", {"text": "x" * (mcp_server.MAX_TEXT_CHARS + 1)}),
        ("urls_to_audio", {"urls": []}),
        ("urls_to_audio", {"urls": ["ftp://nope"]}),
        ("urls_to_audio", {"urls": ["https://a.b"] * (mcp_server.MAX_URLS + 1)}),
    ]:
        res = _call(server, name, args)
        assert res.isError, (name, args)


def test_get_job_unknown(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path))
    assert _call(server, "get_job", {"job_id": "nope"}).isError


def test_tts_failure_marks_job_failed(tmp_path, stubbed, monkeypatch):
    monkeypatch.setattr(audio_jobs, "run_tts", lambda *a, **k: 1)
    server = mcp_server.build_server(str(tmp_path))
    out = _payload(_call(server, "text_to_audio", {"text": "will fail here"}))
    job = _wait_done(server, out["job_id"])
    assert job["state"] == "failed" and "TTS failed" in job["error"]


def test_urls_to_audio_rejects_loopback_url(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path))
    res = _call(server, "urls_to_audio", {"urls": ["http://127.0.0.1/x"]})
    assert res.isError


def test_job_articles_are_slim(tmp_path, stubbed, monkeypatch):
    from tests.test_audio_jobs import GOOD_HTML, _Resp
    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(GOOD_HTML))
    monkeypatch.setattr(audio_jobs, "is_public_http_url", lambda u: True)
    server = mcp_server.build_server(str(tmp_path))
    out = _payload(_call(server, "urls_to_audio", {"urls": ["https://x.y/1"]}))
    job = _wait_done(server, out["job_id"])
    assert job["state"] == "done", job
    art = job["articles"][0]
    assert set(art) == {"url", "title", "error"}
    assert "content" not in art and "cleaned" not in art


def test_worker_never_writes_to_stdout(tmp_path, stubbed, monkeypatch, capsys):
    """llm_fallback._log on the worker thread must not corrupt the stdio transport."""
    import io
    from contextlib import redirect_stdout
    import llm_fallback
    from tests.test_audio_jobs import GOOD_HTML, _Resp

    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(GOOD_HTML))
    monkeypatch.setattr(audio_jobs, "is_public_http_url", lambda u: True)
    monkeypatch.setattr(audio_jobs, "load_gemini_api_key", lambda data_dir=None: "k")
    monkeypatch.setattr(audio_jobs, "_configure_gemini", lambda *a, **kw: None)

    def fake_generate(*a, **kw):
        llm_fallback._log("provider x skipped")
        return "cleaned"

    monkeypatch.setattr(audio_jobs, "generate_with_fallback", fake_generate)

    buf = io.StringIO()
    with redirect_stdout(buf):
        server = mcp_server.build_server(str(tmp_path))
        out = _payload(_call(server, "urls_to_audio", {"urls": ["https://x.y/1"]}))
        job = _wait_done(server, out["job_id"])
    assert job["state"] == "done", job
    assert buf.getvalue() == ""


def _fake_drive_module_for_mcp(status="uploaded", error=None):
    import types as _types

    def upload_file(local_path, folder_id, skip_existing=True):
        name = os.path.basename(local_path)
        if status == "error" and name.endswith(".txt"):
            return {"status": "error", "reason": error or "boom", "name": name}
        return {"status": "uploaded", "id": "1", "name": name, "size_bytes": 1}

    return _types.SimpleNamespace(
        upload_file=upload_file,
        is_signed_in=lambda: True,
        is_reauth_needed=lambda: False,
        extract_folder_id_from_url=lambda x: x,
    )


def test_text_to_audio_with_drive_upload_succeeds(tmp_path, stubbed, monkeypatch):
    import sys as _sys
    monkeypatch.setitem(_sys.modules, "drive_manager", _fake_drive_module_for_mcp())
    server = mcp_server.build_server(str(tmp_path))
    out = _payload(_call(server, "text_to_audio", {
        "text": "Hello there. This is a test.", "title": "Test Piece",
        "upload_to_drive": True, "drive_folder": "folder123"}))
    job = _wait_done(server, out["job_id"])
    assert job["state"] == "done", job
    assert job["drive"]["status"] == "uploaded"
    names = [f["name"] for f in job["drive"]["files"]]
    assert any(n.endswith(".mp3") or n.endswith(".wav") for n in names)
    assert any(n.endswith(".txt") for n in names)


def test_text_to_audio_drive_upload_failure_does_not_fail_job(tmp_path, stubbed, monkeypatch):
    import sys as _sys
    monkeypatch.setitem(_sys.modules, "drive_manager", _fake_drive_module_for_mcp(status="error", error="quota"))
    server = mcp_server.build_server(str(tmp_path))
    out = _payload(_call(server, "text_to_audio", {
        "text": "Hello there. This is a test.",
        "upload_to_drive": True, "drive_folder": "folder123"}))
    job = _wait_done(server, out["job_id"])
    assert job["state"] == "done", job
    assert job["drive"]["status"] == "error"
    assert "Drive upload failed" in job["progress"]


def test_text_to_audio_without_drive_flag_has_no_drive_key(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path))
    out = _payload(_call(server, "text_to_audio", {"text": "no drive here please"}))
    job = _wait_done(server, out["job_id"])
    assert job["state"] == "done", job
    assert not job.get("drive")


def test_text_to_audio_empty_drive_folder_is_error(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path))
    res = _call(server, "text_to_audio", {"text": "ok text", "drive_folder": ""})
    assert res.isError


def test_urls_to_audio_empty_drive_folder_is_error(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path))
    res = _call(server, "urls_to_audio", {"urls": ["https://a.b"], "drive_folder": ""})
    assert res.isError


def test_urls_to_audio_with_drive_upload_succeeds(tmp_path, stubbed, monkeypatch):
    import sys as _sys
    from tests.test_audio_jobs import GOOD_HTML, _Resp
    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(GOOD_HTML))
    monkeypatch.setattr(audio_jobs, "is_public_http_url", lambda u: True)
    monkeypatch.setitem(_sys.modules, "drive_manager", _fake_drive_module_for_mcp())
    server = mcp_server.build_server(str(tmp_path))
    out = _payload(_call(server, "urls_to_audio", {
        "urls": ["https://x.y/1"], "upload_to_drive": True, "drive_folder": "folder123"}))
    job = _wait_done(server, out["job_id"])
    assert job["state"] == "done", job
    assert job["drive"]["status"] == "uploaded"


# --- idle shutdown ------------------------------------------------------------
# The server used to outlive its client indefinitely: a stdio pipe only reaches
# EOF when the client *process* exits, and a parked Claude session keeps it open
# for days. Eight servers were resident at once on 2026-09-11.


def test_idle_exit_fires_when_the_client_goes_quiet():
    fired = threading.Event()
    idle = mcp_server._IdleExit(timeout=0.05, is_busy=lambda: False,
                                exit_fn=fired.set, interval=0.01)
    idle.start()
    assert fired.wait(5), "watchdog never fired on an idle server"


def test_idle_exit_holds_off_while_a_job_runs():
    busy = True
    idle = mcp_server._IdleExit(timeout=0.05, is_busy=lambda: busy, exit_fn=lambda: None,
                                interval=0.01)
    time.sleep(0.1)
    assert idle.expired() is False, "exited out from under a running job"
    busy = False
    assert idle.idle_seconds() < 0.05, "a busy check should count as activity"
    time.sleep(0.1)
    assert idle.expired() is True


def test_idle_exit_disabled_by_zero_timeout():
    fired = threading.Event()
    idle = mcp_server._IdleExit(timeout=0, is_busy=lambda: False, exit_fn=fired.set, interval=0.01)
    idle.start()
    assert idle.started is False
    assert idle.expired() is False
    assert not fired.wait(0.2)


def test_idle_timeout_env_parsing(monkeypatch):
    monkeypatch.delenv(mcp_server.IDLE_TIMEOUT_ENV, raising=False)
    assert mcp_server.idle_timeout_from_env() == mcp_server.DEFAULT_IDLE_TIMEOUT
    monkeypatch.setenv(mcp_server.IDLE_TIMEOUT_ENV, "30")
    assert mcp_server.idle_timeout_from_env() == 30.0
    monkeypatch.setenv(mcp_server.IDLE_TIMEOUT_ENV, "0")
    assert mcp_server.idle_timeout_from_env() == 0.0
    monkeypatch.setenv(mcp_server.IDLE_TIMEOUT_ENV, "soon")
    assert mcp_server.idle_timeout_from_env() == mcp_server.DEFAULT_IDLE_TIMEOUT


def test_build_server_does_not_start_the_watchdog(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path))
    assert server.idle_exit.started is False


def test_tool_call_resets_the_idle_clock(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path))
    time.sleep(0.05)
    before = server.idle_exit.idle_seconds()
    assert before >= 0.05
    _call(server, "list_voices", {})
    assert server.idle_exit.idle_seconds() < before


def test_worker_stays_busy_until_the_job_finishes(tmp_path, stubbed):
    server = mcp_server.build_server(str(tmp_path), idle_timeout=0)
    out = _payload(_call(server, "text_to_audio", {"text": "Hello there."}))
    _wait_done(server, out["job_id"])
    deadline = time.time() + 5
    while server.idle_exit.is_busy() and time.time() < deadline:
        time.sleep(0.01)
    assert server.idle_exit.is_busy() is False


def test_server_process_exits_while_its_client_holds_the_pipe_open(tmp_path):
    """End-to-end: the leak itself. stdin never closes, the server quits anyway."""
    env = dict(os.environ, DAB_MCP_IDLE_TIMEOUT="2")
    repo = os.path.join(os.path.dirname(__file__), "..")
    proc = subprocess.Popen([sys.executable, os.path.join(repo, "mcp_server.py"),
                             "--data-dir", str(tmp_path)],
                            cwd=repo, env=env, text=True, bufsize=1,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    try:
        proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "0"}}}) + "\n")
        proc.stdin.flush()
        assert '"result"' in proc.stdout.readline(), "server never completed the handshake"
        # stdin deliberately stays open, exactly as a parked client leaves it.
        proc.wait(timeout=30)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
