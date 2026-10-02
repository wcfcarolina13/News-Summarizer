"""Chain shape + plumbing tests for llm_fallback (2026-09-03 changes).

Cerebras is gone (402 on every completion since 2026-08-18), Groq leads,
max_tokens reaches the HTTP providers and the local floor, and the
DAB_SUMMARIZER A/B switch is honoured only by summarizer call sites.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import llm_fallback  # noqa: E402


def _names():
    return [p["name"] for p in llm_fallback._HTTP_PROVIDERS]


def test_cerebras_removed_and_groq_leads():
    assert "cerebras" not in _names()
    assert _names()[:2] == ["groq", "cloudflare"]


def test_provider_fallback_models_go_in_request_body(monkeypatch):
    import io, json
    sent = {}

    class _Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout=0):
        sent["body"] = json.loads(req.data)
        return _Resp(json.dumps({"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}).encode())

    monkeypatch.setattr(llm_fallback._urlreq, "urlopen", fake_urlopen)
    monkeypatch.setattr(llm_fallback, "_load_key", lambda env: "k")
    monkeypatch.setattr(llm_fallback, "_debug", False)
    p = next(x for x in llm_fallback._HTTP_PROVIDERS if x["name"] == "openrouter")
    assert llm_fallback._http_provider_generate(p, "x") == "hi"
    assert sent["body"]["models"][0] == p["model"] and len(sent["body"]["models"]) >= 2
    assert all(m.endswith(":free") for m in sent["body"]["models"])
    g = next(x for x in llm_fallback._HTTP_PROVIDERS if x["name"] == "groq")
    llm_fallback._http_provider_generate(g, "x")
    assert "models" not in sent["body"]


def test_openrouter_default_is_a_free_non_reasoning_model():
    p = next(x for x in llm_fallback._HTTP_PROVIDERS if x["name"] == "openrouter")
    assert p["model"].endswith(":free")
    assert "llama-3.3-70b" not in p["model"]  # retired from the free tier 2026-09


@pytest.fixture
def isolated(monkeypatch):
    """Every provider 'configured', Gemini off, local floor off, no override."""
    monkeypatch.setattr(llm_fallback, "_load_key", lambda env: "k")
    monkeypatch.setattr(llm_fallback, "_gemini_enabled", lambda: False)
    monkeypatch.setattr(llm_fallback, "_LOCAL_ENABLED", False)
    monkeypatch.setattr(llm_fallback, "_debug", False)
    monkeypatch.delenv("DAB_SUMMARIZER", raising=False)


def test_max_tokens_reaches_http_provider(isolated, monkeypatch):
    seen = {}

    def fake(p, prompt, max_tokens=4096, timeout=120, model=None):
        seen.update(name=p["name"], max_tokens=max_tokens, model=model)
        return "out"

    monkeypatch.setattr(llm_fallback, "_http_provider_generate", fake)
    assert llm_fallback.generate_with_fallback("p", caller="x", max_tokens=8000) == "out"
    assert seen == {"name": "groq", "max_tokens": 8000, "model": None}


def test_max_tokens_reaches_local_floor(isolated, monkeypatch):
    monkeypatch.setattr(llm_fallback, "_http_provider_generate", lambda *a, **k: None)
    monkeypatch.setattr(llm_fallback, "_LOCAL_ENABLED", True)
    seen = {}

    def fake_local(prompt, max_tokens=4096):
        seen["max_tokens"] = max_tokens
        return "local"

    monkeypatch.setattr(llm_fallback, "_ollama_generate", fake_local)
    assert llm_fallback.generate_with_fallback("p", caller="x", max_tokens=6000) == "local"
    assert seen["max_tokens"] == 6000


def test_ceiling_skips_groq_for_long_prompt(isolated, monkeypatch):
    calls = []
    monkeypatch.setattr(llm_fallback, "_http_provider_generate",
                        lambda p, *a, **k: calls.append(p["name"]) or "ok")
    llm_fallback.generate_with_fallback("x" * 60000, caller="x")  # ~15k tokens
    assert calls == ["cloudflare"]


def test_summarizer_override_tried_first_for_summarizer_caller(isolated, monkeypatch):
    monkeypatch.setenv("DAB_SUMMARIZER", "cloudflare:@cf/moonshotai/kimi-k2.6")
    calls = []

    def fake(p, prompt, max_tokens=4096, timeout=120, model=None):
        calls.append((p["name"], model))
        return "ok"

    monkeypatch.setattr(llm_fallback, "_http_provider_generate", fake)
    out = llm_fallback.generate_with_fallback("p", caller="fetcher._summarize_yt")
    assert out == "ok"
    assert calls == [("cloudflare", "@cf/moonshotai/kimi-k2.6")]


def test_summarizer_override_falls_back_to_chain_on_failure(isolated, monkeypatch):
    monkeypatch.setenv("DAB_SUMMARIZER", "openrouter:nvidia/nemotron-3-super-120b-a12b:free")
    calls = []

    def fake(p, prompt, max_tokens=4096, timeout=120, model=None):
        calls.append((p["name"], model))
        return None if model else "ok"

    monkeypatch.setattr(llm_fallback, "_http_provider_generate", fake)
    assert llm_fallback.generate_with_fallback("p", caller="fetcher._summarize_article") == "ok"
    # override first (model split on the FIRST colon so ':free' survives), then the chain
    assert calls[0] == ("openrouter", "nvidia/nemotron-3-super-120b-a12b:free")
    assert calls[1] == ("groq", None)


def test_summarizer_override_ignored_for_cleaning_caller(isolated, monkeypatch):
    monkeypatch.setenv("DAB_SUMMARIZER", "cloudflare:@cf/moonshotai/kimi-k2.6")
    calls = []
    monkeypatch.setattr(llm_fallback, "_http_provider_generate",
                        lambda p, *a, **k: calls.append((p["name"], k.get("model"))) or "ok")
    llm_fallback.generate_with_fallback("p", caller="audio_jobs.clean_text")
    assert calls == [("groq", None)]


def test_summarizer_override_unknown_provider_is_ignored(isolated, monkeypatch):
    monkeypatch.setenv("DAB_SUMMARIZER", "cerebras:gpt-oss-120b")
    assert llm_fallback._summarizer_override() is None
    monkeypatch.setenv("DAB_SUMMARIZER", "garbage")
    assert llm_fallback._summarizer_override() is None


# ---------------------------------------------------------------------------
# Gemini is a paid surface: three independent gates (2026-10-01)
# ---------------------------------------------------------------------------
def test_tracker_refuses_generate_content_when_gemini_disabled(monkeypatch):
    import api_usage_tracker

    monkeypatch.setattr(api_usage_tracker, "gemini_enabled", lambda: False)

    class _Model:
        def generate_content(self, prompt):
            raise AssertionError("paid generate_content must never run with ENABLE_GEMINI unset")

    tracker = api_usage_tracker.APIUsageTracker.__new__(api_usage_tracker.APIUsageTracker)
    with pytest.raises(api_usage_tracker.BudgetExceeded):  # GeminiDisabled subclasses it
        api_usage_tracker.APIUsageTracker.tracked_generate(tracker, _Model(), "p", caller="t")


def test_gemini_enabled_reads_env_then_dotenv(monkeypatch, tmp_path):
    import api_usage_tracker

    monkeypatch.delenv("ENABLE_GEMINI", raising=False)
    monkeypatch.setattr(api_usage_tracker, "_get_usage_path", lambda: str(tmp_path / "api_usage.json"))
    monkeypatch.setattr(api_usage_tracker.os.path, "abspath", lambda p: str(tmp_path / "x.py"))
    assert api_usage_tracker.gemini_enabled() is False
    (tmp_path / ".env").write_text("GEMINI_API_KEY=abc\nENABLE_GEMINI=1\n")
    assert api_usage_tracker.gemini_enabled() is True
    monkeypatch.setenv("ENABLE_GEMINI", "0")
    assert api_usage_tracker.gemini_enabled() is False  # environment wins


def test_chain_with_gemini_disabled_never_calls_tracker(isolated, monkeypatch):
    import api_usage_tracker

    def boom(*a, **kw):
        raise AssertionError("tracked_generate must not be reached")

    monkeypatch.setattr(api_usage_tracker.APIUsageTracker, "tracked_generate", boom)
    monkeypatch.setattr(llm_fallback, "_http_provider_generate", lambda p, prompt, **kw: "free")
    assert llm_fallback.generate_with_fallback("p", gemini_model=object(), caller="x") == "free"
