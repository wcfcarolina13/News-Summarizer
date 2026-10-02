"""Tests for audio_jobs — the Tk-free audio pipeline core."""
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import audio_jobs  # noqa: E402
import file_manager  # noqa: E402

FIXED = datetime.datetime(2026, 9, 3, 10, 0, 0)


def test_data_directory_dev_mode_is_script_dir(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    expected = os.path.dirname(os.path.abspath(file_manager.__file__))
    assert file_manager.get_data_directory() == expected


def test_constants():
    assert audio_jobs.DEFAULT_VOICE == "af_sarah"
    assert audio_jobs.DEFAULT_VOICE in audio_jobs.KOKORO_VOICES
    assert len(audio_jobs.KOKORO_VOICES) == 12
    assert audio_jobs.READING_LIST_SUBDIR == "Reading List"
    assert audio_jobs.QUALITIES == ("quality", "fast")


def test_generate_audio_filename_uses_first_line_as_title():
    name = audio_jobs.generate_audio_filename(
        "Bitcoin ETF Approval Shakes Markets\n\nBody text here.", "wav", now=FIXED)
    assert name == "2026-09-03_bitcoin-etf-approval-shakes.wav"


def test_generate_audio_filename_short_text_falls_back():
    assert audio_jobs.generate_audio_filename("hi", "mp3", now=FIXED) == "2026-09-03_audio.mp3"


def test_reading_list_basename_joins_up_to_three_slugs():
    name = audio_jobs.reading_list_basename(
        ["First Article!", "Second: One", "Third", "Fourth"], now=FIXED)
    assert name == "2026-09-03_reading-list_first-article_second-one_third"


def test_reading_list_basename_empty_titles():
    assert audio_jobs.reading_list_basename([], now=FIXED) == "2026-09-03_reading-list_reading-list"


class _Resp:
    def __init__(self, text, status=200):
        self.text = text
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


GOOD_HTML = """<html><head><title>Good Page</title></head><body>
<nav><p>navigation text that is long enough to be a paragraph but is in nav</p></nav>
<article>
<p>This is the first real paragraph of the article and it is longer than fifty characters.</p>
<p>short</p>
<p>This is the second real paragraph of the article and it is also longer than fifty chars.</p>
</article></body></html>"""

SHORT_HTML = "<html><head><title>Tiny</title></head><body><article><p>Too short.</p></article></body></html>"

# Webflow nests the article body in <aside> and ships a paragraph-less
# <div class="content"> for layout. Stripping chrome first threw the piece away,
# and the "content" class short circuited the main-element chain before <body>.
WEBFLOW_HTML = """<html><head><title>Webflow Page</title></head><body>
<nav><p>Navigation text that is long enough to clear the paragraph minimum here.</p></nav>
<div class="content w-container"><h2>decoy container with no paragraphs</h2></div>
<aside>
<p>This is the first real paragraph of the Webflow article and it is longer than fifty characters.</p>
<p>This is the second real paragraph of the Webflow article and it is also longer than fifty chars.</p>
</aside>
<footer><p>Footer boilerplate that is also long enough to clear the paragraph minimum.</p></footer>
</body></html>"""


def test_strip_utm():
    assert audio_jobs.strip_utm("https://a.b/c?utm_source=x&id=1&utm_medium=y") == "https://a.b/c?id=1"
    assert audio_jobs.strip_utm("https://a.b/c?utm_source=x") == "https://a.b/c"


def test_fetch_articles_good_page(monkeypatch):
    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(GOOD_HTML))
    seen = []
    arts = audio_jobs.fetch_articles(["https://x.y/p?utm_source=z"], progress=seen.append)
    assert len(arts) == 1
    a = arts[0]
    assert a["url"] == "https://x.y/p"
    assert a["title"] == "Good Page"
    assert a["error"] is None
    assert "first real paragraph" in a["content"]
    assert "navigation text" not in a["content"]
    assert "short" not in a["content"].split("\n\n")
    assert seen and "1/1" in seen[0]


def test_fetch_articles_too_short_is_recorded_not_dropped(monkeypatch):
    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(SHORT_HTML))
    arts = audio_jobs.fetch_articles(["https://x.y/short"])
    assert arts[0]["content"] == ""
    assert "too short" in arts[0]["error"]


def test_fetch_articles_recovers_body_nested_in_aside(monkeypatch):
    """Webflow-shaped page: the article survives the chrome strip."""
    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(WEBFLOW_HTML))
    a = audio_jobs.fetch_articles(["https://x.y/webflow"])[0]
    assert a["error"] is None
    assert "first real paragraph" in a["content"]
    assert "second real paragraph" in a["content"]


def test_aside_recovery_still_drops_nav_and_footer():
    """The retry keeps <aside>/<header> but never re-admits menus or footers."""
    _, content = audio_jobs._extract_article(WEBFLOW_HTML)
    assert "Navigation text" not in content
    assert "Footer boilerplate" not in content


def test_paragraphless_container_does_not_short_circuit():
    """A class="content" div holding no <p> must not win over <body>."""
    _, content = audio_jobs._extract_article(WEBFLOW_HTML)
    assert "decoy container" not in content
    assert content.strip()


def test_empty_title_tag_falls_through_to_h1():
    """Webflow ships <title></title>; the <h1> must win, not the empty tag."""
    html = ("<html><head><title></title></head><body><article>"
            "<h1>The Real Headline</h1>"
            "<p>This is a real paragraph of the article, comfortably over fifty characters.</p>"
            "</article></body></html>")
    title, content = audio_jobs._extract_article(html)
    assert title == "The Real Headline"
    assert "real paragraph" in content


def test_fetch_articles_http_error_is_recorded(monkeypatch):
    def boom(url, **kw):
        raise RuntimeError("timeout")
    monkeypatch.setattr(audio_jobs.requests, "get", boom)
    arts = audio_jobs.fetch_articles(["https://x.y/err"])
    assert arts[0]["content"] == ""
    assert "timeout" in arts[0]["error"]


def test_fetch_articles_cancel_raises(monkeypatch):
    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(GOOD_HTML))
    import pytest
    with pytest.raises(audio_jobs.CancelledError):
        audio_jobs.fetch_articles(["https://x.y/1", "https://x.y/2"], cancel=lambda: True)


def test_build_clean_prompt_with_and_without_instructions():
    p = audio_jobs.build_clean_prompt("BODY", "")
    assert "TEXT TO CLEAN" in p and "BODY" in p and "ADDITIONAL USER PREFERENCES" not in p
    p2 = audio_jobs.build_clean_prompt("BODY", "drop sponsor reads")
    assert "5. ADDITIONAL USER PREFERENCES:\ndrop sponsor reads" in p2


# ---------------------------------------------------------------------------
# clean_text: rule-based by default (no LLM, no key, no spend)
# ---------------------------------------------------------------------------
def test_clean_text_default_is_rule_based_and_never_calls_llm(monkeypatch):

    def boom(*a, **kw):
        raise AssertionError("LLM chain must not be called by default")

    monkeypatch.setattr(audio_jobs, "generate_with_fallback", boom)
    monkeypatch.setattr(audio_jobs, "_configure_gemini", boom)
    seen = []
    out = audio_jobs.clean_text("Hello **world** https://x.y/z", api_key="SOME-KEY", progress=seen.append)
    assert out == "Hello world"
    assert any("rule-based" in m for m in seen)


def test_clean_text_default_with_no_key_still_cleans(monkeypatch):
    assert audio_jobs.clean_text("raw text", api_key="") == "raw text"
    assert audio_jobs.clean_text("raw   text\n\n\n\nmore words here", api_key="") == "raw text\n\nmore words here"
    assert audio_jobs.clean_text_rules("More") == ""  # a lone nav word is chrome, not prose


def test_clean_text_rules_strips_web_noise():
    src = (
        "Skip to content\nHome | News | Tech\n# Big Headline\n\nBy Jane Doe\n4 min read\n"
        "The Fed held rates steady, approx. as expected, citing &ldquo;sticky&rdquo; inflation (e.g. rent). "
        "**Markets** rallied \u2014 the S&P rose 1.2% [1] over 2020\u20132024. Read more at https://ex.com/a?utm=1 "
        "or email tips@ex.com or @handle #tag\n[Photo: Getty Images]\n(Photo by Reuters)\n"
        "* bullet one\n* bullet one\n<p>stray <b>html</b></p>\n"
        "Subscribe to our newsletter\nClick here to sign up\nRelated articles\n"
        "\u00a9 2026 Example Media. All rights reserved.\nCookies help us deliver our services.\n"
    )
    out = audio_jobs.clean_text_rules(src)
    for gone in ("Skip to content", "Home", "By Jane Doe", "min read", "https://", "tips@", "@handle", "#tag",
                 "Getty", "Reuters", "Subscribe", "Click here", "Related articles", "All rights reserved",
                 "Cookies", "<p>", "<b>", "**", "[1]", "&ldquo;", "#"):
        assert gone not in out, (gone, out)
    assert "Big Headline" in out
    assert "approximately as expected" in out
    assert "for example, rent" in out
    assert '"sticky"' in out
    assert "the S and P rose 1.2%" in out
    assert "2020 to 2024" in out
    assert "Markets rallied, the S" in out          # em dash -> spoken pause
    assert out.count("bullet one") == 1              # adjacent duplicate dropped
    assert "stray html" in out


def test_clean_text_rules_keeps_sentences_that_mention_ctas():
    line = "Dr. Smith said investors should subscribe to the view that growth will continue through next year."
    out = audio_jobs.clean_text_rules(line)
    assert out.startswith("Doctor Smith said investors should subscribe")


def test_clean_text_rules_keeps_short_sentences_with_chrome_vocabulary():
    """A short line is the normal shape of a news sentence. Chrome vocabulary
    alone ("trending", "promoted", "cookie", "newsletter", a leading "By" or
    "Updated") must never delete one — that is silent content loss."""
    kept = [
        "Bitcoin is trending higher this week.",
        "Apple promoted John Ternus to CEO.",
        "The deal was sponsored by Visa.",
        "Loading docks were full.",
        "The cookie ban takes effect in May.",
        "Updated guidance points to a stronger fourth quarter.",
        "By Friday the market had recovered.",
        "Why the Fed's newsletter problem matters",
        "Copyright law is changing fast.",
        "Meta will log in users automatically.",
        "Getty Images sued Stability AI.",
        "Meta changed its privacy policy.",
        "Follow us into the next section, where we explain.",
    ]
    for line in kept:
        assert audio_jobs.clean_text_rules(line) == line, line
    out = audio_jobs.clean_text_rules("\n".join(kept))
    assert out.count("\n") == len(kept) - 1


def test_clean_text_rules_still_drops_real_chrome():
    dropped = [
        "Subscribe", "Subscribe to our newsletter", "Sign up for our free daily newsletter.",
        "Log in to continue reading.", "Click here to sign up", "Read more", "Newsletter",
        "Cookie settings", "Privacy policy", "Advertisement", "Sponsored content", "Promoted",
        "Trending now", "Loading...", "Follow us on X", "By Jane Doe", "By Jane Doe and John Roe",
        "Updated 3 hours ago", "Published: Oct 1, 2026", "Photo: Jane Doe/Getty Images",
        "Source: company filings", "Reporting by Jane Doe; Editing by John Roe.",
        "We use cookies to improve your experience.", "5 min read", "Share this article",
        "Home | News | Tech", "Related stories", "Most popular",
    ]
    for line in dropped:
        assert audio_jobs.clean_text_rules(line) == "", line


def test_clean_text_rules_leaves_slashes_and_comparisons_alone():
    out = audio_jobs.clean_text_rules(
        "It runs 24/7 at 60 km/h on 10/01/2026 over TCP/IP. If x < 5 and y > 3, he/she wins and/or draws. "
        "It cost $5 – $10.")
    assert out == ("It runs 24/7 at 60 km/h on 10/01/2026 over TCP/IP. If x < 5 and y > 3, "
                   "he or she wins and or draws. It cost $5 to $10.")
    assert audio_jobs.clean_text_rules("2026. That was the year.") == "2026. That was the year."


def test_llm_clean_flag_is_read_from_dotenv(monkeypatch, tmp_path):
    """The MCP server is launched with no env block, so .env must work."""
    import api_usage_tracker

    monkeypatch.delenv("DAB_LLM_CLEAN", raising=False)
    monkeypatch.setattr(api_usage_tracker, "_get_usage_path", lambda: str(tmp_path / "api_usage.json"))
    monkeypatch.setattr(api_usage_tracker.os.path, "abspath", lambda p: str(tmp_path / "x.py"))
    assert audio_jobs.llm_clean_enabled() is False
    (tmp_path / ".env").write_text("DAB_LLM_CLEAN=1\n")
    assert audio_jobs.llm_clean_enabled() is True


def test_paragraph_text_keeps_spaces_around_inline_tags():
    from bs4 import BeautifulSoup
    html_doc = ("<div><p>Anthropic <a href='#'>released Claude</a> this morning, after challenges from "
                "OpenAI's <a href='#'>GPT</a> and Google's <b>Gemini</b>, both released\n   this week.</p></div>")
    out = audio_jobs._paragraph_text(BeautifulSoup(html_doc, "html.parser"))
    assert out == ("Anthropic released Claude this morning, after challenges from "
                   "OpenAI's GPT and Google's Gemini, both released this week.")


def test_clean_text_rules_repairs_mojibake():
    bad = "\u2014".encode("utf-8").decode("cp1252") + " ok " + "\u00e9".encode("utf-8").decode("latin-1")
    assert audio_jobs.clean_text_rules("A " + bad + " B") == "A, ok \u00e9 B"


def test_clean_text_rules_empty_and_never_raises():
    assert audio_jobs.clean_text_rules("") == ""
    assert audio_jobs.clean_text_rules("   \n\n ") == ""
    assert audio_jobs.clean_text_rules("[[[((( *** ___ ~~~") == ""


# ---------------------------------------------------------------------------
# clean_text: the LLM path, OPT-IN via DAB_LLM_CLEAN=1
# ---------------------------------------------------------------------------
def test_clean_text_llm_opt_in_uses_fallback_chain(monkeypatch):
    monkeypatch.setenv("DAB_LLM_CLEAN", "1")
    calls = {}

    def fake_generate(prompt, gemini_model=None, caller="", timeout=120, max_tokens=4096):
        calls["prompt"] = prompt
        calls["caller"] = caller
        calls["model"] = gemini_model
        return "  cleaned  "

    monkeypatch.setattr(audio_jobs, "_configure_gemini", lambda key, model_name: "MODEL")
    monkeypatch.setattr(audio_jobs, "generate_with_fallback", fake_generate)
    assert audio_jobs.clean_text("raw", api_key="k") == "cleaned"
    assert "raw" in calls["prompt"] and calls["caller"] == "audio_jobs.clean_text"


def test_clean_text_llm_opt_in_failure_returns_input(monkeypatch):
    monkeypatch.setenv("DAB_LLM_CLEAN", "1")
    monkeypatch.setattr(audio_jobs, "_configure_gemini", lambda key, model_name: "MODEL")

    def boom(prompt, gemini_model=None, caller="", timeout=120, max_tokens=4096):
        raise RuntimeError("provider down")

    monkeypatch.setattr(audio_jobs, "generate_with_fallback", boom)
    seen = []
    assert audio_jobs.clean_text("raw", api_key="k", progress=seen.append) == "raw"
    assert any("provider down" in m for m in seen)


def test_configure_gemini_is_none_unless_enable_gemini(monkeypatch):
    """Even with a key, no Gemini model object exists unless ENABLE_GEMINI=1."""
    monkeypatch.delenv("ENABLE_GEMINI", raising=False)
    import api_usage_tracker
    monkeypatch.setattr(api_usage_tracker, "gemini_enabled", lambda: False)
    assert audio_jobs._configure_gemini("real-looking-key", "gemini-2.5-flash") is None
    assert audio_jobs.gemini_model_or_none("real-looking-key") is None
    assert audio_jobs._configure_gemini("", "gemini-2.5-flash") is None


def test_clean_text_llm_opt_in_passes_no_gemini_model_when_gemini_off(monkeypatch):
    monkeypatch.setenv("DAB_LLM_CLEAN", "1")
    monkeypatch.delenv("ENABLE_GEMINI", raising=False)
    import api_usage_tracker
    monkeypatch.setattr(api_usage_tracker, "gemini_enabled", lambda: False)
    seen = {}
    monkeypatch.setattr(audio_jobs, "generate_with_fallback",
                        lambda prompt, **kw: seen.update(kw) or "ok")
    msgs = []
    assert audio_jobs.clean_text("raw", api_key="k", progress=msgs.append) == "ok"
    assert seen["gemini_model"] is None
    assert any("ENABLE_GEMINI not set" in m for m in msgs)


def test_combine_articles_separators():
    arts = [
        {"url": "u1", "title": "First Title", "content": "x", "cleaned": "Body one.", "error": None},
        {"url": "u2", "title": "Second", "content": "y", "cleaned": "Body two.", "error": None},
        {"url": "u3", "title": "Bad", "content": "", "cleaned": "", "error": "too short"},
    ]
    out = audio_jobs.combine_articles(arts)
    assert out.startswith("First Title.\n\nBody one.")
    assert "\n\nNext article.\n\nSecond.\n\nBody two." in out
    assert "Bad" not in out


def test_load_article_instructions_strips_comments(tmp_path):
    import json
    (tmp_path / "instruction_profiles.json").write_text(json.dumps({
        "active_profile": "P",
        "profiles": {"P": {"article_instructions": "# comment\nkeep this\n\n  \nand this"}}
    }))
    assert audio_jobs.load_article_instructions(str(tmp_path)) == "keep this\nand this"


def test_load_article_instructions_missing_file(tmp_path):
    assert audio_jobs.load_article_instructions(str(tmp_path)) == ""


def test_load_gemini_api_key_env_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "from-env")
    assert audio_jobs.load_gemini_api_key(str(tmp_path)) == "from-env"
    (tmp_path / ".env").write_text("GEMINI_API_KEY=from-file\n")
    assert audio_jobs.load_gemini_api_key(str(tmp_path)) == "from-file"


def _stub_tts(monkeypatch):
    """Replace run_tts with a stub that writes the --output file and records argv."""
    class _Calls(list):
        """List of (script, args); also records the cwd each call ran with."""

    calls = _Calls()
    calls.cwds = []
    calls.timeouts = []

    def fake_run_tts(script, args, *, cwd, log_path, timeout=None):
        calls.append((script, list(args)))
        calls.cwds.append(cwd)
        calls.timeouts.append(timeout)
        out = args[args.index("--output") + 1]
        with open(out, "wb") as f:
            f.write(b"RIFF")
        return 0

    monkeypatch.setattr(audio_jobs, "run_tts", fake_run_tts)
    monkeypatch.setattr(audio_jobs, "check_ffmpeg", lambda: False)
    return calls


def test_text_to_audio_quality_writes_file(tmp_path, monkeypatch):
    calls = _stub_tts(monkeypatch)
    out = audio_jobs.text_to_audio("Hello World Title\n\nBody.", voice="af_nova",
                                   quality="quality", output_dir=str(tmp_path))
    assert os.path.exists(out) and out.endswith(".wav")
    script, args = calls[0]
    assert script == "make_audio_quality.py"
    assert args[args.index("--voice") + 1] == "af_nova"
    assert os.path.exists(args[args.index("--input") + 1])  # text saved beside audio
    # frozen-mode chdir target: the data dir, not the output dir (Kokoro model lookup)
    assert calls.cwds[0] == file_manager.get_data_directory()


def test_text_to_audio_fast_uses_gtts_and_mp3(tmp_path, monkeypatch):
    calls = _stub_tts(monkeypatch)
    out = audio_jobs.text_to_audio("Some text here.", quality="fast", output_dir=str(tmp_path))
    assert out.endswith(".mp3") and calls[0][0] == "make_audio_fast.py"


def test_text_to_audio_title_overrides_filename(tmp_path, monkeypatch):
    _stub_tts(monkeypatch)
    out = audio_jobs.text_to_audio("body", title="My Piece", quality="quality", output_dir=str(tmp_path))
    assert os.path.basename(out).endswith("_my-piece.wav")


def test_text_to_audio_validation(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        audio_jobs.text_to_audio("x", voice="nope", output_dir=str(tmp_path))
    with pytest.raises(ValueError):
        audio_jobs.text_to_audio("x", quality="ultra", output_dir=str(tmp_path))
    with pytest.raises(ValueError):
        audio_jobs.text_to_audio("   ", output_dir=str(tmp_path))


def test_tts_timeout_for_small_text():
    chars = 8_746
    expected = audio_jobs.TTS_TIMEOUT + int(chars * audio_jobs.TTS_SECONDS_PER_CHAR)
    assert audio_jobs.tts_timeout_for(chars) == expected == 3862


def test_tts_timeout_for_scales_with_length():
    # 787,158-char reading list that previously died at the flat 3600s timeout.
    chars = 787_158
    expected = max(audio_jobs.TTS_TIMEOUT,
                    int(chars * audio_jobs.TTS_SECONDS_PER_CHAR) + audio_jobs.TTS_TIMEOUT)
    result = audio_jobs.tts_timeout_for(chars)
    assert result == expected
    assert result > 3 * 3600  # comfortably covers the ~3h real render


def test_text_to_audio_passes_scaled_timeout(tmp_path, monkeypatch):
    calls = _stub_tts(monkeypatch)
    audio_jobs.text_to_audio("Hello World Title\n\nBody.", quality="quality", output_dir=str(tmp_path))
    assert calls.timeouts[0] >= audio_jobs.TTS_TIMEOUT


def test_text_to_audio_tts_failure_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_jobs, "run_tts", lambda *a, **k: 1)
    monkeypatch.setattr(audio_jobs, "check_ffmpeg", lambda: False)
    import pytest
    with pytest.raises(RuntimeError):
        audio_jobs.text_to_audio("body text", output_dir=str(tmp_path))


def test_urls_to_audio_end_to_end(tmp_path, monkeypatch):
    calls = _stub_tts(monkeypatch)
    pages = {"https://x.y/1": GOOD_HTML, "https://x.y/2": SHORT_HTML}
    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(pages[url]))
    seen = []
    res = audio_jobs.urls_to_audio(list(pages), api_key="", output_dir=str(tmp_path), progress=seen.append)
    assert os.path.exists(res["output_path"])
    assert res["skipped"] == 1 and len(res["articles"]) == 2
    text = open(res["text_path"], encoding="utf-8").read()
    assert text.startswith("Good Page.")
    assert os.path.basename(res["output_path"]).startswith("2026-") or "_reading-list_" in res["output_path"]
    assert calls


def test_urls_to_audio_nothing_fetched_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(SHORT_HTML))
    import pytest
    with pytest.raises(RuntimeError, match="No article content"):
        audio_jobs.urls_to_audio(["https://x.y/short"], api_key="", output_dir=str(tmp_path))


def test_urls_to_audio_passes_model_name(tmp_path, monkeypatch):
    _stub_tts(monkeypatch)
    monkeypatch.setattr(audio_jobs.requests, "get", lambda url, **kw: _Resp(GOOD_HTML))
    seen = {}

    def fake_clean(text, *, api_key, instructions="", model_name="?", progress=None):
        seen["model"] = model_name
        return text

    monkeypatch.setattr(audio_jobs, "clean_text", fake_clean)
    audio_jobs.urls_to_audio(["https://x.y/1"], api_key="k", output_dir=str(tmp_path),
                             model_name="gemini-2.0-flash")
    assert seen["model"] == "gemini-2.0-flash"


# ---------------------------------------------------------------------------
# SSRF guard (used by the MCP server, which takes URLs from an agent).
# ---------------------------------------------------------------------------
def _fake_resolver(ip):
    return lambda host, port, *a, **kw: [(2, 1, 6, "", (ip, 0))]


def test_is_public_http_url_rejects_loopback(monkeypatch):
    monkeypatch.setattr(audio_jobs.socket, "getaddrinfo", _fake_resolver("127.0.0.1"))
    assert audio_jobs.is_public_http_url("http://evil.test/x") is False


def test_is_public_http_url_rejects_private(monkeypatch):
    monkeypatch.setattr(audio_jobs.socket, "getaddrinfo", _fake_resolver("10.0.0.1"))
    assert audio_jobs.is_public_http_url("https://evil.test/x") is False


def test_is_public_http_url_rejects_link_local_metadata(monkeypatch):
    monkeypatch.setattr(audio_jobs.socket, "getaddrinfo", _fake_resolver("169.254.169.254"))
    assert audio_jobs.is_public_http_url("http://metadata.test/latest") is False


def test_is_public_http_url_allows_public(monkeypatch):
    monkeypatch.setattr(audio_jobs.socket, "getaddrinfo", _fake_resolver("8.8.8.8"))
    assert audio_jobs.is_public_http_url("https://good.test/x") is True


def test_is_public_http_url_rejects_localhost_literal(monkeypatch):
    monkeypatch.setattr(audio_jobs.socket, "getaddrinfo", _fake_resolver("8.8.8.8"))
    assert audio_jobs.is_public_http_url("http://localhost:8080/x") is False
    assert audio_jobs.is_public_http_url("http://127.0.0.1/x") is False


def test_is_public_http_url_rejects_non_http(monkeypatch):
    monkeypatch.setattr(audio_jobs.socket, "getaddrinfo", _fake_resolver("8.8.8.8"))
    assert audio_jobs.is_public_http_url("file:///etc/passwd") is False


def test_is_public_http_url_env_override(monkeypatch):
    monkeypatch.setattr(audio_jobs.socket, "getaddrinfo", _fake_resolver("127.0.0.1"))
    monkeypatch.setenv(audio_jobs.ALLOW_PRIVATE_ENV, "1")
    assert audio_jobs.is_public_http_url("http://127.0.0.1:5000/x") is True


class _RedirResp:
    def __init__(self, location, status=302):
        self.text = ""
        self.status_code = status
        self.headers = {"Location": location}

    def raise_for_status(self):
        pass


def test_fetch_articles_blocks_redirect_to_private_address(monkeypatch):
    monkeypatch.setattr(audio_jobs.socket, "getaddrinfo", _fake_resolver("8.8.8.8"))
    monkeypatch.setattr(audio_jobs.requests, "get",
                        lambda url, **kw: _RedirResp("http://169.254.169.254/latest/meta-data/"))
    arts = audio_jobs.fetch_articles(["https://good.test/p"])
    assert arts[0]["content"] == ""
    assert "non-public" in arts[0]["error"]


# ---------------------------------------------------------------------------
# Drive upload of MCP renders (load_drive_folder_id / upload_outputs_to_drive)
# ---------------------------------------------------------------------------
import sys as _sys
import types as _types


def _write_settings(tmp_path, **kv):
    import json as _json
    with open(os.path.join(str(tmp_path), "settings.json"), "w", encoding="utf-8") as f:
        _json.dump(kv, f)


def test_load_drive_folder_id_present(tmp_path):
    _write_settings(tmp_path, drive_folder_id="abc123")
    assert audio_jobs.load_drive_folder_id(str(tmp_path)) == "abc123"


def test_load_drive_folder_id_missing_file(tmp_path):
    assert audio_jobs.load_drive_folder_id(str(tmp_path)) == ""


def test_load_drive_folder_id_missing_key(tmp_path):
    _write_settings(tmp_path, other="x")
    assert audio_jobs.load_drive_folder_id(str(tmp_path)) == ""


def test_load_drive_folder_id_bad_json(tmp_path):
    with open(os.path.join(str(tmp_path), "settings.json"), "w", encoding="utf-8") as f:
        f.write("{not json")
    assert audio_jobs.load_drive_folder_id(str(tmp_path)) == ""


def _fake_drive_module(upload_results, *, signed_in=True, reauth_needed=False, raise_exc=None):
    calls = []

    def upload_file(local_path, folder_id, skip_existing=True):
        if raise_exc:
            raise raise_exc
        calls.append((local_path, folder_id))
        return upload_results[os.path.basename(local_path)]

    return _types.SimpleNamespace(
        upload_file=upload_file,
        is_signed_in=lambda: signed_in,
        is_reauth_needed=lambda: reauth_needed,
        extract_folder_id_from_url=lambda x: x,
    ), calls


def test_upload_outputs_to_drive_uploaded_and_skipped(tmp_path, monkeypatch):
    mp3 = os.path.join(str(tmp_path), "a.mp3")
    txt = os.path.join(str(tmp_path), "a.txt")
    open(mp3, "w").close()
    open(txt, "w").close()
    fake, calls = _fake_drive_module({
        "a.mp3": {"id": "1", "name": "a.mp3", "size_bytes": 10, "status": "uploaded"},
        "a.txt": {"id": "2", "name": "a.txt", "size_bytes": 5, "status": "skipped"},
    })
    monkeypatch.setitem(_sys.modules, "drive_manager", fake)
    result = audio_jobs.upload_outputs_to_drive([mp3, txt], "folder123", data_dir=str(tmp_path))
    assert result["status"] == "uploaded"
    assert result["folder_id"] == "folder123"
    assert len(result["files"]) == 2
    assert {f["status"] for f in result["files"]} == {"uploaded", "skipped"}
    assert result["error"] is None
    assert len(calls) == 2


def test_upload_outputs_to_drive_one_error(tmp_path, monkeypatch):
    mp3 = os.path.join(str(tmp_path), "a.mp3")
    txt = os.path.join(str(tmp_path), "a.txt")
    open(mp3, "w").close()
    open(txt, "w").close()
    fake, _ = _fake_drive_module({
        "a.mp3": {"status": "uploaded", "id": "1", "name": "a.mp3", "size_bytes": 1},
        "a.txt": {"status": "error", "reason": "quota exceeded"},
    })
    monkeypatch.setitem(_sys.modules, "drive_manager", fake)
    result = audio_jobs.upload_outputs_to_drive([mp3, txt], "folder123", data_dir=str(tmp_path))
    assert result["status"] == "error"
    assert result["error"] == "quota exceeded"


def test_upload_outputs_to_drive_reauth_needed(tmp_path, monkeypatch):
    fake, _ = _fake_drive_module({}, reauth_needed=True)
    monkeypatch.setitem(_sys.modules, "drive_manager", fake)
    result = audio_jobs.upload_outputs_to_drive(["x.mp3"], "folder123", data_dir=str(tmp_path))
    assert result["status"] == "error"
    assert result["error"] == "Drive token expired — re-authenticate in Settings"


def test_upload_outputs_to_drive_not_signed_in(tmp_path, monkeypatch):
    fake, _ = _fake_drive_module({}, signed_in=False)
    monkeypatch.setitem(_sys.modules, "drive_manager", fake)
    result = audio_jobs.upload_outputs_to_drive(["x.mp3"], "folder123", data_dir=str(tmp_path))
    assert result["status"] == "error"
    assert result["error"] == "Drive not signed in"


def test_upload_outputs_to_drive_no_folder_configured(tmp_path, monkeypatch):
    fake, _ = _fake_drive_module({})
    monkeypatch.setitem(_sys.modules, "drive_manager", fake)
    result = audio_jobs.upload_outputs_to_drive(["x.mp3"], None, data_dir=str(tmp_path))
    assert result["status"] == "error"
    assert result["error"] == "no Drive folder configured"
    assert result["folder_id"] is None
    assert result["files"] == []


def test_upload_outputs_to_drive_uses_settings_folder_when_none_passed(tmp_path, monkeypatch):
    _write_settings(tmp_path, drive_folder_id="from-settings")
    mp3 = os.path.join(str(tmp_path), "a.mp3")
    open(mp3, "w").close()
    fake, calls = _fake_drive_module({"a.mp3": {"status": "uploaded", "id": "1", "name": "a.mp3", "size_bytes": 1}})
    monkeypatch.setitem(_sys.modules, "drive_manager", fake)
    result = audio_jobs.upload_outputs_to_drive([mp3], "", data_dir=str(tmp_path))
    assert result["folder_id"] == "from-settings"
    assert result["status"] == "uploaded"


def test_upload_outputs_to_drive_raises_exception_caught(tmp_path, monkeypatch):
    fake, _ = _fake_drive_module({}, raise_exc=RuntimeError("boom"))
    monkeypatch.setitem(_sys.modules, "drive_manager", fake)
    mp3 = os.path.join(str(tmp_path), "a.mp3")
    open(mp3, "w").close()
    result = audio_jobs.upload_outputs_to_drive([mp3], "folder123", data_dir=str(tmp_path))
    assert result["status"] == "error"
    assert result["error"] == "boom"


def test_upload_outputs_to_drive_reports_progress(tmp_path, monkeypatch):
    mp3 = os.path.join(str(tmp_path), "a.mp3")
    open(mp3, "w").close()
    fake, _ = _fake_drive_module({"a.mp3": {"status": "uploaded", "id": "1", "name": "a.mp3", "size_bytes": 1}})
    monkeypatch.setitem(_sys.modules, "drive_manager", fake)
    msgs = []
    audio_jobs.upload_outputs_to_drive([mp3], "folder123", data_dir=str(tmp_path), progress=msgs.append)
    assert any("Uploading to Drive" in m for m in msgs)


# --- chunked cleaning (2026-09-03) -------------------------------------------

def _para(i, n=60):
    return " ".join(f"Sentence {i} number {j} of the article." for j in range(n))


def test_clean_text_short_input_is_one_call(monkeypatch):
    monkeypatch.setenv("DAB_LLM_CLEAN", "1")
    calls = []
    monkeypatch.setattr(audio_jobs, "_configure_gemini", lambda key, model_name: "MODEL")
    monkeypatch.setattr(audio_jobs, "generate_with_fallback",
                        lambda prompt, **kw: calls.append(kw) or "cleaned")
    assert audio_jobs.clean_text("short text", api_key="k") == "cleaned"
    assert len(calls) == 1 and calls[0]["max_tokens"] == audio_jobs.CLEAN_MAX_TOKENS_FLOOR


def test_clean_text_long_input_is_chunked_on_paragraphs_and_rejoined(monkeypatch):
    monkeypatch.setenv("DAB_LLM_CLEAN", "1")
    text = "\n\n".join(_para(i) for i in range(30))  # ~63k chars → 3 chunks at 24k
    assert len(text) > 2 * audio_jobs.CLEAN_CHUNK_CHARS
    bodies, msgs = [], []
    monkeypatch.setattr(audio_jobs, "_configure_gemini", lambda key, model_name: "MODEL")

    def fake(prompt, **kw):
        body = prompt.split('TEXT TO CLEAN:\n"""\n', 1)[1].rsplit('\n"""', 1)[0]
        bodies.append(body)
        return f"CLEAN<{len(body)}>"

    monkeypatch.setattr(audio_jobs, "generate_with_fallback", fake)
    out = audio_jobs.clean_text(text, api_key="k", progress=msgs.append)
    assert len(bodies) >= 3
    # every chunk fits the fast rungs, starts on a paragraph boundary, and nothing is lost
    assert all(len(b) <= audio_jobs.CLEAN_CHUNK_CHARS for b in bodies)
    assert all(b.startswith("Sentence") for b in bodies)
    squash = lambda t: t.replace("\n", "").replace(" ", "")
    assert squash("".join(bodies)) == squash(text)
    assert out == "\n\n".join(f"CLEAN<{len(b)}>" for b in bodies)
    assert any("cleaning in 3 chunks" in m for m in msgs)


def test_clean_text_failed_chunk_is_kept_raw_not_dropped(monkeypatch):
    monkeypatch.setenv("DAB_LLM_CLEAN", "1")
    text = "\n\n".join(_para(i) for i in range(20))
    monkeypatch.setattr(audio_jobs, "_configure_gemini", lambda key, model_name: "MODEL")
    n = {"i": 0}

    def fake(prompt, **kw):
        n["i"] += 1
        return None if n["i"] == 2 else "cleaned"

    monkeypatch.setattr(audio_jobs, "generate_with_fallback", fake)
    msgs = []
    out = audio_jobs.clean_text(text, api_key="k", progress=msgs.append)
    parts = out.split("\n\n")
    assert parts[0] == "cleaned" and "Sentence" in out  # raw chunk survived
    assert any("Chunk 2/" in m and "keeping raw" in m for m in msgs)


def test_clean_text_all_chunks_fail_returns_input(monkeypatch):
    monkeypatch.setenv("DAB_LLM_CLEAN", "1")
    text = "\n\n".join(_para(i) for i in range(20))
    monkeypatch.setattr(audio_jobs, "_configure_gemini", lambda key, model_name: "MODEL")
    monkeypatch.setattr(audio_jobs, "generate_with_fallback", lambda prompt, **kw: None)
    assert audio_jobs.clean_text(text, api_key="k") == text


def test_clean_max_tokens_scales_with_chunk():
    assert audio_jobs._clean_max_tokens("x" * 1000) == audio_jobs.CLEAN_MAX_TOKENS_FLOOR
    assert audio_jobs._clean_max_tokens("x" * 24000) == audio_jobs.CLEAN_MAX_TOKENS_CAP
