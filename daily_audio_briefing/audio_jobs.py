"""
audio_jobs — the Tk-free core of the Reading List → Audio and Direct Audio flows.

Pure functions: fetch article text from URLs, clean it for listening (rule-based
by default — no LLM, no API key, no spend), combine, and synthesize with Kokoro
or gTTS. Used by gui_app.py (dialogs) and mcp_server.py (agents). No Tk, no MCP
here.

Cleaning tiers (see clean_text):
  default            clean_text_rules() — regex/rule-based, zero cost, offline.
  DAB_LLM_CLEAN=1    the free llm_fallback chain (Groq/Cloudflare/.../local Ollama).
  + ENABLE_GEMINI=1  additionally lets the chain try the PAID Gemini API first.
"""
import datetime
import html
import importlib
import ipaddress
import io
import json
import os
import re
import socket
import subprocess
import sys
import time
import unicodedata
from contextlib import redirect_stdout, redirect_stderr

import requests
from bs4 import BeautifulSoup
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, urljoin

from llm_fallback import generate_with_fallback
from source_fetcher import _clean_title_for_audio
from text_chunks import split_text
from file_manager import FileManager, get_data_directory
from convert_to_mp3 import check_ffmpeg

KOKORO_VOICES = [
    "af_heart", "af_sarah", "af_nova", "af_sky", "af_bella",
    "am_adam", "am_michael", "am_echo",
    "bf_emma", "bf_isabella",
    "bm_george", "bm_lewis",
]
DEFAULT_VOICE = "af_sarah"
READING_LIST_SUBDIR = "Reading List"
QUALITIES = ("quality", "fast")

_STOP_WORDS = {
    'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for',
    'of', 'with', 'by', 'from', 'as', 'is', 'was', 'are', 'were', 'been',
    'be', 'have', 'has', 'had', 'do', 'does', 'did', 'will', 'would',
    'could', 'should', 'may', 'might', 'must', 'this', 'that', 'these',
    'those', 'it', 'its', 'they', 'their', 'we', 'our', 'you', 'your',
    'he', 'she', 'him', 'her', 'his', 'i', 'my', 'me', 'what', 'which',
    'who', 'how', 'when', 'where', 'why', 'all', 'each', 'every', 'both',
    'few', 'more', 'most', 'other', 'some', 'such', 'no', 'not', 'only',
    'own', 'same', 'so', 'than', 'too', 'very', 'just', 'also', 'now',
    'new', 'says', 'said', 'according', 'report', 'reports', 'today'
}


def _date_str(now=None):
    return (now or datetime.datetime.now()).strftime("%Y-%m-%d")


def generate_audio_filename(text, extension="wav", now=None):
    """'2026-09-03_bitcoin-etf-approval.wav' from the text's first line/sentence.

    Moved verbatim from gui_app.generate_audio_filename.
    """
    date_str = _date_str(now)
    if not text or len(text.strip()) < 10:
        return f"{date_str}_audio.{extension}"

    lines = text.strip().split('\n')
    first_line = lines[0].strip() if lines else ""
    if first_line and len(first_line) < 100 and not first_line.endswith('.'):
        topic_source = first_line
    else:
        sentences = re.split(r'[.!?]', text[:500])
        topic_source = sentences[0] if sentences else text[:100]

    words = re.findall(r'\b[a-zA-Z]{3,}\b', topic_source.lower())
    key_words = [w for w in words if w not in _STOP_WORDS][:5]
    if not key_words:
        key_words = words[:3] if words else ['audio']

    topic_slug = '-'.join(key_words[:4])
    topic_slug = re.sub(r'[^a-z0-9\-]', '', topic_slug)
    topic_slug = re.sub(r'-+', '-', topic_slug).strip('-')
    if len(topic_slug) > 40:
        topic_slug = topic_slug[:40].rsplit('-', 1)[0]
    if not topic_slug:
        topic_slug = "audio"
    return f"{date_str}_{topic_slug}.{extension}"


def reading_list_basename(titles, now=None):
    """'2026-09-03_reading-list_<slug>_<slug>_<slug>' from up to three titles.

    Moved from gui_app._process_reading_list_inner step 4.
    """
    slugs = []
    for title in titles[:3]:
        slug = re.sub(r'[^a-z0-9]+', '-', title.lower().strip())[:30].strip('-')
        if slug:
            slugs.append(slug)
    slug_part = "_".join(slugs) if slugs else "reading-list"
    if len(slug_part) > 80:
        slug_part = slug_part[:80].rsplit('-', 1)[0]
    return f"{_date_str(now)}_reading-list_{slug_part}"


_UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
       'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
FETCH_TIMEOUT = 30
MIN_PARAGRAPH_CHARS = 50
MIN_ARTICLE_CHARS = 100


class CancelledError(Exception):
    """Raised by pipeline steps when cancel() returns True."""


def _check_cancel(cancel):
    if cancel and cancel():
        raise CancelledError()


def _say(progress, msg):
    if progress:
        progress(msg)


def strip_utm(url):
    parts = urlsplit(url)
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not k.lower().startswith("utm_")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment))


# Tags that never hold article prose, versus layout chrome that usually doesn't
# but sometimes wraps the whole piece (Webflow templates nest the body in
# <aside>; some themes use <header>). Only the latter are kept on the retry --
# <nav> and <footer> never hold the article, so letting them back in would just
# read menus and cookie notices aloud.
_NEVER_PROSE_TAGS = ['script', 'style', 'iframe', 'nav', 'footer']
_CHROME_TAGS = ['header', 'aside']


def _paragraph_text(elem):
    """Joined text of an element's paragraphs worth reading aloud.

    Whitespace is collapsed, not stripped per text node: get_text(strip=True)
    glues the words around every inline tag ("Anthropic<a>released</a>" →
    "Anthropicreleased"), which the rule-based cleaner cannot undo.
    """
    texts = (' '.join(p.get_text().split()) for p in elem.find_all('p'))
    return '\n\n'.join(t for t in texts if len(t) > MIN_PARAGRAPH_CHARS)


def _extract_body(soup, *, strip_chrome):
    """Paragraph text from the main element of an already-parsed document.

    Candidates are tried in order of specificity, but a candidate that holds no
    paragraphs is skipped rather than accepted: Webflow ships a decoy
    <div class="content w-container"> for layout, and taking it would short
    circuit the chain before <body> and yield nothing.
    """
    drop = _NEVER_PROSE_TAGS + (_CHROME_TAGS if strip_chrome else [])
    for elem in soup.find_all(drop):
        elem.decompose()
    candidates = (
        soup.find('article'), soup.find('main'),
        soup.find(class_=re.compile(r'content|article|post', re.I)),
        soup.find('body'),
    )
    for main_elem in candidates:
        if main_elem is None:
            continue
        text = _paragraph_text(main_elem)
        if text.strip():
            return text
    return ""


def _extract_article(html):
    """(title, content) using the reading-list dialog's rules."""
    soup = BeautifulSoup(html, 'html.parser')
    title = ""
    # An empty-but-present <title> must not win over a usable <h1>: Webflow ships
    # <title></title> and fills it in via JS, which left the article titled with
    # its own URL -- and the URL then got read aloud as the opening line.
    for cand in (soup.find('title'), soup.find('h1')):
        if cand is not None and cand.get_text(strip=True):
            title = cand.get_text(strip=True)
            break
    content = _extract_body(soup, strip_chrome=True)
    # Chrome stripping can only ever remove text, so if keeping <aside>/<header>
    # yields dramatically more, those tags were wrapping the article itself
    # (Webflow does this). Short-lived nav/footer paragraphs rarely clear
    # MIN_PARAGRAPH_CHARS, so a normal page does not trip the 2x margin.
    kept = _extract_body(BeautifulSoup(html, 'html.parser'), strip_chrome=False)
    if len(kept.strip()) > 2 * len(content.strip()):
        content = kept
    return title, content


# ---------------------------------------------------------------------------
# SSRF guard — used by the MCP server, which accepts URLs from an agent and so
# could otherwise be steered at cloud metadata endpoints or localhost services.
# Not applied to the GUI path (the user typed those URLs themselves).
# ---------------------------------------------------------------------------
ALLOW_PRIVATE_ENV = "DAB_MCP_ALLOW_PRIVATE_URLS"


def _allow_private_urls():
    return os.environ.get(ALLOW_PRIVATE_ENV, "").strip().lower() in ("1", "true", "yes")


def _addr_is_public(ip_str):
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return not (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def is_public_http_url(url) -> bool:
    """True when url is http(s) and every address its host resolves to is public.

    Rejects loopback / private / link-local / reserved / multicast targets and
    the literal hostname 'localhost'. Set DAB_MCP_ALLOW_PRIVATE_URLS=1 to bypass
    (for local testing against a dev server).
    """
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    if _allow_private_urls():
        return True
    host = parts.hostname
    if not host:
        return False
    if host.strip("[]").lower() in ("localhost", "localhost.localdomain"):
        return False
    # An IP literal is checked directly — no DNS involved.
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        return _addr_is_public(host.strip("[]"))
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return False
    if not infos:
        return False
    for info in infos:
        sockaddr = info[4]
        if not sockaddr or not _addr_is_public(sockaddr[0]):
            return False
    return True


MAX_REDIRECT_HOPS = 3


def _get_with_guarded_redirects(url):
    """requests.get that will not follow a redirect into a non-public address."""
    if _allow_private_urls():
        return requests.get(url, timeout=FETCH_TIMEOUT, headers={'User-Agent': _UA})
    current = url
    for _ in range(MAX_REDIRECT_HOPS + 1):
        resp = requests.get(current, timeout=FETCH_TIMEOUT, headers={'User-Agent': _UA},
                            allow_redirects=False)
        status = getattr(resp, "status_code", 200)
        if not (300 <= status < 400):
            return resp
        loc = (getattr(resp, "headers", None) or {}).get("Location")
        if not loc:
            return resp
        current = urljoin(current, loc)
        if not is_public_http_url(current):
            raise ValueError(f"redirect to a non-public URL blocked: {current}")
    raise ValueError(f"too many redirects (>{MAX_REDIRECT_HOPS}) for {url}")


def fetch_articles(urls, *, progress=None, cancel=None):
    """Fetch each URL and extract listenable body text.

    Returns one dict per URL, in order: {url, title, content, error}.
    A failed or too-short fetch keeps its slot with content "" and an error
    message, so callers can report exactly what was skipped.
    """
    articles = []
    total = len(urls)
    for i, raw_url in enumerate(urls):
        _check_cancel(cancel)
        url = strip_utm(raw_url.strip())
        _say(progress, f"[1/5] Fetching article {i + 1}/{total}...")
        rec = {"url": url, "title": url, "content": "", "error": None}
        try:
            resp = _get_with_guarded_redirects(url)
            resp.raise_for_status()
            title, content = _extract_article(resp.text)
            if title:
                rec["title"] = title
            if content and len(content.strip()) > MIN_ARTICLE_CHARS:
                rec["content"] = content
            else:
                rec["error"] = "too short or empty after extraction"
        except Exception as e:  # network, HTTP, parse — all recorded
            rec["error"] = str(e)
        articles.append(rec)
    return articles


CLEAN_BASE_PROMPT = """Clean and format this text for audio listening. Your task:

1. EXTRACT only the main article/content body
2. REMOVE all of the following:
   - URLs, links, and email addresses
   - Asterisks (*), bullet point markers, markdown formatting
   - "Subscribe", "Click here", "Read more", "Share", "Follow us" and similar CTAs
   - Author bios, bylines, and "About the author" sections
   - "Related articles", "You might also like" sections
   - Advertisements and promotional content
   - Social media handles and hashtags
   - Navigation elements, headers/footers
   - Image captions and alt text descriptions
   - Any text that wouldn't make sense when read aloud

3. PRESERVE the original wording and structure of the actual content
4. FORMAT for natural speech:
   - Expand common abbreviations (e.g., "approx." → "approximately")
   - Keep paragraph breaks for natural pauses
   - Ensure sentences flow naturally when spoken"""

DEFAULT_CLEAN_MODEL = "gemini-2.5-flash"

# Long inputs are cleaned in chunks so the fast free rungs can take them: Groq
# skips anything over ~10k prompt tokens and Cloudflare's gpt-oss truncates at
# max_tokens on a 20k-token article (cleaning returns roughly its input length).
# ~6k tokens of text per chunk (~4 chars/token) leaves headroom for the prompt.
CLEAN_CHUNK_CHARS = int(os.environ.get("CLEAN_CHUNK_CHARS", 6000 * 4))
CLEAN_MAX_TOKENS_FLOOR = 4096
CLEAN_MAX_TOKENS_CAP = 8192

# ---------------------------------------------------------------------------
# Opt-in switches. Both default OFF so a fresh install (or a long-lived MCP
# server) never makes an LLM call — let alone a paid one — for cleaning.
#
#   DAB_LLM_CLEAN=1   clean via llm_fallback's free chain (Groq, Cloudflare,
#                     Mistral, Ollama Cloud, OpenRouter, local Ollama). Needs at
#                     least one provider key in .env; still $0.
#   ENABLE_GEMINI=1   on top of DAB_LLM_CLEAN=1, lets the chain try the PAID
#                     Gemini API first (needs GEMINI_API_KEY). This is the only
#                     way any code in this module can spend money.
#
# To re-enable Gemini for a shared / multi-user deployment: put both lines in
# the data-dir .env (and GEMINI_API_KEY=...), restart the GUI / MCP server, and
# confirm the api_usage_tracker budget (api_usage.json "limits") is non-zero.
# Nothing else needs to change — the Gemini code paths are intact below.
# ---------------------------------------------------------------------------
LLM_CLEAN_ENV = "DAB_LLM_CLEAN"


def llm_clean_enabled():
    """True only when the operator opted in to LLM-based cleaning.

    Read the same way as ENABLE_GEMINI (environment, then .env): the MCP server
    is launched with no env block, so .env is the only place to set it."""
    from api_usage_tracker import env_flag
    return env_flag(LLM_CLEAN_ENV)


def gemini_enabled():
    """True only when the operator opted in to the PAID Gemini API.

    Single source of truth is api_usage_tracker.gemini_enabled (environment,
    then .env) — the same check tracked_generate enforces on every call."""
    from api_usage_tracker import gemini_enabled as _tracker_flag
    return _tracker_flag()


def build_clean_prompt(text, instructions=""):
    """The Direct Audio / Reading List cleaning prompt (moved from gui_app._clean_single_article)."""
    if instructions:
        head = f"{CLEAN_BASE_PROMPT}\n\n5. ADDITIONAL USER PREFERENCES:\n{instructions}"
    else:
        head = CLEAN_BASE_PROMPT
    return f'{head}\n\nReturn ONLY the cleaned text, nothing else.\n\nTEXT TO CLEAN:\n"""\n{text}\n"""\n'


def _configure_gemini(api_key, model_name):
    """Return a configured google.generativeai model, or None.

    None when the SDK is missing, no key was given, or — the normal case —
    ENABLE_GEMINI is not set. Constructing the model object itself is free, but
    handing one to llm_fallback is what makes a paid call possible, so the gate
    sits here too (belt and braces with llm_fallback's own ENABLE_GEMINI check).
    """
    if not api_key or not gemini_enabled():
        return None
    try:
        import google.generativeai as genai
    except ImportError:
        return None
    genai.configure(api_key=api_key)
    return genai.GenerativeModel(model_name)


def gemini_model_or_none(api_key, model_name=DEFAULT_CLEAN_MODEL):
    """Public alias for callers outside this module (GUI, fetchers)."""
    return _configure_gemini(api_key, model_name)


def _clean_max_tokens(chunk):
    """Output budget for cleaning one chunk: cleaned text is about as long as its
    input, so size max_tokens to the chunk instead of the 4096 default."""
    est = len(chunk) // 4
    return max(CLEAN_MAX_TOKENS_FLOOR, min(CLEAN_MAX_TOKENS_CAP, int(est * 1.5)))


# ---------------------------------------------------------------------------
# Rule-based cleaner (the default). The output goes to a TTS engine, not a
# reader, so the bar is "sounds right when spoken": no URLs, no markdown
# glyphs, no nav/footer/cookie boilerplate, no mojibake, sane whitespace.
# ---------------------------------------------------------------------------
# Tag-shaped only ("<p>", "</div>", "<!-- x -->"), so "x < 5 and y > 3" survives.
_RE_TAG = re.compile(r"<(?:/?[A-Za-z]|!)[^>\n]{0,200}>")
_RE_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_RE_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_RE_HANDLE = re.compile(r"(?<![\w.])@\w{2,}")
_RE_HASHTAG = re.compile(r"(?<!\w)#(\w+)")
_RE_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_RE_MD_QUOTE = re.compile(r"^\s{0,3}>\s?", re.M)
_RE_MD_BULLET = re.compile(r"^\s*(?:[-*+•▪●◦‣]|\d{1,2}[.)])\s+", re.M)
_RE_MD_RULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$", re.M)
_RE_MD_EMPH = re.compile(r"(\*{1,3}|_{1,3}|~~)(?=\S)(.+?)(?<=\S)\1")
_RE_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_RE_CITATION = re.compile(r"\[\s*(?:\d{1,3}|[a-z]|citation needed|edit|image|photo|video|chart|audio)\s*\]", re.I)
# "[VIDEO]", "[+]", "[2024]" go; editorial "[the company]" / "[sic]" stay.
_RE_SHORT_BRACKET = re.compile(r"\[[^a-z\[\]\n]{0,40}\]")
_RE_MEDIA_PAREN = re.compile(
    r"\((?:photo|image|picture|illustration|credit|source|getty|reuters|ap photo|afp|screenshot|chart|graphic)[^)]{0,120}\)",
    re.I)
_RE_MULTI_PUNCT = re.compile(r"([!?])\1{1,}")
_RE_SPACE_BEFORE_PUNCT = re.compile(r"\s+([,.;:!?])")
_RE_SPACES = re.compile(r"[ \t    ]+")
_RE_BLANK_LINES = re.compile(r"\n{3,}")
_RE_RANGE_DASH = re.compile(r"(?<=\d)\s*[–‑]\s*(?=[$€£]?\d)")

# Whole-line boilerplate. Only SHORT lines (<= _BOILERPLATE_MAX chars AND
# <= _BOILERPLATE_MAX_WORDS words) are candidates, and a short line is the
# normal shape of a news sentence, so a bare keyword is never enough: "Bitcoin
# is trending higher." and "Apple promoted Ternus to CEO." are the payload.
# Two tiers:
#   _CHROME_PATTERNS  shapes no article sentence takes — a nav list, a line that
#                     OPENS with a call to action, a byline, a caption, a date
#                     stamp. Anchored, so a mention mid-sentence does not match.
#   _LABEL_PATTERNS   chrome vocabulary; drops a line only when it is a label:
#                     <= _LABEL_MAX_WORDS words and no sentence-ending punctuation
#                     ("Newsletter", "Cookie settings", "Privacy policy").
_BOILERPLATE_MAX = 140
_BOILERPLATE_MAX_WORDS = 12
_LABEL_MAX_WORDS = 4
_CHROME_PATTERNS = [
    # "Home | News | Tech" / "Share · Print · Email": a short list of short items
    r"^\s*(?:[\w&'’ -]{1,20}\s*[|·•›»/]\s*){1,8}[\w&'’ -]{1,20}\s*$",
    r"^\W*this (?:article|story|post|piece) (?:was |is )?(?:first |originally )?(?:published|appeared)\b",
    r"^\W*(?:subscribe|sign[\s-]?up|sign[\s-]?in|log[\s-]?in)\b(?:\s+(?:to|for|now|today|here|free|with)\b|\W*$)",
    r"^\W*click here\b", r"\bclick here\W*$",
    r"^\W*(?:read|learn|see|find out) more\b", r"\b(?:read|learn) more\W*$",
    r"^\W*continue reading\b", r"\bcontinue reading\W*$",
    r"^\W*share (?:this|on|via)\b", r"^\W*follow (?:us|me) (?:on|at)\b",
    r"\ball rights reserved\b", r"©|\(c\)\s*\d{4}", r"^\W*copyright\s+(?:\(c\)\s*)?\d{4}\b",
    r"\bskip to (?:main )?content\b", r"\baccept (?:all )?cookies\b", r"^\W*manage (?:cookies|preferences)\W*$",
    r"^\W*(?:we|this (?:web)?site) uses? cookies\b", r"^\W*cookies help\b",
    r"^\W*related (?:articles?|stories|posts|content|links?|reading)\b", r"^\W*you (?:might|may) also like\b",
    r"^\W*recommended for you\b", r"^\W*most (?:read|popular|viewed|shared)\W*$",
    r"^\W*trending(?: now| topics| stories)?\W*$", r"^\W*(?:sponsored|promoted)(?: content| post| by\b.*)?\W*$",
    r"^\W*(?:photo(?:graph)?|image|illustration|video|graphic|picture)s?\s*(?:by\b|credit\b|courtesy\b|via\b|:)",
    r"\bgetty images\W*$", r"^\W*(?:credit|source|via)s?\s*:",
    r"^\W*loading\W*$", r"^\W*please wait\b", r"\bopen in (?:the )?app\b", r"\b(?:download|get) (?:the|our) app\b",
    r"^\W*leave a (?:reply|comment)\b", r"^\s*comments?\s*(?:\(\d+\))?\s*$", r"^\W*view (?:all )?comments\b",
    r"\b\d+[\s-]*min(?:ute)?s?[\s-]+read\b", r"^\W*read(?:ing)? time\b",
    r"^\W*about the author\b", r"^\W*author bio\b", r"^\W*(?:additional )?(?:reporting|editing|writing) by\b",
    r"\bcontributed to this (?:report|article|story)\b",
    # Byline: "By" + capitalised names only. (?-i:) keeps the capital meaningful
    # under re.I, so "By Friday the market had recovered" is not a byline.
    r"^\s*by\s+(?-i:[A-Z])[\w.'’-]+(?:,?\s+(?:and\s+|&\s+)?(?-i:[A-Z])[\w.'’-]+){0,5}\s*$",
    r"^\s*(?:home|news|menu|search|share|print|email|tweet|pin|more|next|previous|back|close|play|pause|mute)\s*$",
    r"^\s*(?:facebook|twitter|x|linkedin|instagram|youtube|tiktok|reddit|whatsapp|telegram|threads|bluesky|mastodon)(?:\s*[|/,·•]\s*\w+)*\s*$",
    # Date stamp: "Updated 3 hours ago", "Published: Oct 1" — not "Updated guidance points to...".
    r"^\s*(?:updated|published|posted|last (?:modified|updated))\b[:\s]*(?:on\s+|at\s+)?"
    r"(?:\d|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?\s*\d|today|yesterday|just now|an? \w+ ago)",
    r"^\s*(?:tags?|topics?|categories|filed under)\s*:",
    r"^\s*(?:listen|watch|read)\s*(?:now|next|more|this)?\s*$",
    r"^\W*join (?:our|the) (?:community|discord|slack|mailing list|newsletter)\b",
    r"^\W*become a (?:member|supporter|subscriber)\b", r"^\W*support (?:our|independent) journalism\b",
    r"^\s*(?:ad|ads|advert)\s*$", r"^\s*(?:source|credit)s?\s*$",
]
_LABEL_PATTERNS = [
    r"\bsubscribe\b", r"\bsign[\s-]?(?:up|in)\b", r"\blog[\s-]?in\b", r"\bnewsletters?\b",
    r"\bcookies?\b", r"\bprivacy policy\b", r"\bterms (?:of|and) (?:service|use|conditions)\b",
    r"\badvertis(?:ement|ing)\b", r"\bfollow us\b",
]
_RE_CHROME = re.compile("|".join(f"(?:{p})" for p in _CHROME_PATTERNS), re.I)
_RE_LABEL = re.compile("|".join(f"(?:{p})" for p in _LABEL_PATTERNS), re.I)

# Spoken forms for abbreviations that TTS engines read as letters or trip on.
# Only unambiguous ones: "St." (street/saint) and "No." (number/no) are left alone.
_ABBREVIATIONS = [
    (r"\bapprox\.", "approximately"), (r"\be\.g\.,?", "for example,"), (r"\bi\.e\.,?", "that is,"),
    (r"\bvs\.?(?=\s)", "versus"), (r"\betc\.", "etcetera."), (r"\bDr\.(?=\s+[A-Z])", "Doctor"),
    (r"\bMr\.(?=\s+[A-Z])", "Mister"), (r"\bMrs\.(?=\s+[A-Z])", "Missus"), (r"\bMs\.(?=\s+[A-Z])", "Miz"),
    (r"\bJr\.", "Junior"), (r"\bSr\.", "Senior"), (r"\bProf\.(?=\s+[A-Z])", "Professor"),
    (r"\bGov\.(?=\s+[A-Z])", "Governor"), (r"\bSen\.(?=\s+[A-Z])", "Senator"), (r"\bRep\.(?=\s+[A-Z])", "Representative"),
    (r"\bGen\.(?=\s+[A-Z])", "General"), (r"\bCapt\.(?=\s+[A-Z])", "Captain"), (r"\bLt\.(?=\s+[A-Z])", "Lieutenant"),
    (r"\bFig\.(?=\s*\d)", "Figure"), (r"\bNo\.(?=\s*\d)", "Number"), (r"\bw/o\b", "without"), (r"\bw/(?=\w)", "with "),
    (r"\bYoY\b", "year over year"), (r"\bQoQ\b", "quarter over quarter"), (r"\bMoM\b", "month over month"),
    (r"\bUSD\b", "U S dollars"), (r"\bEUR\b", "euros"), (r"\bGBP\b", "pounds sterling"), (r"\bMXN\b", "Mexican pesos"),
    # Initialisms (AI, GDP, CEO, LLM...) are deliberately NOT spelled out: Kokoro's
    # lexicon already handles the common ones and a wrong expansion is worse than none.
]
_ABBREVIATIONS = [(re.compile(p), r) for p, r in _ABBREVIATIONS]

# Punctuation glyphs → plain ASCII the phonemizer handles predictably.
_GLYPHS = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"',
    "′": "'", "″": '"', "«": '"', "»": '"',
    "…": "...", "­": "", "​": "", "‌": "", "‍": "", "﻿": "", "⁠": "",
    "•": "", "▪": "", "●": "", "◦": "", "‣": "", "⁃": "",
    "→": " to ", "←": " from ", "×": " by ", "−": "-",
    "©": "", "®": "", "™": "",
})


def _fix_mojibake(text):
    """Undo UTF-8-read-as-Latin-1 damage ("â€™" for "'", "Ã©" for "é") when it is
    present. Done per line so one undecodable line cannot block the rest."""
    if "â€" not in text and "Ã" not in text and "Â" not in text:
        return text
    out = []
    for line in text.split("\n"):
        if "â€" in line or "Ã" in line or "Â" in line:
            for enc in ("cp1252", "latin-1"):  # cp1252 first: "€" (0x80) is not Latin-1
                try:
                    line = line.encode(enc).decode("utf-8")
                    break
                except (UnicodeEncodeError, UnicodeDecodeError):
                    continue
        out.append(line)
    return "\n".join(out)


def _is_boilerplate_line(line):
    if not re.search(r"[A-Za-zÀ-ɏ]", line):
        return True  # digits/punctuation only — a date stamp, a counter, a divider
    words = len(line.split())
    if len(line) > _BOILERPLATE_MAX or words > _BOILERPLATE_MAX_WORDS:
        return False  # sentence-length: content, even if it mentions "subscribe"
    if _RE_CHROME.search(line):
        return True
    is_sentence = line.rstrip("\"')]")[-1:] in ".?!"
    return words <= _LABEL_MAX_WORDS and not is_sentence and bool(_RE_LABEL.search(line))


def clean_text_rules(text, instructions=""):
    """Rule-based clean-for-listening. Zero cost, offline, deterministic.

    ``instructions`` (the profile's free-form article_instructions) are accepted
    for signature parity with the LLM path but cannot be honoured by regexes;
    they are ignored here.

    Steps, in order: entity/mojibake/unicode repair → strip HTML and markdown →
    drop URLs, emails, handles, media captions, citation markers → drop short
    boilerplate lines (subscribe/share/cookie/byline/nav) → dedupe adjacent
    lines → expand abbreviations → normalise punctuation and whitespace.
    Never raises; returns "" only for empty/whitespace input.
    """
    if not text or not text.strip():
        return ""
    t = html.unescape(text)
    t = _fix_mojibake(t)
    t = unicodedata.normalize("NFC", t).translate(_GLYPHS)
    t = t.replace("\r\n", "\n").replace("\r", "\n")

    # Structure glyphs that must go before line handling.
    t = _RE_TAG.sub(" ", t)
    t = _RE_MD_LINK.sub(r"\1", t)          # [text](url) → text, ![alt](src) → alt
    # "Read more at https://..." leaves a dangling "Read more at" once the URL goes.
    t = re.sub(r"\b(?:read|learn|see|find out) more (?:at|on|here|via)\s*:?\s*" + _RE_URL.pattern + r"[.,]?", " ", t, flags=re.I)
    t = _RE_URL.sub(" ", t)
    t = _RE_EMAIL.sub(" ", t)
    t = _RE_HANDLE.sub(" ", t)
    t = _RE_HASHTAG.sub(r"\1", t)
    t = _RE_MD_RULE.sub("", t)
    t = _RE_MD_HEADING.sub("", t)
    t = _RE_MD_QUOTE.sub("", t)
    t = _RE_MD_BULLET.sub("", t)
    t = _RE_MD_EMPH.sub(r"\2", t)
    t = _RE_MD_EMPH.sub(r"\2", t)          # nested ***bold italic***
    t = _RE_CITATION.sub("", t)
    t = _RE_SHORT_BRACKET.sub("", t)
    t = _RE_MEDIA_PAREN.sub("", t)
    t = t.replace("*", "").replace("`", "").replace("~", "")

    # Line pass: strip, drop boilerplate, drop exact repeats of the previous line.
    # "|" is still intact here so pipe-separated nav bars can be recognised.
    lines, prev = [], None
    for raw in t.split("\n"):
        line = _RE_SPACES.sub(" ", raw).strip(" -–—•·|:;,")
        line = line.strip()
        if not line:
            lines.append("")
            continue
        if _is_boilerplate_line(line):
            continue
        if prev is not None and line.lower() == prev.lower():
            continue
        lines.append(line)
        prev = line
    t = "\n".join(lines).replace("|", ", ")

    # Spoken forms.
    for rx, rep in _ABBREVIATIONS:
        t = rx.sub(rep, t)
    t = _RE_RANGE_DASH.sub(" to ", t)
    t = re.sub(r"\s*[—–]\s*", ", ", t)      # em/en dash as a spoken pause
    # Only the slashes that mean "or". A general rule turns 24/7, 10/01/2026,
    # km/h and TCP/IP into "24 or 7"; the engine reads those better untouched.
    t = re.sub(r"\band/or\b", "and or", t, flags=re.I)
    t = re.sub(r"\b(he|his|him)/(she|her|hers)\b", r"\1 or \2", t, flags=re.I)
    t = t.replace("&", " and ")
    t = _RE_MULTI_PUNCT.sub(r"\1", t)
    t = re.sub(r",\s*,+", ",", t)
    t = re.sub(r"\.{4,}", "...", t)
    t = re.sub(r'^[\s"\']*[,.;:]+\s*', "", t, flags=re.M)   # leading orphan punctuation
    t = _RE_SPACE_BEFORE_PUNCT.sub(r"\1", t)
    t = _RE_SPACES.sub(" ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = _RE_BLANK_LINES.sub("\n\n", t)
    return t.strip()


def clean_text(text, *, api_key="", instructions="", model_name=DEFAULT_CLEAN_MODEL, progress=None):
    """Clean text for listening. Never raises: on any failure the input is returned.

    Default: clean_text_rules() — no network, no key, no spend. ``api_key`` and
    ``model_name`` are accepted for compatibility and only matter when the
    operator has opted in to LLM cleaning with DAB_LLM_CLEAN=1 (and, for the
    paid Gemini rung, ENABLE_GEMINI=1 as well).
    """
    if not llm_clean_enabled():
        _say(progress, "[2/5] Cleaning text (rule-based, no LLM)...")
        try:
            cleaned = clean_text_rules(text, instructions)
        except Exception as e:  # noqa: BLE001 — a regex edge case must not fail the job
            _say(progress, f"[2/5] Rule-based cleaning failed ({e}) — using raw text.")
            return text
        return cleaned if cleaned.strip() else text
    return _clean_text_llm(text, api_key=api_key, instructions=instructions,
                           model_name=model_name, progress=progress)


def _clean_text_llm(text, *, api_key, instructions, model_name, progress):
    """OPT-IN (DAB_LLM_CLEAN=1): clean via llm_fallback's provider chain.

    Inputs longer than CLEAN_CHUNK_CHARS are split on paragraph boundaries,
    cleaned chunk by chunk and rejoined; a chunk every provider fails on is kept
    raw rather than dropped, so the listener never loses a section. Gemini is
    only handed to the chain when ENABLE_GEMINI=1 (see _configure_gemini)."""
    try:
        model = _configure_gemini(api_key, model_name)
        if api_key and model is None and not gemini_enabled():
            _say(progress, "[2/5] Gemini key present but ENABLE_GEMINI not set — free chain only.")
        chunks = split_text(text, CLEAN_CHUNK_CHARS)
        if len(chunks) > 1:
            _say(progress, f"[2/5] Long text ({len(text):,} chars) — cleaning in {len(chunks)} chunks...")
        out, failed = [], 0
        for i, chunk in enumerate(chunks, 1):
            cleaned = generate_with_fallback(build_clean_prompt(chunk, instructions),
                                             gemini_model=model, caller="audio_jobs.clean_text",
                                             max_tokens=_clean_max_tokens(chunk))
            if cleaned and cleaned.strip():
                out.append(cleaned.strip())
            else:
                failed += 1
                out.append(chunk.strip())
                if len(chunks) > 1:
                    _say(progress, f"[2/5] Chunk {i}/{len(chunks)}: all LLM providers failed — keeping raw.")
        if failed == len(chunks):
            _say(progress, "[2/5] All LLM providers failed — using raw text.")
            return text
        return "\n\n".join(out)
    except Exception as e:
        _say(progress, f"[2/5] Cleaning failed ({e}) — using raw text.")
        return text


def combine_articles(articles):
    """Join cleaned articles with spoken separators, skipping ones with no content."""
    parts = []
    kept = [a for a in articles if a.get("cleaned") or a.get("content")]
    for i, a in enumerate(kept):
        body = a.get("cleaned") or a["content"]
        if i > 0:
            parts.append("\n\nNext article.\n\n")
        parts.append(f"{_clean_title_for_audio(a['title'])}.\n\n")
        parts.append(body)
    return "".join(parts)


def load_article_instructions(data_dir=None):
    """Active profile's article_instructions from instruction_profiles.json, comments stripped."""
    data_dir = data_dir or get_data_directory()
    path = os.path.join(data_dir, "instruction_profiles.json")
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return ""
    active = data.get("active_profile", "Default")
    instructions = data.get("profiles", {}).get(active, {}).get("article_instructions", "") or ""
    lines = [ln for ln in instructions.split("\n") if ln.strip() and not ln.strip().startswith("#")]
    return "\n".join(lines).strip()


def load_gemini_api_key(data_dir=None):
    """.env in the data dir first (FileManager), then GEMINI_API_KEY env var."""
    data_dir = data_dir or get_data_directory()
    key = FileManager(base_dir=data_dir).load_api_key()
    return key or os.environ.get("GEMINI_API_KEY", "")


def load_drive_folder_id(data_dir=None):
    """settings.json['drive_folder_id'] — the folder the daily briefing uploads into.

    Missing file, missing key, or malformed JSON all resolve to "" rather than
    raising, so callers can treat "" as "not configured".
    """
    data_dir = data_dir or get_data_directory()
    path = os.path.join(data_dir, "settings.json")
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return ""
    return data.get("drive_folder_id", "") or ""


def upload_outputs_to_drive(paths, folder, *, data_dir=None, progress=None):
    """Upload MCP-rendered files (MP3 + TXT) to the app's Drive folder.

    Mirrors scheduler._pipeline_drive_upload's guard order (reauth -> signed-in
    -> per-file upload) but is generic over a list of paths. Never raises —
    every failure mode (reauth needed, not signed in, no folder, a per-file
    error, or an unexpected exception) is reported in the returned dict so a
    Drive problem never fails the enclosing render job.
    """
    data_dir = data_dir or get_data_directory()
    folder = folder or load_drive_folder_id(data_dir)
    if not folder:
        return {"status": "error", "error": "no Drive folder configured",
                "folder_id": None, "files": []}
    _say(progress, "[6/6] Uploading to Drive...")
    try:
        import drive_manager
        if drive_manager.is_reauth_needed():
            error = "Drive token expired — re-authenticate in Settings"
            _say(progress, f"Drive upload failed: {error}")
            return {"status": "error", "error": error, "folder_id": None, "files": []}
        if not drive_manager.is_signed_in():
            error = "Drive not signed in"
            _say(progress, f"Drive upload failed: {error}")
            return {"status": "error", "error": error, "folder_id": None, "files": []}
        folder_id = drive_manager.extract_folder_id_from_url(folder)
        files = []
        for path in paths:
            r = drive_manager.upload_file(path, folder_id)
            files.append({"path": path, "name": r.get("name"), "status": r.get("status"),
                         "id": r.get("id"), "reason": r.get("reason")})
        ok = all(f["status"] in ("uploaded", "skipped") for f in files)
        error = None if ok else next((f["reason"] for f in files if f["status"] not in ("uploaded", "skipped")), "upload failed")
        status = "uploaded" if ok else "error"
        _say(progress, f"Drive upload {'done' if ok else 'failed: ' + str(error)}")
        return {"status": status, "folder_id": folder_id, "files": files, "error": error}
    except Exception as e:  # noqa: BLE001 — a Drive failure must not fail the render job
        _say(progress, f"Drive upload failed: {e}")
        return {"status": "error", "error": str(e), "folder_id": None, "files": []}


_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TTS_TIMEOUT = 3600
# Measured: 8,746 chars rendered in 117s including model load (~0.0134 s/char).
# Use ~2x that rate as headroom, plus the 1h floor for model-load overhead on
# short texts. A 787,158-char reading list (~3h of Kokoro) was previously
# killed at the flat 3600s timeout.
TTS_SECONDS_PER_CHAR = 0.03


def tts_timeout_for(chars: int) -> int:
    """Subprocess timeout (seconds) that scales with text length.

    Never less than TTS_TIMEOUT (the 1h floor); grows linearly with chars
    beyond that so long reading-list renders aren't killed mid-synthesis.
    """
    return max(TTS_TIMEOUT, int(chars * TTS_SECONDS_PER_CHAR) + TTS_TIMEOUT)


def run_tts(script, args, *, cwd, log_path, timeout=None):
    """Run make_audio_quality.py / make_audio_fast.py; return its exit code.

    Frozen: import and call main() in-process with patched argv (PyInstaller has
    no separate interpreter). Dev: subprocess with the current interpreter.
    Both append stdout/stderr to log_path. Moved from gui_app step 5.
    """
    if getattr(sys, "frozen", False):
        old_argv, old_cwd = sys.argv, os.getcwd()
        out, err = io.StringIO(), io.StringIO()
        sys.argv = [script] + list(args)
        os.chdir(cwd)
        try:
            mod = importlib.import_module(script[:-3])
            importlib.reload(mod)
            with redirect_stdout(out), redirect_stderr(err):
                mod.main()
            code = 0
        except SystemExit as e:
            code = e.code if e.code else 0
        except Exception as e:  # noqa: BLE001 — recorded, surfaced by return code
            code = 1
            err.write(f"{e!r}\n")
        finally:
            sys.argv = old_argv
            os.chdir(old_cwd)
        stdout_text, stderr_text = out.getvalue(), err.getvalue()
    else:
        cmd = [sys.executable, os.path.join(_SCRIPT_DIR, script)] + list(args)
        result = subprocess.run(cmd, capture_output=True, text=True, cwd=_SCRIPT_DIR, timeout=timeout or TTS_TIMEOUT)
        code, stdout_text, stderr_text = result.returncode, result.stdout, result.stderr
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] {script} {' '.join(args)}\n")
        log.write(f"TTS stdout:\n{stdout_text}\nTTS stderr:\n{stderr_text}\nReturn code: {code}\n")
    return code


def _validate(text, voice, quality):
    if not text or not text.strip():
        raise ValueError("text is empty")
    if voice not in KOKORO_VOICES:
        raise ValueError(f"unknown voice {voice!r}; choose one of {KOKORO_VOICES}")
    if quality not in QUALITIES:
        raise ValueError(f"unknown quality {quality!r}; choose one of {QUALITIES}")


def _basename_for(text, title, now=None):
    if title and title.strip():
        slug = re.sub(r'[^a-z0-9]+', '-', title.lower().strip()).strip('-')[:60]
        return f"{_date_str(now)}_{slug or 'audio'}"
    # Reuse generate_audio_filename's slug logic for untitled text, then drop
    # the ".x" placeholder extension it appends — the caller decides format/extension.
    return generate_audio_filename(text, "x", now=now)[:-2]  # strip ".x"


def text_to_audio(text, *, title=None, voice=DEFAULT_VOICE, quality="quality",
                  output_dir, progress=None, basename=None):
    """Synthesize text to a file in output_dir. Returns the absolute output path.

    The text is saved next to the audio as <basename>.txt (what the reading-list
    dialog does today) so a failed render can be re-run without re-fetching.
    """
    _validate(text, voice, quality)
    os.makedirs(output_dir, exist_ok=True)
    base = basename or _basename_for(text, title)
    text_path = os.path.join(output_dir, f"{base}.txt")
    with open(text_path, "w", encoding="utf-8") as f:
        f.write(text)
    log_path = os.path.join(output_dir, "audio_jobs.log")

    if quality == "fast":
        script = "make_audio_fast.py"
        out_path = os.path.join(output_dir, f"{base}.mp3")
        args = ["--input", text_path, "--output", out_path]
    else:
        script = "make_audio_quality.py"
        use_mp3 = check_ffmpeg()
        out_path = os.path.join(output_dir, f"{base}.{'mp3' if use_mp3 else 'wav'}")
        args = ["--input", text_path, "--voice", voice,
                "--output", os.path.join(output_dir, f"{base}.wav"),
                "--format", "mp3" if use_mp3 else "wav", "--bitrate", "128k"]

    est = len(text.split('. '))
    _say(progress, f"[5/5] Generating audio (~{est} sentences, may take a few minutes)...")
    # Run from the data dir, not output_dir: in frozen builds run_tts chdir()s, and
    # make_audio_quality resolves the Kokoro model/voices files relative to cwd.
    code = run_tts(script, args, cwd=get_data_directory(), log_path=log_path,
                    timeout=tts_timeout_for(len(text)))
    wav_fallback = os.path.join(output_dir, f"{base}.wav")
    if code == 0 and os.path.exists(out_path):
        return os.path.abspath(out_path)
    if code == 0 and os.path.exists(wav_fallback):
        return os.path.abspath(wav_fallback)
    raise RuntimeError(f"TTS failed (exit {code}); see {log_path}")


def urls_to_audio(urls, *, title=None, voice=DEFAULT_VOICE, quality="quality",
                  api_key="", instructions="", model_name=DEFAULT_CLEAN_MODEL,
                  output_dir, progress=None, cancel=None):
    """fetch → clean → combine → text_to_audio. Returns dict(output_path, text_path, articles, skipped)."""
    _validate("x", voice, quality)
    articles = fetch_articles(urls, progress=progress, cancel=cancel)
    good = [a for a in articles if a["content"]]
    if not good:
        raise RuntimeError("No article content could be fetched. Check URLs.")
    _check_cancel(cancel)
    for i, a in enumerate(good):
        _check_cancel(cancel)
        _say(progress, f"[2/5] Cleaning article {i + 1}/{len(good)}...")
        a["cleaned"] = clean_text(a["content"], api_key=api_key, instructions=instructions,
                                  model_name=model_name, progress=progress)
    _say(progress, "[3/5] Combining articles...")
    combined = combine_articles(good)
    _check_cancel(cancel)
    base = _basename_for(combined, title) if title else reading_list_basename([a["title"] for a in good])
    _say(progress, "[4/5] Saving text...")
    out = text_to_audio(combined, voice=voice, quality=quality, output_dir=output_dir,
                        progress=progress, basename=base)
    return {"output_path": out, "text_path": os.path.join(output_dir, f"{base}.txt"),
            "articles": articles, "skipped": len(articles) - len(good)}
