"""
mcp_server — stdio MCP server exposing the Daily Audio Briefing audio pipeline.

Tools: text_to_audio, urls_to_audio, get_job, list_jobs, list_voices.
Jobs run on ONE worker thread (Kokoro should not run twice at once) and are
recorded by job_store.JobStore under <data_dir>/jobs/.

Never print to stdout here: stdout is the MCP transport.

The process exits on its own after DAB_MCP_IDLE_TIMEOUT seconds without a tool
call (see _IdleExit) so parked clients do not accumulate servers.
"""
import argparse
import functools
import logging
import os
import queue
import sys
import threading
import time
from typing import Optional

from mcp.server.fastmcp import FastMCP

import audio_jobs
import llm_fallback
from file_manager import get_data_directory
from job_store import JobStore

SERVER_NAME = "daily-audio-briefing"
MAX_URLS = 50
MAX_TEXT_CHARS = 400_000

IDLE_TIMEOUT_ENV = "DAB_MCP_IDLE_TIMEOUT"
DEFAULT_IDLE_TIMEOUT = 7200.0  # seconds; 0 disables the watchdog

log = logging.getLogger("dab.mcp")

_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def _configure_logging(data_dir: str) -> None:
    """Attach a file handler to the 'dab.mcp' logger.

    basicConfig is a no-op once the root logger has handlers (pytest, or any
    earlier import), so the handler is added explicitly here. Idempotent: the
    same log path is never attached twice.
    """
    path = os.path.join(data_dir, "mcp_server.log")
    logging.basicConfig(filename=path, level=logging.INFO, format=_LOG_FORMAT)
    for h in log.handlers:
        if isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", None) == os.path.abspath(path):
            return
    try:
        handler = logging.FileHandler(path)
    except OSError:  # unwritable data dir must not kill the server
        return
    handler.setFormatter(logging.Formatter(_LOG_FORMAT))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


class _Worker:
    """FIFO single-thread job runner."""

    def __init__(self, store: JobStore, data_dir: str):
        self.store = store
        self.data_dir = data_dir
        self.q: "queue.Queue[tuple[str, dict]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._pending = 0

    def start(self):
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="dab-mcp-worker", daemon=True)
                self._thread.start()

    def submit(self, job_id, params):
        self.start()
        # Counted before the put and cleared only after the run, so there is no
        # window where a submitted job looks idle to _IdleExit.
        with self._lock:
            self._pending += 1
        self.q.put((job_id, params))

    def busy(self) -> bool:
        """True while any submitted job is still queued or running."""
        with self._lock:
            return self._pending > 0

    def _loop(self):
        while True:
            job_id, params = self.q.get()
            try:
                self._run(job_id, params)
            except Exception as e:  # noqa: BLE001 — last-resort guard so the worker never dies
                log.exception("job %s crashed", job_id)
                try:
                    self.store.update(job_id, state="failed", error=str(e))
                except Exception:
                    pass
            finally:
                with self._lock:
                    self._pending -= 1
                self.q.task_done()

    def _run(self, job_id, params):
        self.store.update(job_id, state="running", progress="starting")
        progress = lambda msg: self.store.update(job_id, progress=msg)  # noqa: E731
        out_dir = os.path.join(self.data_dir, audio_jobs.READING_LIST_SUBDIR)
        try:
            api_key = audio_jobs.load_gemini_api_key(self.data_dir)
            instructions = audio_jobs.load_article_instructions(self.data_dir)
            if params["kind"] == "text_to_audio":
                out = audio_jobs.text_to_audio(
                    params["text"], title=params.get("title"), voice=params["voice"],
                    quality=params["quality"], output_dir=out_dir, progress=progress)
                text_path = os.path.splitext(out)[0] + ".txt"
                update_kwargs = {"state": "done", "output_path": out, "progress": "done"}
            else:
                res = audio_jobs.urls_to_audio(
                    params["urls"], title=params.get("title"), voice=params["voice"],
                    quality=params["quality"], api_key=api_key, instructions=instructions,
                    output_dir=out_dir, progress=progress)
                slim = [{"url": a["url"], "title": a["title"], "error": a["error"]}
                        for a in res["articles"]]
                out = res["output_path"]
                text_path = res["text_path"]
                update_kwargs = {"state": "done", "output_path": out, "progress": "done",
                                 "articles": slim, "skipped": res["skipped"]}

            if params.get("upload_to_drive"):
                drive_result = audio_jobs.upload_outputs_to_drive(
                    [out, text_path], params.get("drive_folder"),
                    data_dir=self.data_dir, progress=progress)
                update_kwargs["drive"] = drive_result
                if drive_result.get("status") == "error":
                    update_kwargs["progress"] = f"done (Drive upload failed: {drive_result.get('error')})"

            self.store.update(job_id, **update_kwargs)
        except Exception as e:  # noqa: BLE001 — every pipeline failure becomes a failed job
            log.warning("job %s failed: %s", job_id, e)
            self.store.update(job_id, state="failed", error=str(e))


def _exit_now():
    """Hard exit from the watchdog thread.

    sys.exit only unwinds the calling thread, and nothing is in flight when the
    watchdog fires, so there is nothing to flush but the log.
    """
    logging.shutdown()
    os._exit(0)


def idle_timeout_from_env() -> float:
    """Seconds of inactivity before the server quits; DAB_MCP_IDLE_TIMEOUT overrides."""
    raw = os.environ.get(IDLE_TIMEOUT_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_IDLE_TIMEOUT
    try:
        return max(0.0, float(raw))
    except ValueError:
        log.warning("%s=%r is not a number; using %.0fs", IDLE_TIMEOUT_ENV, raw, DEFAULT_IDLE_TIMEOUT)
        return DEFAULT_IDLE_TIMEOUT


class _IdleExit:
    """Quit once the client has stopped using the server.

    A stdio server is supposed to die with its client's pipe, and this one does
    — but the pipe only closes when the *client process* exits. A parked Claude
    session holds it open for days while sending nothing, so every new session
    adds another resident server, each still running the pipeline code it
    imported at startup. Clients respawn a stdio server on the next tool call,
    in about a second and invisibly, so quitting while idle costs nothing and
    also guarantees the next call runs current code.

    Set DAB_MCP_IDLE_TIMEOUT=0 to disable.
    """

    def __init__(self, timeout: float, is_busy, exit_fn=None, clock=time.monotonic,
                 interval: Optional[float] = None):
        self.timeout = timeout
        self.is_busy = is_busy
        self.exit_fn = exit_fn if exit_fn is not None else _exit_now
        self.clock = clock
        self.interval = interval if interval is not None else min(30.0, max(1.0, timeout / 4))
        self._lock = threading.Lock()
        self._last = clock()
        self._thread: Optional[threading.Thread] = None

    def touch(self):
        """Record client activity."""
        with self._lock:
            self._last = self.clock()

    def idle_seconds(self) -> float:
        with self._lock:
            return self.clock() - self._last

    def expired(self) -> bool:
        """True when the client has been silent past the timeout.

        A running job counts as activity: a Kokoro render can outlast the
        timeout on its own, and the client is waiting on its result.
        """
        if self.timeout <= 0:
            return False
        if self.is_busy():
            self.touch()
            return False
        return self.idle_seconds() >= self.timeout

    @property
    def started(self) -> bool:
        return self._thread is not None

    def start(self):
        """Run the watchdog. No-op when disabled or already running."""
        with self._lock:
            if self.timeout <= 0 or self._thread is not None:
                return
            self._thread = threading.Thread(target=self._loop, name="dab-mcp-idle", daemon=True)
            self._thread.start()

    def _loop(self):
        while True:
            time.sleep(self.interval)
            if self.expired():
                log.info("idle %.0fs with no jobs; exiting (the client respawns on its next call)",
                         self.idle_seconds())
                self.exit_fn()
                return


def _validate_common(voice, quality):
    if voice not in audio_jobs.KOKORO_VOICES:
        raise ValueError(f"unknown voice {voice!r}; see list_voices")
    if quality not in audio_jobs.QUALITIES:
        raise ValueError(f"quality must be one of {audio_jobs.QUALITIES}")


def build_server(data_dir: Optional[str] = None, idle_timeout: Optional[float] = None) -> FastMCP:
    # stdout is the MCP transport — silence the LLM fallback chain's prints
    # before anything can run on the worker thread.
    os.environ.setdefault("DEBUG_FALLBACK", "0")
    llm_fallback.LOG_TO_STDOUT = False

    data_dir = data_dir or get_data_directory()
    os.makedirs(data_dir, exist_ok=True)
    _configure_logging(data_dir)
    store = JobStore(os.path.join(data_dir, "jobs"))
    recovered = store.recover_interrupted()
    if recovered:
        log.info("marked %d interrupted job(s) failed", recovered)
    worker = _Worker(store, data_dir)
    idle = _IdleExit(idle_timeout_from_env() if idle_timeout is None else idle_timeout, worker.busy)
    mcp = FastMCP(SERVER_NAME, instructions=(
        "Turn text or article URLs into audio using the Daily Audio Briefing app. "
        "text_to_audio / urls_to_audio start a background job and return a job_id; "
        "poll get_job until state is done or failed. Output files land in the app's "
        "'Reading List' folder. Set upload_to_drive=true to also push the MP3 and TXT "
        "to the app's Drive folder, the one the daily briefing uses; drive_folder overrides it."))

    def _validate_drive_folder(drive_folder):
        if drive_folder is not None and not drive_folder.strip():
            raise ValueError("drive_folder is empty; omit it to use the configured folder")

    def tool(fn):
        """Register an MCP tool whose calls also count as client activity."""
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            idle.touch()
            return fn(*args, **kwargs)
        return mcp.tool()(wrapper)

    @tool
    def text_to_audio(text: str, title: Optional[str] = None,
                      voice: str = audio_jobs.DEFAULT_VOICE, quality: str = "quality",
                      upload_to_drive: bool = False, drive_folder: Optional[str] = None) -> dict:
        """Start a job that converts TEXT to speech. quality: 'quality' (Kokoro) or 'fast' (gTTS).

        Set upload_to_drive=true to also push the MP3 and TXT to the app's Drive folder,
        the one the daily briefing uses; drive_folder overrides it. Very long texts render
        at roughly 1 minute per 5,000 characters.
        """
        if not text or not text.strip():
            raise ValueError("text is empty")
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"text is {len(text)} chars; limit is {MAX_TEXT_CHARS}")
        _validate_common(voice, quality)
        _validate_drive_folder(drive_folder)
        job = store.create("text_to_audio", {"title": title, "voice": voice, "quality": quality,
                                             "chars": len(text)}, None)
        worker.submit(job["job_id"], {"kind": "text_to_audio", "text": text, "title": title,
                                      "voice": voice, "quality": quality,
                                      "upload_to_drive": upload_to_drive, "drive_folder": drive_folder})
        return {"job_id": job["job_id"], "state": "queued",
                "output_dir": os.path.join(data_dir, audio_jobs.READING_LIST_SUBDIR)}

    @tool
    def urls_to_audio(urls: list[str], title: Optional[str] = None,
                      voice: str = audio_jobs.DEFAULT_VOICE, quality: str = "quality",
                      upload_to_drive: bool = False, drive_folder: Optional[str] = None) -> dict:
        """Start a job that fetches each URL, cleans the article text, and reads them in order.

        Set upload_to_drive=true to also push the MP3 and TXT to the app's Drive folder,
        the one the daily briefing uses; drive_folder overrides it. Very long texts render
        at roughly 1 minute per 5,000 characters.
        """
        if not urls:
            raise ValueError("urls is empty")
        if len(urls) > MAX_URLS:
            raise ValueError(f"{len(urls)} urls; limit is {MAX_URLS}")
        bad = [u for u in urls if not u.lower().startswith(("http://", "https://"))]
        if bad:
            raise ValueError(f"not http(s) URLs: {bad[:3]}")
        for u in urls:
            if not audio_jobs.is_public_http_url(u):
                raise ValueError(
                    f"refusing non-public or unresolvable URL: {u} "
                    f"(set {audio_jobs.ALLOW_PRIVATE_ENV}=1 to allow private hosts)")
        _validate_common(voice, quality)
        _validate_drive_folder(drive_folder)
        job = store.create("urls_to_audio", {"title": title, "voice": voice, "quality": quality,
                                             "urls": urls}, None)
        worker.submit(job["job_id"], {"kind": "urls_to_audio", "urls": urls, "title": title,
                                      "voice": voice, "quality": quality,
                                      "upload_to_drive": upload_to_drive, "drive_folder": drive_folder})
        return {"job_id": job["job_id"], "state": "queued",
                "output_dir": os.path.join(data_dir, audio_jobs.READING_LIST_SUBDIR)}

    @tool
    def get_job(job_id: str) -> dict:
        """Status of one job: state (queued|running|done|failed), progress, output_path, error."""
        job = store.get(job_id)
        if job is None:
            raise ValueError(f"unknown job_id {job_id!r}")
        return job

    @tool
    def list_jobs(limit: int = 20) -> dict:
        """Most recent jobs, newest first."""
        return {"jobs": store.list(limit=max(1, min(int(limit), 200)))}

    @tool
    def list_voices() -> dict:
        """Kokoro voice ids accepted by the voice argument."""
        return {"voices": list(audio_jobs.KOKORO_VOICES), "default": audio_jobs.DEFAULT_VOICE}

    mcp.idle_exit = idle  # main() starts it; tests and --check leave it parked
    return mcp


def main(argv=None):
    import json
    import mcp_config

    parser = argparse.ArgumentParser(prog="dab-mcp", description="Daily Audio Briefing MCP server (stdio)")
    parser.add_argument("--data-dir", default=None, help="override the data directory")
    parser.add_argument("--print-config", action="store_true", help="print the MCP client config snippet")
    parser.add_argument("--install", action="store_true", help="add this server to Claude Code + Claude Desktop configs")
    parser.add_argument("--uninstall", action="store_true", help="remove this server from those configs")
    parser.add_argument("--check", action="store_true", help="build the server, list tools, exit 0")
    args = parser.parse_args(argv)

    if args.print_config:
        print(json.dumps(mcp_config.snippet(mcp_config.server_command()), indent=2))
        return 0
    if args.install:
        try:
            for p in mcp_config.install(mcp_config.server_command()):
                print(f"installed {mcp_config.SERVER_KEY} -> {p}")
        except mcp_config.ConfigError as e:
            print(str(e), file=sys.stderr)
            return 1
        print("Restart Claude Code / Claude Desktop to pick it up.")
        return 0
    if args.uninstall:
        try:
            for p in mcp_config.uninstall():
                print(f"removed {mcp_config.SERVER_KEY} from {p}")
        except mcp_config.ConfigError as e:
            print(str(e), file=sys.stderr)
            return 1
        return 0
    if args.check:
        server = build_server(args.data_dir)
        import asyncio
        names = [t.name for t in asyncio.run(server.list_tools())]
        print("ok:", ", ".join(names))
        return 0
    server = build_server(args.data_dir)
    server.idle_exit.start()
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
