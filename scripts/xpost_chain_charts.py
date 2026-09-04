"""Charts for the "seven rungs for a $2 problem" X thread. Read-only over logs.

Sources (all local files, no network):
  - scheduler_daemon.log + scheduler_daemon.log.20260802-restart.gz  (Daily Audio Briefing app support)
  - daily_audio_briefing/mcp_server.log                               (post-repair window)
  - daily_audio_briefing/api_usage.json                               (paid-era cost history)
  - ~/.local/share/local-llm/usage.jsonl                              (local floor tokens + latency)

Usage: python3 scripts/xpost_chain_charts.py [--out DIR]
"""
import argparse
import datetime as dt
import gzip
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.ticker
import matplotlib.pyplot as plt
from matplotlib import animation
from matplotlib.patches import Patch

APP = Path.home() / "Library/Application Support/Daily Audio Briefing"
REPO = Path(__file__).resolve().parents[1]
LOG_A = APP / "scheduler_daemon.log.20260802-restart.gz"
LOG_B = APP / "scheduler_daemon.log"
LOG_C = REPO / "daily_audio_briefing/mcp_server.log"
API_USAGE = REPO / "daily_audio_briefing/api_usage.json"
LOCAL_USAGE = Path.home() / ".local/share/local-llm/usage.jsonl"

# ---- palette: dataviz reference palette, slots 1-5 in fixed order, validated adjacent ----
SURF, INK, INK2, MUTED, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#8a8985", "#e6e5e1"
COL = {"cerebras": "#2a78d6", "cloudflare": "#eb6834", "groq": "#1baf7a",
       "local": "#eda100", "openrouter": "#e87ba4"}
DROP = "#c9c8c3"
ORDER = ["cerebras", "cloudflare", "groq", "openrouter", "local"]
LABEL = {"cerebras": "Cerebras", "cloudflare": "Cloudflare", "groq": "Groq",
         "openrouter": "OpenRouter", "local": "local 20B (my Mac)", "dropped": "dropped, every rung failed"}
CEREBRAS_DEATH = dt.date(2026, 8, 18)
NOTICED = dt.date(2026, 9, 3)

plt.rcParams.update({
    "font.family": "sans-serif", "font.sans-serif": ["Helvetica Neue", "Helvetica", "Arial"],
    "figure.facecolor": SURF, "axes.facecolor": SURF, "axes.edgecolor": GRID,
    "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 1, "grid.linestyle": "-",
    "axes.titlecolor": INK, "axes.titlesize": 15, "axes.titleweight": "bold",
    "axes.titlelocation": "left", "axes.titlepad": 14,
})

TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})")
START_RE = re.compile(r"Gemini (?:skipped|rate/budget limited) for")
OK_RE = re.compile(r"\] (?:(?:INFO dab\.llm_fallback: )?)?(\w+)(?: \([^)]*\))? succeeded for")
OK_RE2 = re.compile(r"(?:\[LLM Fallback\]|llm_fallback:) (\w+)(?: \([^)]*\))? succeeded for")
HTTP_RE = re.compile(r"(?:\[LLM Fallback\]|llm_fallback:) (\w+) HTTP (\d{3})")
FAIL_RE = re.compile(r"ALL PROVIDERS FAILED")


def parse_log(path):
    """Yield (date, answered_by | 'dropped') per attempt, plus per-day HTTP-code counts.
    Fallback lines in scheduler_daemon.log carry no timestamp: the last timestamped line's date is used."""
    opener = gzip.open if str(path).endswith(".gz") else open
    attempts, codes = [], []           # (date, provider) / (date, provider, code)
    day = None
    with opener(path, "rt", errors="replace") as f:
        for line in f:
            m = TS_RE.match(line)
            if m:
                day = dt.date.fromisoformat(m.group(1))
            if "LLM Fallback" not in line and "llm_fallback" not in line:
                continue
            if day is None:
                continue
            m = OK_RE2.search(line)
            if m:
                p = m.group(1).lower()
                attempts.append((day, "local" if p == "local" else p))
                continue
            if FAIL_RE.search(line):
                attempts.append((day, "dropped"))
                continue
            m = HTTP_RE.search(line)
            if m:
                codes.append((day, m.group(1).lower(), int(m.group(2))))
    return attempts, codes


def load_all():
    attempts, codes = [], []
    for p in (LOG_A, LOG_B, LOG_C):
        a, c = parse_log(p)
        attempts += a; codes += c
    return attempts, codes


def foot(fig, text):
    fig.text(0.01, 0.012, text, fontsize=9, color=MUTED, ha="left", va="bottom")


# ---------------- 1. hero: who answered, per day ----------------
def daily_table(attempts):
    days = sorted({d for d, _ in attempts})
    d0, d1 = days[0], days[-1]
    allday = [d0 + dt.timedelta(days=i) for i in range((d1 - d0).days + 1)]
    tab = {d: Counter() for d in allday}
    for d, p in attempts:
        tab[d][p] += 1
    return allday, tab


def draw_hero(ax, allday, tab, upto, final):
    ax.clear()
    xs = list(range(len(allday)))
    bottoms = [0] * len(allday)
    keys = ORDER + ["dropped"]
    for k in keys:
        vals = [tab[d][k] if i < upto else 0 for i, d in enumerate(allday)]
        ax.bar(xs, vals, bottom=bottoms, width=0.9, color=COL.get(k, DROP), lw=0,
               hatch="////" if k == "dropped" else None, edgecolor=SURF if k == "dropped" else None)
        bottoms = [b + v for b, v in zip(bottoms, vals)]
    ax.set_xlim(-0.6, len(allday) - 0.4); ax.set_ylim(0, 44)
    ticks = [i for i, d in enumerate(allday) if d.day == 1]
    ax.set_xticks(ticks); ax.set_xticklabels([allday[i].strftime("%b %Y") for i in ticks])
    ax.set_ylabel("summaries per day, by the rung that answered")
    ax.set_title("A $0 LLM chain, three months of logs: who actually did the work")
    ax.legend(handles=[Patch(color=COL[k], label=LABEL[k]) for k in ORDER] +
              [Patch(facecolor=DROP, hatch="////", edgecolor=SURF, label=LABEL["dropped"])],
              loc="upper left", frameon=False, fontsize=10, ncol=2)
    cur = allday[min(upto, len(allday)) - 1]
    ax.text(0.99, 0.97, cur.strftime("%-d %b %Y"), transform=ax.transAxes, ha="right", va="top",
            fontsize=12, color=INK2)
    if cur >= CEREBRAS_DEATH:
        i = (CEREBRAS_DEATH - allday[0]).days
        ax.axvline(i - 0.5, color=INK, lw=1)
        ax.annotate("18 Aug: Cerebras starts returning 402", (i - 0.5, 26.5), xytext=(-6, 0),
                    textcoords="offset points", ha="right", va="top", fontsize=10, color=INK)
    if final:
        tot = Counter()
        for d in allday:
            tot.update(tab[d])
        n = sum(tot.values())
        lines = [f"{n} attempts, {allday[0].strftime('%-d %b')} to {allday[-1].strftime('%-d %b')}"]
        lines += [f"{LABEL[k]}: {tot[k]}" for k in ORDER if tot[k]]
        lines += [f"dropped: {tot['dropped']}", "Mistral, Ollama Cloud, SambaNova: 0 (no key in the live .env)"]
        ax.text(0.99, 0.93, "\n".join(lines), transform=ax.transAxes, ha="right", va="top",
                fontsize=10.5, color=INK, linespacing=1.45)
    return


def chart_hero(attempts, out):
    allday, tab = daily_table(attempts)
    fig, ax = plt.subplots(figsize=(12.8, 7.2), dpi=100)
    fig.subplots_adjust(left=0.07, right=0.98, top=0.88, bottom=0.14)
    foot(fig, "Source: the briefing scheduler logs + mcp_server.log, one bar segment per summarization attempt. "
              "Gaps = no log survived (25 May to 7 Jun, 31 Jul to 1 Aug) or the laptop slept.")
    n = len(allday)
    frames = list(range(1, n + 1)) + [n] * 30
    def update(i):
        draw_hero(ax, allday, tab, frames[i], final=(i >= n))
    anim = animation.FuncAnimation(fig, update, frames=len(frames), interval=80)
    gif = out / "01_who_answered_per_day.gif"
    anim.save(gif, writer=animation.PillowWriter(fps=12))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(gif), "-movflags", "faststart",
                    "-pix_fmt", "yuv420p", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                    str(out / "01_who_answered_per_day.mp4")], check=True)
    draw_hero(ax, allday, tab, n, final=True)
    fig.savefig(out / "01_who_answered_per_day.png", dpi=150); plt.close(fig)
    tot = Counter()
    for d in allday:
        tot.update(tab[d])
    return allday, tot


# ---------------- 2. what the paid version cost ----------------
def chart_cost(out, last_day):
    d = json.load(open(API_USAGE))
    hist = d["history"]
    days = [dt.date.fromisoformat(h["date"]) for h in hist]
    cost = [h["cost_estimate"] for h in hist]
    total = sum(cost); calls = sum(h["calls"] for h in hist)
    # extend flat zero to the last chain day so the axis covers the free era
    d0, d1 = days[0], last_day
    allday = [d0 + dt.timedelta(days=i) for i in range((d1 - d0).days + 1)]
    byday = dict(zip(days, cost))
    ys = [byday.get(x, 0.0) for x in allday]
    cum = []; s = 0
    for y in ys:
        s += y; cum.append(s)
    fig, ax = plt.subplots(figsize=(12.8, 5.6), dpi=150)
    fig.subplots_adjust(left=0.08, right=0.97, top=0.82, bottom=0.16)
    xs = range(len(allday))
    ax.bar(xs, ys, width=1.0, color=COL["cerebras"], lw=0)
    ax.set_ylabel("Gemini spend per day, USD")
    ax.set_xlim(-0.5, len(allday) - 0.5); ax.set_ylim(0, 0.18)
    ticks = [i for i, x in enumerate(allday) if x.day == 1]
    ax.set_xticks(ticks); ax.set_xticklabels([allday[i].strftime("%b") for i in ticks])
    ax.set_title("What the paid version cost, in total")
    ax.text(0.99, 0.95, f"${total:.2f}", transform=ax.transAxes, ha="right", va="top",
            fontsize=48, fontweight="bold", color=INK)
    ax.text(0.99, 0.60, f"{calls} Gemini Flash calls, {days[0].strftime('%-d %b')} to 24 May\n"
            f"worst day: \\$0.15\nfrom 25 May: \\$0.00, every day, monthly cap set to \\$0",
            transform=ax.transAxes, ha="right", va="top", fontsize=11, color=INK2, linespacing=1.5)
    i = (dt.date(2026, 5, 25) - d0).days
    ax.axvline(i - 0.5, color=INK, lw=1)
    ax.annotate("free chain takes over", (i - 0.5, 0.17), xytext=(6, 0), textcoords="offset points",
                ha="left", va="top", fontsize=10, color=INK)
    foot(fig, "Source: daily_audio_briefing/api_usage.json history (68 daily rows, Mar 26 to Jun 12; "
              "every row after 25 May is \\$0.00). Axis extended to the last chain day at \\$0.")
    fig.savefig(out / "02_what_paid_cost.png"); plt.close(fig)
    return total, calls


# ---------------- 3. the rungs ----------------
def chart_rungs(tot, codes, out):
    c402 = sum(1 for _, p, c in codes if p == "cerebras" and c == 402)
    rungs = [  # (name, successes, note, state)
        ("Cerebras", tot["cerebras"], f"dead from 18 Aug; {c402} calls got a 402 before the fix", "dead"),
        ("Cloudflare", tot["cloudflare"], "carried the chain after 18 Aug; daily quota 10,000 neurons", "fired"),
        ("Groq", tot["groq"], "8k tokens/min cap; skipped on long transcripts", "fired"),
        ("OpenRouter", tot["openrouter"], "no key in the live .env until 3 Sep; first success 4 Sep", "fired"),
        ("Mistral", 0, "never fired: no key in the live .env", "never"),
        ("Ollama Cloud", 0, "never fired: no key in the live .env", "never"),
        ("SambaNova", 0, "never fired; free tier retired June, removed 3 Sep", "never"),
        ("local 20B on my Mac", tot["local"], "the floor; 140 to 300 s per briefing summary", "fired"),
    ]
    fig, ax = plt.subplots(figsize=(12.8, 6.4), dpi=150)
    fig.subplots_adjust(left=0.2, right=0.97, top=0.85, bottom=0.14)
    ax.grid(False); ax.xaxis.grid(True)
    ys = list(range(len(rungs)))[::-1]
    for y, (name, n, note, state) in zip(ys, rungs):
        col = {"dead": COL["cerebras"], "fired": COL["cloudflare"], "never": DROP}[state]
        key = name.split()[0].lower()
        col = COL.get(key, col) if state != "never" else DROP
        ax.barh(y, max(n, 0), height=0.22, color=col, lw=0)
        ax.text(max(n, 0) + 8, y + 0.02, f"{n}" if n else "0", va="center", fontsize=12, color=INK)
        ax.text(max(n, 0) + 60 if n else 60, y + 0.02, note, va="center", fontsize=10, color=INK2)
    ax.set_yticks(ys); ax.set_yticklabels([r[0] for r in rungs], fontsize=12)
    ax.set_xlim(0, 1050)
    ax.set_xlabel("summaries answered, 8 Jun to 4 Sep")
    ax.set_title("Seven rungs plus a floor. Three never fired, one fired once.")
    foot(fig, "Chain order as of 3 Jun 2026. Gaps in the logs mean these undercount; the zeros are exact.")
    fig.savefig(out / "03_the_rungs.png"); plt.close(fig)
    return c402


# ---------------- 4. dead hops ----------------
def chart_dead_hops(codes, out):
    pts = sorted(d for d, p, c in codes if p == "cerebras" and c == 402)
    if not pts:
        return 0
    d0, d1 = CEREBRAS_DEATH, max(pts[-1], NOTICED)
    allday = [d0 + dt.timedelta(days=i) for i in range((d1 - d0).days + 1)]
    cnt = Counter(pts); cum = []; s = 0
    for d in allday:
        s += cnt[d]; cum.append(s)
    fig, ax = plt.subplots(figsize=(12.8, 5.6), dpi=150)
    fig.subplots_adjust(left=0.08, right=0.97, top=0.82, bottom=0.16)
    xs = range(len(allday))
    ax.step(xs, cum, where="post", color=COL["cerebras"], lw=2)
    ax.plot(len(allday) - 1, cum[-1], "o", ms=8, color=COL["cerebras"], mec=SURF, mew=2)
    ax.annotate(f"{cum[-1]} calls answered with 402", (len(allday) - 1, cum[-1]), xytext=(-8, 8),
                textcoords="offset points", ha="right", fontsize=12, color=INK)
    i = (NOTICED - d0).days
    ax.axvline(i, color=INK, lw=1)
    ax.annotate("3 Sep: noticed", (i, cum[-1] * 0.5), xytext=(-6, 0), textcoords="offset points",
                ha="right", fontsize=10, color=INK)
    ax.set_xticks([i for i, d in enumerate(allday) if d.day in (18, 25, 1, 8, 15, 22, 29)])
    ax.set_xticklabels([allday[i].strftime("%-d %b") for i in ax.get_xticks()])
    ax.set_ylim(0, cum[-1] * 1.12)
    ax.set_ylabel("cumulative dead calls to Cerebras")
    ax.set_title("What a dead rung costs when the fallback swallows the error")
    foot(fig, "Every call from 18 Aug: HTTP 402 'Payment required'. The chain moved on each time, so nothing "
              "looked broken. The next rung answered; the log filled up.")
    fig.savefig(out / "04_dead_hops.png"); plt.close(fig)
    return cum[-1]


# ---------------- 5. latency ----------------
def chart_latency(out):
    # local floor: 520 wrapper calls with elapsed_s
    loc = [json.loads(l) for l in open(LOCAL_USAGE) if l.strip()]
    loc_s = [r["elapsed_s"] for r in loc if r.get("elapsed_s")]
    # remote: deltas between consecutive fallback lines in mcp_server.log (timestamped)
    prev = None; samples = defaultdict(list)
    ts_re = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3}) INFO dab\.llm_fallback: (.*)")
    for line in open(LOG_C, errors="replace"):
        m = ts_re.match(line)
        if not m:
            continue
        t = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S") + dt.timedelta(milliseconds=int(m.group(2)))
        msg = m.group(3)
        if prev is not None:
            mm = re.match(r"(\w+) (?:\([^)]*\) returned|HTTP|error)", msg)
            if mm and "succeeded" not in msg:
                samples[mm.group(1).lower()].append((t - prev).total_seconds())
        prev = t
    rows = [("Cerebras (rejecting with 402)", samples.get("cerebras", [])),
            ("Groq", samples.get("groq", [])), ("OpenRouter", samples.get("openrouter", [])),
            ("Cloudflare", samples.get("cloudflare", [])),
            ("local 20B on my Mac (wrapper, 520 calls)", loc_s)]
    rows = [(n, v) for n, v in rows if v]
    fig, ax = plt.subplots(figsize=(12.8, 5.2), dpi=150)
    fig.subplots_adjust(left=0.3, right=0.97, top=0.84, bottom=0.16)
    ax.grid(False); ax.xaxis.grid(True)
    ys = list(range(len(rows)))[::-1]
    keymap = {"Cerebras": "cerebras", "Groq": "groq", "OpenRouter": "openrouter", "Cloudflare": "cloudflare", "local": "local"}
    for y, (name, v) in zip(ys, rows):
        col = COL[keymap[name.split()[0]]]
        lo, hi, med = min(v), max(v), median(v)
        ax.plot([lo, hi], [y, y], color=col, lw=2, solid_capstyle="round", alpha=0.5)
        ax.plot(med, y, "o", ms=9, color=col, mec=SURF, mew=2)
        ax.text(hi + 4, y, f"median {med:.1f} s   n={len(v)}", va="center", fontsize=10.5, color=INK)
    ax.set_yticks(ys); ax.set_yticklabels([r[0] for r in rows], fontsize=11)
    ax.set_xscale("log"); ax.set_xlim(0.1, 2000)
    ax.set_xticks([0.1, 1, 10, 60, 300, 1000]); ax.set_xticklabels(["0.1 s", "1 s", "10 s", "1 min", "5 min", "17 min"])
    ax.xaxis.set_minor_locator(matplotlib.ticker.NullLocator())
    ax.set_xlabel("seconds per call, log scale (line = min to max, dot = median)")
    ax.set_title("How long each rung takes to answer, or to refuse")
    foot(fig, "Remote rungs: gaps between consecutive fallback log lines, 3 to 4 Sep only, small n. "
              "Local: elapsed_s from the local-llm wrapper, 29 May to 3 Sep.")
    fig.savefig(out / "05_latency.png"); plt.close(fig)
    return {n: (len(v), round(median(v), 1)) for n, v in rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path.home() / "pontus/vault/assets/free-llm-chain"))
    out = Path(ap.parse_args().out); out.mkdir(parents=True, exist_ok=True)
    attempts, codes = load_all()
    allday, tot = chart_hero(attempts, out)
    print("hero:", allday[0], "->", allday[-1], dict(tot), "attempts", sum(tot.values()))
    print("cost:", chart_cost(out, allday[-1]))
    print("rungs c402:", chart_rungs(tot, codes, out))
    print("dead hops:", chart_dead_hops(codes, out))
    print("latency:", chart_latency(out))
    byday = Counter(d for d, p in attempts if p == "dropped")
    print("worst drop days:", byday.most_common(3))


if __name__ == "__main__":
    main()
