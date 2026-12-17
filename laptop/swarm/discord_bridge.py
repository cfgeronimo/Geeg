"""Geeg on cfg's Discord server (cfg, Dec 16 2026): a live laptop panel, a log channel per device, Geeg's docs, batch
reports and development news, and steering from Discord. Standard library only.

It runs on the laptop next to the laptop app and only talks OUT: it reads the app's own API on 127.0.0.1:8770 with the
app token (C:\\Geeg\\laptop.json) and the crash trace files, and it calls Discord's REST API with a bot token. Nothing
listens for Discord, so the home network stays closed.

    C:\\Geeg\\discord.json         {"bot_token": "...", "guild_id": "...", "owner_ids": ["<cfg's Discord user id>"],
                                    "private": true, "show_n30_text": false}       (the token is never printed or posted)
                                   Only the token is needed: the owner is the bot application's owner, the server the
                                   only one the bot is in. discord.json.txt or plain text with the token also works.
    C:\\Geeg\\discord_state.json   channel ids, panel message ids, how far each log was posted
    C:\\Geeg\\discord\\outbox\\     drop a .md file here to post it: report-*.md -> #batch-reports (as a report card),
                                    dev-*.md -> #geeg-dev, anything else -> #geeg-docs; posted files move to sent\\

    pythonw discord_bridge.py run      the loop: panel every 15 s, logs every 10 s, steering every 3 s
    python  discord_bridge.py setup    make the GEEG category and its channels (only adds; never edits other channels)
    python  discord_bridge.py docs     post or refresh docs/discord/*.md in #geeg-docs
    python  discord_bridge.py post <file.md> [channel]

Channels (one category, private to cfg and the bot unless "private": false):
    #geeg-status      two messages edited in place: the laptop's health and the device board
    #laptop-console   the laptop's event log as it happens (requests, the model starting and finishing, locks, starts, stops)
    #device-n30       what the N30 asked the laptop, where it went, how long, ok or not (the request text is hidden)
    #device-l1, #device-p1 .. #device-p8   each device's task log and its test-farm and eval lines
    #batch-reports    test batch reports as cards      #geeg-dev   PRs and commits      #geeg-docs   the docs
    #steer            cfg's commands (only cfg's account is obeyed; see HELP)

Privacy: every line is cut, has keys, tokens, emails, phone numbers, home paths and home addresses taken out, and
anything that still looks personal (screen.looks_personal) is replaced by a note. Mentions never ping anyone.
Safety: a command that would call, text, mail, send, delete, pay, buy or install asks for "confirm <code>" first and
the code lapses after 60 s (the N30's tier C rule). The N30 itself is never steered from here (it is never a test device).
"""
from __future__ import annotations

import csv
import json
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GEEG_HOME") or (r"C:\Geeg" if sys.platform == "win32" else Path.home() / ".geeg"))
API = "https://discord.com/api/v10"
REPO = "https://github.com/cfgeronimo/geeg"
UA = "DiscordBot (https://github.com/cfgeronimo/geeg, 1.0)"
APP_URL = os.environ.get("GEEG_APP_URL", "http://127.0.0.1:8770")
MSG_MAX = 2000
CONFIRM_S = 60
PANEL_S, LOGS_S, STEER_S = 15, 10, 3
STALE_S = 60
HOT_GPU_C, WARM_GPU_C = 85, 75
GREEN, YELLOW, RED, BLUE, GREY = 0x3BA55C, 0xFAA61A, 0xED4245, 0x5865F2, 0x747F8D

CATEGORY = "🤖 GEEG"
TEXT, FORUM = 0, 15
# key -> (name shown in Discord, type, topic). The category is Geeg's own "server": start here, live status, console,
# steering, and three forums whose posts are threads: one per device, one per doc, one per batch report.
LAYOUT = {
    "start-here": ("👋・start-here", TEXT, "What Geeg is, where everything lives, and how to read it."),
    "updates": ("📣・updates", TEXT, "Release notes for each Geeg update, posted once it is complete and pushed."),
    "geeg-status": ("📊・status", TEXT, "Live: the laptop's health and every device, edited in place every 15 s."),
    "laptop-console": ("🖥️・laptop-console", TEXT, "The laptop's event log as it happens."),
    "steer": ("🧭・steer", TEXT, "Steer Geeg and the devices. Type `help`. Only cfg's account is obeyed."),
    "devices": ("📱・devices", FORUM, "One thread per device: its tasks, test-farm and eval lines as they happen."),
    "docs": ("📚・docs", FORUM, "Geeg's docs as cards, one thread per doc, with links to GitHub."),
    "reports": ("🧪・batch-reports", FORUM, "One thread per test batch report."),
    "geeg-dev": ("🛠️・dev-log", TEXT, "Pull requests, commits and build news for cfgeronimo/geeg."),
}
OLD_NAMES = {"geeg-status": "geeg-status", "laptop-console": "laptop-console", "steer": "steer", "geeg-dev": "geeg-dev"}
OBSOLETE = re.compile(r"^(device-[a-z0-9]+|geeg-docs|batch-reports)$")      # text channels of the first layout (Dec 16)
# cfg (13:20Z), a standing rule for the Geeg bot: when its format changes, it tidies what the old format left. The bridge
# deletes only its OWN messages in its log channels (never anyone else's), and removes a category only when it is empty.
LOG_FORMAT = 3                     # 1 ansi words, 2 plain-word cards, 3 standard log lines (time LEVEL source event k=v)
LOG_LINE = re.compile(r"^```ansi\n(\x1b\[[\d;]*m)?\d\d:\d\d:\d\d(\x1b\[0m)? (\x1b\[[\d;]*m)?(INFO|WARN|ERROR)")
KEEP_EMPTY = ("private-tickets",)  # the ticket bot fills this one when a ticket opens
# cfg (13:20Z): a device thread is named "<console id> · <phone> · <model>", e.g. "P3 · OnePlus 5T · Qwen3.5-2B Q8_0"
PHONE_NAMES = {"ONEPLUS A5010": "OnePlus 5T", "ONEPLUS A5000": "OnePlus 5", "moto g 5G - 2024": "Moto G 5G 2024",
               "Pixel 4": "Pixel 4", "Pixel 4a": "Pixel 4a", "CPH2513": "OnePlus N30"}
FIXED_PHONES = {"N30": "OnePlus N30", "L1": "Laptop GTX 1660 Ti"}


def short_model(m: str | None) -> str:
    """'Huihui-Qwen3.5-2B-abliterated.Q8_0' -> 'Qwen3.5-2B Q8_0'."""
    if not m or m == "?":
        return ""
    m = re.sub(r"(?i)^(huihui-|mradermacher[_-])", "", str(m).replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".gguf"))
    m = re.sub(r"(?i)[-_.]?abliterated", "", m)
    m = re.sub(r"(?i)[-.](i1-)?((I?Q\d\w*)|(F16|BF16))$", lambda x: " " + x.group(0).strip("-."), m)
    return m[:48]


def phone_names(path: Path | None = None) -> dict:
    """Console id -> phone name, from workers.json (the permanent worker list)."""
    w = (load_json(path or HERE / "workers.json", {}) or {}).get("workers") or {}
    return {k: PHONE_NAMES.get(v.get("model"), v.get("model") or "") for k, v in w.items()}


def device_title(wid: str, model: str | None = None, phones: dict | None = None) -> str:
    phone = FIXED_PHONES.get(wid.upper()) or (phones or {}).get(wid) or ("Cloud model" if wid.upper().startswith("C") else "Worker phone")
    return " · ".join(x for x in (wid, phone, short_model(model)) if x)[:100]

# the N30's tier C rule (triage.CONFIRM): a command that does one of these asks first
RISKY = re.compile(r"(^|[.;!?]\s*|\b(and|then|please|can you|could you|go ahead and)\s+)"
                   r"(call|phone|dial|text|sms|message|e-?mail|send|delete|remove|erase|wipe|pay|buy|order|purchase|"
                   r"transfer|install|uninstall)\b", re.I)

HELP = """**Steering Geeg from Discord**
`<anything>` or `ask geeg <text>` · ask Geeg itself (it routes like a hand-off from the N30; the answer comes back here)
`ask <device> <text>` · a new task for one device (`L1` the laptop model, `P1`–`P8` the worker phones)
`steer <device> <text>` · a note to the answer that device is writing now, like a note to Claude mid-answer
`stop <device>` · stop the test run on that device between cases
`hold <device>` / `free <device>` · keep a device out of new work, or let it back in
`status` · the board now
`confirm <code>` · go ahead with a command that asked first (lapses after 60 s)
`loop play` / `loop pause` / `loop stop` / `loop status` · run, pause or stop the nonstop test loop, or ask where it is
`yes <id>` / `no <id>` · answer an item the test loop is holding for your yes
-# Personal text never goes to a worker phone. The N30 is not steered from here."""


# ---------------------------------------------------------------- privacy

_SECRETS = [
    (re.compile(r"(?i)\b(bearer|bot)\s+[\w\-.=]{12,}"), r"\1 ‹hidden›"),
    (re.compile(r"\b[\w-]{23,28}\.[\w-]{6,7}\.[\w-]{27,40}\b"), "‹hidden›"),                       # Discord bot tokens
    (re.compile(r"\b(sk-[\w-]{10,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|xox[abp]-[\w-]+|AIza[\w-]{30,}|gsk_\w{20,})"), "‹hidden›"),
    (re.compile(r"(?i)([\"']?\b\w*(token|secret|password|passwd|api[_-]?key)\w*[\"']?\s*[:=]\s*)[\"']?[\w\-.+/=!@#$%^&*]{8,}[\"']?"), r"\1‹hidden›"),
    (re.compile(r"\b[A-Fa-f0-9]{32,}\b"), "‹hidden›"),
    (re.compile(r"https://(discord(app)?\.com)/api/webhooks/\S+"), "‹webhook hidden›"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "‹email›"),
    (re.compile(r"(?<![\w.])\+?1?[\s.-]?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?![\w.])"), "‹phone›"),
    (re.compile(r"(?i)\b([A-Z]:\\Users\\)[^\\\s\"']+"), r"\1…"),
    (re.compile(r"(?i)(/home/|/Users/)[^/\s\"']+"), r"\1…"),
    (re.compile(r"\b(192\.168|10\.\d{1,3}|172\.(1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b"), "‹lan›"),
]


def _looks_personal(text: str) -> str | None:
    try:
        import screen
        return screen.looks_personal(text)
    except Exception:      # the screen's name list is optional; the patterns above still ran
        return None


def clean(text, limit: int = 300, personal_ok: bool = False, fences_ok: bool = False) -> str:
    """Text that is safe to post: secrets and contact details out, cut to `limit`, no pings, no breaking out of code blocks."""
    s = " ".join(str(text or "").split()) if limit <= 400 else str(text or "")
    if not personal_ok:
        why = _looks_personal(s)
        if why:
            return f"‹kept on the laptop: it holds {why}›"
    for rx, sub in _SECRETS:
        s = rx.sub(sub, s)
    s = (s if fences_ok else s.replace("```", "ˋˋˋ")).replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")
    s = re.sub(r"<@([!&]?\d+)>", "<@\u200b\\1>", s)
    return s if len(s) <= limit else s[: max(0, limit - 1)].rstrip() + "…"


# ---------------------------------------------------------------- formatting (pure, tested)

def bar(value, top: float, width: int = 10) -> str:
    try:
        f = max(0.0, min(1.0, float(value) / top))
    except (TypeError, ValueError, ZeroDivisionError):
        return "▱" * width
    n = round(f * width)
    return "▰" * n + "▱" * (width - n)


def _f(row: dict, key: str):
    try:
        return float(row.get(key) or "")
    except (TypeError, ValueError):
        return None


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(t))


def health_embed(row: dict | None, app_up: bool, row_age_s: float | None, tokens: list | None = None, now: float | None = None) -> dict:
    """The laptop's live card from the crash trace's last line (crashlog.FIELDS) and whether the app answers."""
    now = now or time.time()
    if not row:
        return {"title": "🖥️ Laptop", "color": GREY, "timestamp": iso(now),
                "description": ("🟢 Laptop app up" if app_up else "🔴 Laptop app not answering") + "\n⚪ No health trace yet."}
    gpu_c, cpu_c = _f(row, "gpu_c"), _f(row, "cpu_c")
    stale = row_age_s is not None and row_age_s > STALE_S
    worst = RED if (not app_up or stale or (gpu_c or 0) >= HOT_GPU_C) else YELLOW if (gpu_c or 0) >= WARM_GPU_C or row.get("heavy") else GREEN
    power = "🔌 mains" if row.get("ac") == "1" else "🔋 battery" if row.get("ac") == "0" else "?"
    if row.get("battery"):
        power += f" · {row['battery']}%"
    lines = [("🟢 Laptop app up" if app_up else "🔴 Laptop app not answering")
             + (f"\n⚠️ Health trace is {int(row_age_s)} s old: the trace or the laptop may have stopped." if stale else "")]
    if row.get("heavy"):
        lines.append(f"🔒 Heavy job: {clean(row['heavy'], 120)}")
    if row.get("l1_writing"):
        lines.append(f"✍️ Laptop model writing {row['l1_writing']} answer(s)")
    if row.get("busy"):
        lines.append(f"⚙️ Busy: {clean(row['busy'], 120)}")
    fields = [
        {"name": "GPU heat", "value": f"`{bar(gpu_c, 100)}` {gpu_c:.0f} °C" if gpu_c is not None else "n/a", "inline": True},
        {"name": "GPU load", "value": f"`{bar(_f(row, 'gpu_load'), 100)}` {row.get('gpu_load') or '?'}% · {row.get('gpu_w') or '?'} W", "inline": True},
        {"name": "GPU memory", "value": f"`{bar(_f(row, 'vram_mb'), 6144)}` {row.get('vram_mb') or '?'} MB of 6 GB", "inline": True},
        {"name": "CPU", "value": f"`{bar(_f(row, 'cpu_load'), 100)}` {row.get('cpu_load') or '?'}%" + (f" · {cpu_c:.0f} °C" if cpu_c is not None else ""), "inline": True},
        {"name": "RAM free", "value": f"`{bar(_f(row, 'ram_free_gb'), 16)}` {row.get('ram_free_gb') or '?'} GB of 16", "inline": True},
        {"name": "Power", "value": power, "inline": True},
        {"name": "Phones on USB", "value": str(row.get("adb") or "?"), "inline": True},
        {"name": "On the GPU", "value": clean(row.get("gpu_apps") or "nothing", 200) or "nothing", "inline": True},
    ]
    if tokens:
        top = ", ".join(f"{t.get('brain') or '?'} {(t.get('prompt') or 0) + (t.get('completion') or 0):,}" for t in tokens[:4])
        fields.append({"name": "Tokens today", "value": clean(top, 300), "inline": False})
    if row.get("last"):
        fields.append({"name": "Last request", "value": clean(row["last"], 200), "inline": False})
    return {"title": "🖥️ Laptop · live", "color": worst, "description": "\n".join(lines), "fields": fields,
            "footer": {"text": f"Trace line {row.get('time') or '?'} · refreshes every {PANEL_S} s"}, "timestamp": iso(now)}


STATUS_ICON = {"working": "🟢", "idle": "⚪", "on hold": "🟡", "off": "🔴"}


def board_embed(devices: list[dict], now: float | None = None) -> dict:
    """One line per device from GET /devices, plus what it is doing or testing."""
    now = now or time.time()
    if not devices:
        return {"title": "📟 Devices", "color": GREY, "description": "The laptop app gave no devices.", "timestamp": iso(now)}
    out, up = [], 0
    for d in sorted(devices, key=lambda d: (d.get("id") != "L1", str(d.get("id")))):
        st = d.get("status") or "?"
        up += st != "off"
        bits = [f"{STATUS_ICON.get(st, '⚫')} **{d.get('id')}**", clean(d.get("model") or "no model", 40)]
        if d.get("temp_c") is not None:
            bits.append(f"{'🔥' if (d['temp_c'] or 0) >= 85 else '🌡️'} {d['temp_c']:.0f} °C" if isinstance(d["temp_c"], (int, float)) else str(d["temp_c"]))
        if d.get("tg_tps"):
            bits.append(f"{d['tg_tps']:.1f} tok/s" if isinstance(d["tg_tps"], (int, float)) else str(d["tg_tps"]))
        day = d.get("day") or {}
        bits.append(f"today ✓{day.get('ok', 0)} ✗{day.get('bad', 0)}")
        line = " · ".join(bits)
        if d.get("doing"):
            line += f"\n↳ #{d['doing'].get('task')} {d['doing'].get('kind') or ''}: {clean(d['doing'].get('prompt'), 90)}"
        t = d.get("testing")
        if t:
            line += f"\n↳ 🧪 {clean(t.get('source') or 'test', 20)} {t.get('done', t.get('n', '?'))}/{t.get('of', '?')}"
        if st == "off" and d.get("note"):
            line += f"\n↳ ⚠️ {clean(d['note'], 90)}"
        out.append(line)
    color = GREEN if up == len(devices) else YELLOW if up else RED
    desc = "\n".join(out)
    return {"title": f"📟 Devices · {up}/{len(devices)} up", "color": color, "description": desc[:4000], "timestamp": iso(now),
            "footer": {"text": "🟢 working ⚪ idle 🟡 on hold 🔴 off"}}


ANSI = {"red": "\u001b[2;31m", "green": "\u001b[2;32m", "yellow": "\u001b[2;33m", "blue": "\u001b[2;34m",
        "pink": "\u001b[2;35m", "cyan": "\u001b[2;36m", "grey": "\u001b[2;30m", "white": "\u001b[2;37m", "end": "\u001b[0m"}


def paint(color: str, s: str) -> str:
    return f"{ANSI[color]}{s}{ANSI['end']}"


def hhmm(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


def feed_line(r: dict) -> str:
    """A test-farm or eval line (threads.Feed): made-up test data, still cleaned."""
    k, src = r.get("kind"), r.get("source") or "farm"
    head = paint("grey", f"[{hhmm(r.get('at') or 0)}]") + " " + paint("pink", f"{src:<5}")
    case = f" {r['case']}" if r.get("case") else ""
    prog = f" {r['n']}/{r['of']}" if r.get("n") is not None and r.get("of") else ""
    ms = f" · {r['ms'] / 1000:.1f} s" if r.get("ms") else ""
    text = clean(r.get("text"), 160)
    if k == "answer":
        mark = paint("green", "✓") if r.get("ok") else paint("red", "✗") if r.get("ok") is False else paint("yellow", "?")
        return f"{head} {mark}{case}{prog}{ms} {text}"
    color = {"start": "blue", "done": "cyan", "error": "red", "thinking": "grey", "case": "white", "log": "white"}.get(k, "white")
    return f"{head} {paint(color, k or '?')}{case}{prog}{ms} {text}"


STATE_COLOR = {"completed": "green", "failed": "red", "running": "yellow", "assigned": "yellow", "queued": "grey", "cancelled": "grey"}


def log_line(r: dict) -> str:
    """A task state change from GET /devices/<id>/log."""
    to = r.get("to") or "?"
    s = f"{paint('grey', '[' + hhmm(r.get('at') or 0) + ']')} {paint('blue', '#' + str(r.get('task')))} " \
        f"{r.get('from') or '·'}→{paint(STATE_COLOR.get(to, 'white'), to)} {r.get('kind') or ''}"
    if to in ("queued", "assigned") and r.get("prompt"):
        s += f": {clean(r['prompt'], 110)}"
    if r.get("error"):
        s += " " + paint("red", clean(r["error"], 110))
    return s


def hub_line(r: dict, show_text: bool = False) -> str:
    """One N30 request from GET /hub/log: where it went and how it ended. The text only if cfg switched it on."""
    ok = r.get("ok")
    mark = paint("green", "✓") if ok else paint("red", "✗") if ok is not None and not ok else paint("yellow", "…")
    where = r.get("worker") or r.get("tool") or r.get("route") or "?"
    s = f"{paint('grey', '[' + hhmm(r.get('at') or 0) + ']')} {mark} {paint('cyan', r.get('route') or '?')} {r.get('kind') or ''} → {where}"
    if r.get("seconds") is not None:
        s += f" · {r['seconds']:.1f} s" if isinstance(r["seconds"], (int, float)) else ""
    s += " · " + (clean(r.get("text"), 120) if show_text else paint("grey", "text kept on the laptop"))
    if r.get("note") and ok is not None and not ok:
        s += " " + paint("red", clean(r["note"], 100))
    return s


EVENT_COLORS = [(re.compile(r"(?i)stop|crash|fail|error|cut|down|unexpected"), "red"),
                (re.compile(r"(?i)start|took|lock"), "yellow"), (re.compile(r"(?i)request"), "cyan"),
                (re.compile(r"(?i)finish|done|gave back|release"), "green")]


def event_line(text: str) -> str:
    """A crash_events.log line: '<time> <what>'."""
    m = re.match(r"^\d{4}-\d\d-\d\d[ T](\d\d:\d\d:\d\d)\S*\s+(.*)$", text)
    when, what = (m.group(1), m.group(2)) if m else ("", text)
    color = next((c for rx, c in EVENT_COLORS if rx.search(what)), "white")
    return (paint("grey", f"[{when}]") + " " if when else "") + paint(color, clean(what, 220))


# ---------- log lines (cfg, 13:15Z: "no emojis, proper log language", no tokens spent): pure code, standard log format
#   05:05:19 INFO  laptop  answer finished model=L1 dur=11s tokens_in=1240 tokens_out=310
# time, level (INFO, WARN, ERROR), source, then the event and key=value fields. Nothing here calls a model.

PRIVATE_SOURCES = ("n30", "phone", "call", "desktop", "discord")


def _q(text, n: int = 80) -> str:
    t = clean(text, n).replace('"', "'")
    return f'"{t}"'


def _kind(kind: str | None) -> str:
    return (kind or "unknown").lower()


def say_event(what: str, mem: dict, show_text: bool = False, at: float | None = None) -> tuple[str, str]:
    """A crash_events.log entry as a log line ("laptop  answer finished dur=11s"), and its level (ok, info, warn, bad).
    `mem` keeps when an answer or a heavy job started, so the line that ends it carries dur=."""
    w = what.strip()
    m = re.match(r"request (\S+) ([A-Z_]*):\s?(.*)$", w)
    if m:
        src, kind, text = m.groups()
        quote = "" if (src in PRIVATE_SOURCES and not show_text) or not text.strip() else f" text={_q(text)}"
        return f"laptop  request received from={src} kind={_kind(kind)}{quote}", "info"
    m = re.match(r"(.+?) starts an answer$", w)
    if m:
        mem["answer"] = at
        return f"laptop  answer started model={'L1' if 'laptop model' in m.group(1) else clean(m.group(1), 30)}", "info"
    m = re.match(r"(.+?) finished$", w)
    if m:
        took = f" dur={at - mem.pop('answer'):.0f}s" if at and mem.get("answer") else ""
        return f"laptop  answer finished model={'L1' if 'laptop model' in m.group(1) else clean(m.group(1), 30)}{took}", "ok"
    m = re.match(r"(.+?) waits for (.+?): (.*)$", w)
    if m:
        return f"laptop  answer waiting reason=heavy_lock held_by={clean(m.group(2), 30)} job={_q(m.group(3), 60)}", "warn"
    m = re.match(r"heavy lock taken by (.+?): (.*)$", w)
    if m:
        mem["heavy"] = at
        return f"laptop  heavy_lock acquired by={clean(m.group(1), 30)} job={_q(m.group(2), 70)}", "warn"
    m = re.match(r"heavy lock given back by (.+)$", w)
    if m:
        took = f" held={(at - mem.pop('heavy')) / 60:.0f}m" if at and mem.get("heavy") else ""
        return f"laptop  heavy_lock released by={clean(m.group(1), 30)}{took}", "ok"
    if w.startswith("recover: cleared"):
        return f"laptop  heavy_lock cleared reason=owner_gone detail={_q(w[16:], 60)}", "warn"
    if w == "service start":
        return "laptop  service started", "ok"
    if w == "service stop":
        return "laptop  service stopped", "bad"
    if re.search(r"(?i)crash|fail|error|unexpected|power", w):
        return f"laptop  {clean(w, 160)}", "bad"
    return f"laptop  {clean(w, 160)}", "info"


def say_log(r: dict, who: str = "device") -> tuple[str, str]:
    """A task state change (GET /devices/<id>/log) as a log line."""
    to = r.get("to") or "unknown"
    s = f"{who:<7} task {r.get('task')} {to} kind={_kind(r.get('kind'))}"
    if to in ("queued", "assigned") and r.get("prompt"):
        s += f" prompt={_q(r['prompt'])}"
    if r.get("error"):
        s += f" error={_q(r['error'], 90)}"
    return s, "bad" if to == "failed" else "warn" if to == "awaiting_approval" else "ok" if to == "completed" else "info"


def say_feed(r: dict, who: str = "device") -> tuple[str, str]:
    """A test-farm or eval line (threads.Feed) as a log line."""
    k, src = r.get("kind"), r.get("source") or "test"
    prog = f" progress={r['n']}/{r['of']}" if r.get("n") is not None and r.get("of") else ""
    dur = f" dur={r['ms'] / 1000:.1f}s" if r.get("ms") else ""
    case = f" case={clean(r['case'], 40)}" if r.get("case") else ""
    model = f" model={clean(r['model'], 40)}" if r.get("model") else ""
    head = f"{who:<7} {src} "
    if k == "start":
        return f"{head}run started run={clean(r.get('run'), 40)}" + (f" cases={r['of']}" if r.get("of") else "") + model, "info"
    if k == "done":
        return f"{head}run finished run={clean(r.get('run'), 40)}" + (f" summary={_q(r.get('text'), 100)}" if r.get("text") else ""), "ok"
    if k == "answer":
        res, lvl = ("PASS", "ok") if r.get("ok") else ("FAIL", "bad") if r.get("ok") is False else ("UNGRADED", "info")
        return f"{head}case {res}{case}{prog}{dur}", lvl
    if k == "error":
        return f"{head}case ERROR{case}{prog} error={_q(r.get('text'), 100)}", "bad"
    if k == "case":
        return f"{head}case started{case}{prog}", "info"
    return f"{head}{k or 'log'} {clean(r.get('text'), 140)}", "info"


def say_hub(r: dict, show_text: bool = False) -> tuple[str, str]:
    """One N30 request from GET /hub/log as a log line. The request text only if cfg switched it on."""
    ok = r.get("ok")
    status, lvl = ("OK", "ok") if ok else ("FAILED", "bad") if ok is not None else ("PENDING", "info")
    s = f"n30     request {status} kind={_kind(r.get('kind'))} route={r.get('route') or 'unknown'}" \
        f" worker={r.get('worker') or r.get('tool') or 'none'}"
    if isinstance(r.get("seconds"), (int, float)):
        s += f" dur={r['seconds']:.1f}s"
    if show_text and r.get("text"):
        s += f" text={_q(r['text'])}"
    if ok is not None and not ok and r.get("note"):
        s += f" error={_q(r['note'], 80)}"
    return s, lvl


def tok_words(g: dict | None) -> str:
    """ tokens_in=1240 tokens_out=310 (empty when the token log has nothing for it). Counts only: read from a file."""
    if not g or not (g.get("prompt") or g.get("completion")):
        return ""
    return f" tokens_in={g.get('prompt') or 0} tokens_out={g.get('completion') or 0}"


LEVEL_NAME = {"bad": ("ERROR", "red"), "warn": ("WARN", "yellow"), "ok": ("INFO", "green"), "info": ("INFO", "white")}


def console_lines(rows: list[tuple[float, str, str]]) -> list[str]:
    """(time, log line, level) as console lines: HH:MM:SS LEVEL source event key=value. Only the level is coloured."""
    out = []
    for at, line, lvl in rows:
        name, color = LEVEL_NAME.get(lvl, ("INFO", "white"))
        text = re.sub(r"[\u2190-\u21ff\u2300-\u23ff\u2460-\u27bf\u2900-\u2bff\ufe0f\u200d\U0001F000-\U0001FAFF]", "", line.replace("**", "").replace("`", "")).strip()      # no emojis
        out.append(f"{paint('grey', hhmm(at)) + ' ' if at else ''}{paint(color, f'{name:<5}')} {text}")
    return out


def code_chunks(lines: list[str], lang: str = "ansi") -> list[str]:
    """Lines packed into as few ```ansi messages as fit in Discord's 2,000 characters."""
    out, cur, room = [], [], MSG_MAX - len(lang) - 8
    for ln in lines:
        ln = ln[: room - 1]
        if cur and sum(len(x) + 1 for x in cur) + len(ln) + 1 > room:
            out.append(cur)
            cur = []
        cur.append(ln)
    if cur:
        out.append(cur)
    return [f"```{lang}\n" + "\n".join(c) + "\n```" for c in out]


SECTIONS = ("Ran", "Results", "Phones", "Problems", "Changes I'd make", "Decisions for next batch", "Tokens")


def report_embeds(md: str, title: str | None = None, link: str | None = None) -> list[dict]:
    """A batch report in cfg's bold sections (Ran, Results, Phones, Problems, Changes I'd make, Decisions, Tokens) as cards."""
    md = clean(md, 20000, personal_ok=True, fences_ok=True)
    first = md.strip().splitlines()[0] if md.strip() else ""
    if not title and first.startswith("#"):
        title = first.lstrip("#").strip()
    rx = re.compile(r"\*\*(" + "|".join(re.escape(s) for s in SECTIONS) + r")\*\*:?", re.I)
    cuts = list(rx.finditer(md))
    fields = []
    for i, m in enumerate(cuts):
        body = md[m.end(): cuts[i + 1].start() if i + 1 < len(cuts) else len(md)].strip() or "—"
        name = {"problems": "⚠️ ", "results": "📊 ", "ran": "🏃 ", "phones": "📱 ", "tokens": "🪙 "}.get(m.group(1).lower(), "🧭 ") + m.group(1)
        while body:
            fields.append({"name": name, "value": body[:1024]})
            body, name = body[1024:], "↳"
    color = RED if any("problems" in f["name"].lower() and f["value"].strip() not in ("—", "none", "None.", "None") for f in fields) else GREEN
    head = {"title": f"🧪 {clean(title or 'Batch report', 240)}", "color": color, "timestamp": iso(time.time())}
    if link:
        head["url"] = link
    if not fields:
        return [dict(head, description=md[:4000])]
    embeds, cur, size = [], dict(head, fields=[]), 0
    for f in fields:
        if len(cur["fields"]) >= 25 or size + len(f["value"]) > 5500:
            embeds.append(cur)
            cur, size = {"color": color, "fields": []}, 0
        cur["fields"].append(f)
        size += len(f["value"]) + len(f["name"])
    embeds.append(cur)
    return embeds


PALETTE = [0x5865F2, 0x57F287, 0xFEE75C, 0xEB459E, 0x5DF2D6, 0xC06CFF, 0xFAA61A]
SECTION_ICON = re.compile(r"^\W")


def _prep(md: str, branch: str) -> str:
    """Repo links to GitHub links; pipe tables to aligned code blocks (Discord draws no tables)."""
    md = re.sub(r"\]\((?!https?://|#|<)([^)]+)\)", lambda m: f"]({REPO}/blob/{branch}/{m.group(1).lstrip('./')})", md)
    out, table = [], []
    for ln in md.splitlines() + [""]:
        if re.match(r"^\s*\|.*\|\s*$", ln):
            if not re.match(r"^\s*\|[\s:|-]+\|\s*$", ln):
                table.append([c.strip() for c in ln.strip().strip("|").split("|")])
            continue
        if table:
            widths = [max(len(r[i]) if i < len(r) else 0 for r in table) for i in range(max(len(r) for r in table))]
            out.append("```")
            for j, r in enumerate(table):
                out.append("  ".join((r[i] if i < len(r) else "").ljust(widths[i]) for i in range(len(widths))).rstrip())
                if j == 0:
                    out.append("  ".join("─" * w for w in widths))
            out.append("```")
            table = []
        out.append(ln)
    return "\n".join(out).strip()


def _pieces(text: str, size: int) -> list[str]:
    """Text cut on line breaks into pieces of at most `size`, with ``` fences closed and reopened across cuts."""
    out, cur, fence = [], "", False
    for ln in text.splitlines():
        while len(ln) > size - 8:
            ln, rest = ln[: size - 8], ln[size - 8:]
            text_rest = rest
            out.append((cur + "\n" + ln).strip("\n") + ("\n```" if fence else ""))
            cur, ln = ("```" if fence else ""), text_rest
        if len(cur) + len(ln) + 5 > size:
            out.append(cur + ("\n```" if fence else ""))
            cur = "```" if fence else ""
        cur = f"{cur}\n{ln}" if cur else ln
        if ln.strip().startswith("```"):
            fence = not fence
    if cur.strip() and cur.strip() != "```":
        out.append(cur + ("\n```" if fence else ""))
    return [p.strip("\n") for p in out if p.strip()]


def doc_cards(md: str, source: str | None = None, branch: str = "main") -> list[list[dict]]:
    """A doc as cards: the H1 and its intro lead, each ## section is its own coloured card, a GitHub link closes it.
    Returns messages, each a list of embeds that fits Discord's limits (10 embeds, 6,000 characters)."""
    md = _prep(md, branch)
    title, intro, sections = "", [], []
    for ln in md.splitlines():
        if not title and ln.startswith("# "):
            title = ln[2:].strip()
        elif ln.startswith("## "):
            sections.append([ln[3:].strip(), []])
        elif sections:
            sections[-1][1].append(ln)
        else:
            intro.append(ln)
    cards = []
    lead = "\n".join(intro).strip()
    for i, piece in enumerate(_pieces(lead, 4000) or [""]):
        c = {"color": PALETTE[0], "description": piece} if piece else {"color": PALETTE[0]}
        if i == 0:
            c["title"] = (title or "Geeg")[:256]
            if source:
                c["url"] = source
        cards.append(c)
    for n, (head, body) in enumerate(sections, 1):
        for i, piece in enumerate(_pieces("\n".join(body).strip(), 4000) or ["—"]):
            c = {"color": PALETTE[n % len(PALETTE)], "description": piece}
            if i == 0:
                c["title"] = (head if SECTION_ICON.match(head) else f"▸ {head}")[:256]
            cards.append(c)
    if source:
        cards[-1] = dict(cards[-1], footer={"text": "📎 Source on GitHub · open the title link"})
        cards[-1]["description"] = (cards[-1].get("description", "") + f"\n\n[📎 Source on GitHub]({source})")[:4096]
    msgs, cur, size = [], [], 0
    for c in cards:
        n = len(c.get("title", "")) + len(c.get("description", "")) + 40
        if cur and (len(cur) >= 10 or size + n > 5800):
            msgs.append(cur)
            cur, size = [], 0
        cur.append(c)
        size += n
    if cur:
        msgs.append(cur)
    return msgs


def doc_messages(md: str, source: str | None = None, branch: str = "main") -> list[str]:
    """Markdown cut into Discord messages: tables become code blocks, repo links become GitHub links, a source line ends it."""
    md = re.sub(r"\]\((?!https?://|#)([^)]+)\)", lambda m: f"]({REPO}/blob/{branch}/{m.group(1).lstrip('./')})", md)
    out_lines, table = [], []
    for ln in md.splitlines() + [""]:
        if re.match(r"^\s*\|.*\|\s*$", ln):
            if not re.match(r"^\s*\|[\s:|-]+\|\s*$", ln):
                table.append([c.strip() for c in ln.strip().strip("|").split("|")])
            continue
        if table:
            widths = [max(len(r[i]) if i < len(r) else 0 for r in table) for i in range(max(len(r) for r in table))]
            out_lines.append("```")
            for j, r in enumerate(table):
                out_lines.append("  ".join((r[i] if i < len(r) else "").ljust(widths[i]) for i in range(len(widths))).rstrip())
                if j == 0:
                    out_lines.append("  ".join("─" * w for w in widths))
            out_lines.append("```")
            table = []
        out_lines.append(ln)
    if source:
        out_lines += ["", f"-# 📎 Source on GitHub: <{source}>"]
    blocks, cur = [], ""
    for para in re.split(r"\n(?=#{1,3} )|\n\n", "\n".join(out_lines).strip()):
        if not para.strip():
            continue
        piece = para.strip()
        while len(piece) > MSG_MAX - 10:      # a very long paragraph: cut on a line break where one is near
            cut = piece.rfind("\n", 0, MSG_MAX - 10)
            cut = cut if cut > 1000 else MSG_MAX - 10
            if cur:
                blocks.append(cur)
                cur = ""
            blocks.append(piece[:cut])
            piece = piece[cut:].lstrip("\n")
        if cur and len(cur) + len(piece) + 2 > MSG_MAX - 10:
            blocks.append(cur)
            cur = piece
        else:
            cur = f"{cur}\n\n{piece}" if cur else piece
    if cur:
        blocks.append(cur)
    fixed = []      # a block cut inside a ``` fence gets closed and the next one reopens it
    carry = False
    for b in blocks:
        b = ("```\n" + b) if carry else b
        carry = b.count("```") % 2 == 1
        fixed.append(b + ("\n```" if carry else ""))
    return fixed


# ---------------------------------------------------------------- steering (pure parse, then actions)

DEVICE_RX = re.compile(r"^(l1|p\d{1,2}|n30|geeg|laptop)$", re.I)
LOOP_OPS = ("play", "pause", "stop", "status")
LOOP_ID_RX = re.compile(r"^[\w.-]{1,64}$")


def parse(text: str) -> dict:
    """cfg's message in #steer -> {"cmd", "device", "text"}. Plain text is a question for Geeg itself."""
    t = (text or "").strip()
    if t.startswith("!"):
        t = t[1:].lstrip()
    word, _, rest = t.partition(" ")
    w = word.lower()
    if w in ("help", "status", "?") and not rest.strip():
        return {"cmd": "help" if w in ("help", "?") else "status"}
    if w == "confirm":
        return {"cmd": "confirm", "code": rest.strip()}
    if w == "loop":
        op = rest.strip().lower()
        if op not in LOOP_OPS:
            return {"cmd": "error", "error": "`loop` takes one of: play, pause, stop, status."}
        return {"cmd": "loop", "op": op}
    if w in ("yes", "no"):
        lid = rest.strip()
        if not LOOP_ID_RX.match(lid):
            return {"cmd": "error", "error": f"`{w}` needs the id of the item, as the loop's report shows it, e.g. `{w} q12`."}
        return {"cmd": "loop", "op": w, "id": lid}
    if w in ("ask", "steer", "stop", "hold", "free"):
        dev, _, body = rest.strip().partition(" ")
        if not DEVICE_RX.match(dev):
            return {"cmd": "error", "error": f"`{w}` needs a device first: L1, P1–P8{' or geeg' if w == 'ask' else ''}."}
        dev = {"laptop": "L1"}.get(dev.lower(), dev.upper() if dev.lower() != "geeg" else "geeg")
        if dev == "N30":
            return {"cmd": "error", "error": "The N30 isn't steered from Discord: it's cfg's live phone and never a test device. Ask `geeg` instead."}
        if w in ("ask", "steer") and not body.strip():
            return {"cmd": "error", "error": f"`{w} {dev}` needs the text to send."}
        if w == "steer" and dev == "geeg":
            return {"cmd": "error", "error": "Steer a device (L1, P1–P8). To ask Geeg, just type the question."}
        if w in ("stop", "hold", "free") and dev == "geeg":
            return {"cmd": "error", "error": f"`{w}` needs a device: L1 or P1–P8."}
        return {"cmd": w, "device": dev, "text": body.strip()}
    return {"cmd": "ask", "device": "geeg", "text": t}


# cfg 19:46Z: Discord gets only the full batch report, with its requests listed inside. A lone request, yes/no item or
# question is never posted: those are asked in chat. Held files go to outbox\held\ (not lost, not posted).
REQUEST_NAME_RX = re.compile(r"^(request|req|ask|question|q|decision|approve|approval|yes|no|item|pending)[-_]", re.I)
REQUEST_TEXT_RX = re.compile(r"(?i)(`(yes|no) [\w.-]+`|\breply (yes|no)\b|\bneeds? (your|cfg'?s?) (yes|ok|answer|approval)\b|"
                             r"\bwaiting (for|on) (your|cfg'?s?) (yes|answer|approval)\b)")
FULL_REPORT_RX = re.compile(r"(?im)^\s*(\*\*verdict\b|#{1,3}\s*verdict\b)")


def held_reason(path: Path) -> str | None:
    """Why an outbox file stays out of Discord, or None to post it."""
    name = path.name.lower()
    if REQUEST_NAME_RX.match(name):
        return "a single request: ask it in chat"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if name.startswith("report"):
        return None if FULL_REPORT_RX.search(text) else "not a full batch report (no Verdict)"
    if name.startswith("update"):      # release notes for #updates (cfg 21:47Z), posted whole
        return None
    if REQUEST_TEXT_RX.search(text):
        return "asks cfg for a yes or an answer: ask it in chat"
    return None


class Pending:
    """Commands waiting for cfg's "confirm <code>", each for 60 s."""

    def __init__(self, now=time.time):
        self.now, self.items = now, {}

    def add(self, cmd: dict) -> str:
        code = f"{random.randint(1000, 9999)}"
        self.items[code] = (cmd, self.now() + CONFIRM_S)
        return code

    def take(self, code: str) -> dict | None:
        for k in [k for k, (_, exp) in self.items.items() if exp < self.now()]:
            del self.items[k]
        got = self.items.pop(code.strip(), None)
        return got[0] if got else None


# ---------------------------------------------------------------- clients

class HttpError(RuntimeError):
    def __init__(self, status: int, body):
        super().__init__(f"HTTP {status}: {str(body)[:200]}")
        self.status, self.body = status, body


def _urlopen(method: str, url: str, headers: dict, data: bytes | None, timeout: float = 30):
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


class Discord:
    """Discord's REST API with the bot token; waits out rate limits (429) instead of dropping posts."""

    def __init__(self, token: str, send=_urlopen, sleep=time.sleep):
        self.token, self.send, self.sleep = token, send, sleep

    def call(self, method: str, path: str, body=None, tries: int = 5, wait: bool = True):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bot {self.token}", "User-Agent": UA}
        if data is not None:
            headers["Content-Type"] = "application/json"
        for i in range(tries):
            try:
                status, hdrs, raw = self.send(method, API + path, headers, data)
            except OSError:
                self.sleep(2 ** i)
                continue
            try:
                out = json.loads(raw) if raw else None
            except ValueError:
                out = None
            if status == 429 and not wait:      # the caller would rather try again later than hold its loop
                raise HttpError(429, out)
            if status == 429:
                self.sleep(float((out or {}).get("retry_after") or 1) + 0.1)
                continue
            if status >= 500:
                self.sleep(2 ** i)
                continue
            if status >= 400:
                raise HttpError(status, out)
            if (hdrs.get("X-RateLimit-Remaining") or hdrs.get("x-ratelimit-remaining")) == "0":
                self.sleep(float(hdrs.get("X-RateLimit-Reset-After") or hdrs.get("x-ratelimit-reset-after") or 1))
            return out
        raise HttpError(0, "Discord did not answer")

    def post(self, channel: str, content: str | None = None, embeds: list | None = None) -> dict:
        body = {"allowed_mentions": {"parse": []}}
        if content:
            body["content"] = content[:MSG_MAX]
        if embeds:
            body["embeds"] = embeds[:10]
        return self.call("POST", f"/channels/{channel}/messages", body)

    def edit(self, channel: str, msg: str, content: str | None = None, embeds: list | None = None) -> dict:
        body = {"allowed_mentions": {"parse": []}, "content": (content or "")[:MSG_MAX]}
        if embeds is not None:
            body["embeds"] = embeds[:10]
        return self.call("PATCH", f"/channels/{channel}/messages/{msg}", body)


class App:
    """The laptop app's own API, with its own token (never the phone's)."""

    def __init__(self, url: str, token: str, send=_urlopen):
        self.url, self.token, self.send = url.rstrip("/"), token, send

    def call(self, method: str, path: str, body=None, timeout: float = 35):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {self.token}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        status, _, raw = self.send(method, self.url + path, headers, data)
        try:
            out = json.loads(raw) if raw else None
        except ValueError:
            out = None
        if status >= 400:
            raise HttpError(status, out)
        return out

    def up(self) -> bool:
        try:
            return (self.call("GET", "/health", timeout=5) or {}).get("service") == "geeg-laptop"
        except (HttpError, OSError):
            return False


# ---------------------------------------------------------------- files

def load_json(p: Path, default):
    """The file, else its .bak (a power cut can leave the newest write half done), else `default`."""
    for q in (p, p.with_name(p.name + ".bak")):
        try:
            return json.loads(q.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return default


def save_json(p: Path, d) -> None:
    """Written to the disk itself (flush + fsync) and swapped in whole; the last good copy stays as .bak."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write(json.dumps(d, indent=1))
        f.flush()
        os.fsync(f.fileno())
    try:
        json.loads(p.read_text(encoding="utf-8"))      # only a file that still reads becomes the backup
        os.replace(p, p.with_name(p.name + ".bak"))
    except (OSError, ValueError):
        pass
    os.replace(tmp, p)


def trace_dir() -> Path:
    return Path(os.environ.get("GEEG_CRASH_DIR") or ROOT)


def last_trace_row(d: Path | None = None) -> tuple[dict | None, float | None]:
    """The crash trace's newest line as a dict, and its age in seconds (from the file's change time)."""
    p = (d or trace_dir()) / "crash_trace.csv"
    try:
        size = p.stat().st_size
        with p.open("rb") as f:
            f.seek(max(0, size - 4096))
            tail = f.read().decode("utf-8", "replace").splitlines()
        age = time.time() - p.stat().st_mtime
    except OSError:
        return None, None
    import crashlog
    rows = [r for r in csv.reader(tail[1:] if size > 4096 else tail) if r and r[0] != "time"]
    return (dict(zip(crashlog.FIELDS, rows[-1])) if rows else None), age


def new_events(offset: int, d: Path | None = None) -> tuple[list[str], int]:
    """Lines added to crash_events.log since `offset` (a byte count); starts again if the file was rotated."""
    p = (d or trace_dir()) / "crash_events.log"
    try:
        size = p.stat().st_size
        if size < offset:
            offset = 0
        with p.open("rb") as f:
            f.seek(offset)
            raw = f.read(256 * 1024)
    except OSError:
        return [], offset
    keep = raw[: raw.rfind(b"\n") + 1]
    return [ln for ln in keep.decode("utf-8", "replace").splitlines() if ln.strip()], offset + len(keep)


# ---------------------------------------------------------------- the bridge

class Bridge:
    def __init__(self, cfg: dict, discord: Discord, app: App, state_path: Path, outbox: Path | None = None, now=time.time):
        self.cfg, self.dc, self.app, self.state_path, self.now = cfg, discord, app, state_path, now
        self.state = load_json(state_path, {})
        self.owners = {str(x) for x in cfg.get("owner_ids") or []}
        self.pending = Pending(now)
        self.outbox = outbox or (ROOT / "discord" / "outbox")
        self.split_inbox = ROOT / "split" / "inbox"      # the nonstop test loop reads its commands here
        self.lock = threading.Lock()

    def save(self):
        with self.lock:
            if not getattr(self, "owns_docs", False):      # docs2 is written by the one-off `docs` run, never by the loop:
                disk = load_json(self.state_path, {})      # keep what that run saved instead of an older copy
                if isinstance(disk, dict) and "docs2" in disk:
                    self.state["docs2"] = disk["docs2"]
            save_json(self.state_path, self.state)

    def ch(self, name: str) -> str | None:
        return (self.state.get("channels") or {}).get(name)

    # ---------- setup: one category and its channels, only added, never edits others
    def setup(self, device_ids: list[str]) -> dict:
        guild = str(self.cfg["guild_id"])
        have = {c["id"]: c for c in self.dc.call("GET", f"/guilds/{guild}/channels") or []}
        meu = self.dc.call("GET", "/users/@me") or {}
        me = meu.get("id")
        icon = HERE / "geeg-bot.png"
        if me and not meu.get("avatar") and icon.exists():      # Geeg's icon as the bot's picture, once
            import base64
            try:
                self.dc.call("PATCH", "/users/@me", {"avatar": "data:image/png;base64," + base64.b64encode(icon.read_bytes()).decode()})
            except HttpError as e:
                print("could not set the bot's picture:", e, flush=True)
        over = []
        if self.cfg.get("private", True):      # only cfg and the bot see the category: VIEW_CHANNEL (1024) + SEND (2048) + HISTORY (65536)
            allow = str(1024 | 2048 | 65536 | 16384 | 8192)      # + embed links, manage messages (pins)
            over = [{"id": guild, "type": 0, "deny": "1024", "allow": "0"}] + \
                   [{"id": o, "type": 1, "allow": allow, "deny": "0"} for o in sorted(self.owners) + ([me] if me else [])]
        cat = next((c for c in have.values() if c.get("type") == 4 and c["name"].lower() == CATEGORY.lower()), None) or \
            self.dc.call("POST", f"/guilds/{guild}/channels", {"name": CATEGORY, "type": 4, "permission_overwrites": over})
        chans = dict(self.state.get("channels") or {})
        self.state.setdefault("made", [])
        if not self.state.get("layout"):      # the first layout kept no list of what it made: its channels were all the bridge's
            self.state["made"] += [v for k, v in chans.items() if OBSOLETE.match(k)]
        self.state["layout"] = 2
        byid = {c["id"]: c for c in have.values()}
        made, renamed, removed = [], [], []
        for key, (name, typ, topic) in LAYOUT.items():
            c = byid.get(chans.get(key) or "")
            if c is None:      # already there by its name in this category (or the first layout's name), else made
                c = next((x for x in have.values() if x.get("parent_id") == cat["id"] and x["name"] in (name, OLD_NAMES.get(key))
                          and x.get("type") == typ), None)
            if c is not None and c.get("type") != typ:
                c = None
            if c is None:
                body = {"name": name, "type": typ, "topic": topic, "parent_id": cat["id"]}
                if typ == FORUM:
                    body["default_auto_archive_duration"] = 10080
                c = self.dc.call("POST", f"/guilds/{guild}/channels", body)
                made.append(name)
                self.state.setdefault("made", []).append(c["id"])
            elif c["name"] != name:
                self.dc.call("PATCH", f"/channels/{c['id']}", {"name": name, "topic": topic})
                renamed.append(name)
            chans[key] = c["id"]
        # the first layout's per-device text channels: removed only when the bridge made them and they are still empty
        for x in list(have.values()):
            if x.get("parent_id") == cat["id"] and x.get("type") == TEXT and OBSOLETE.match(x["name"]):
                mine = x["id"] in (self.state.get("made") or [])
                if mine and not (self.dc.call("GET", f"/channels/{x['id']}/messages?limit=1") or []):
                    self.dc.call("DELETE", f"/channels/{x['id']}")
                    removed.append(x["name"])
        chans = {k: v for k, v in chans.items() if k in LAYOUT}
        self.state.update(channels=chans, category=cat["id"])
        self.save()
        self.find_threads(["N30"] + list(device_ids))
        for wid in ["N30"] + [w for w in device_ids if w.upper() != "N30"]:
            self.thread_for(f"dev:{wid}", "devices", self.title(wid),
                            [{"title": self.title(wid), "color": BLUE,
                              "description": f"Log of {wid}: task changes, test-farm and eval lines. Format: time LEVEL source event key=value."
                              + ("\nThe N30 shows where each request went, never what was asked." if wid.upper() == "N30" else "")}])
        self.retitle()
        return {"category": cat["id"], "made": made, "renamed": renamed, "removed": removed, "channels": len(chans)}

    def server_map(self) -> list[dict]:
        """Every channel of the server: name, type, category. Read only."""
        chans = self.dc.call("GET", f"/guilds/{self.cfg['guild_id']}/channels") or []
        cats = {c["id"]: c["name"] for c in chans if c.get("type") == 4}
        return [{"name": c["name"], "type": c.get("type"), "category": cats.get(c.get("parent_id") or ""), "id": c["id"]}
                for c in sorted(chans, key=lambda c: (cats.get(c.get("parent_id") or "", ""), c.get("position", 0)))]

    def organize(self, plan: dict) -> dict:
        """cfg's server as one category per development: plan = {"📦 POGOBOX": ["channel", ...], ...}. Makes a missing
        category and moves the named channels into it. Never deletes, renames or changes anything else."""
        guild = str(self.cfg["guild_id"])
        chans = self.dc.call("GET", f"/guilds/{guild}/channels") or []
        cats = {c["name"]: c for c in chans if c.get("type") == 4}
        moved, made, missing = [], [], []
        for cat_name, names in plan.items():
            cat = cats.get(cat_name)
            if cat is None:
                cat = cats[cat_name] = self.dc.call("POST", f"/guilds/{guild}/channels", {"name": cat_name, "type": 4})
                made.append(cat_name)
            for n in names:
                c = next((x for x in chans if x["name"] == n and x.get("type") != 4), None)
                if c is None:
                    missing.append(n)
                elif c.get("parent_id") != cat["id"]:
                    self.dc.call("PATCH", f"/channels/{c['id']}", {"parent_id": cat["id"], "lock_permissions": False})
                    moved.append(f"{n} → {cat_name}")
        return {"made": made, "moved": moved, "missing": missing}

    def title(self, wid: str) -> str:
        if not hasattr(self, "_phones"):
            self._phones = phone_names()
        return device_title(wid, (self.state.get("models") or {}).get(wid), self._phones)

    def retitle(self, devices: list[dict] | None = None) -> list[str]:
        """Device threads follow their phone and model: renamed when the model changes (rare, so Discord's 2 renames
        per 10 minutes is never in the way). Returns the new titles."""
        if devices is not None:
            self.state["models"] = {d["id"]: d.get("model") for d in devices if d.get("id")}
        titles = self.state.setdefault("thread_titles", {})
        out = []
        if time.time() < float(self.state.get("retitle_after") or 0):
            return out
        for key, tid in (self.state.get("threads") or {}).items():
            want = self.title(key.split(":", 1)[1])
            if titles.get(tid) != want:
                try:
                    self.dc.call("PATCH", f"/channels/{tid}", {"name": want}, wait=False)
                    self.dc.edit(tid, tid, None, [{"title": want, "color": BLUE, "description":
                                 f"Log of {key.split(':', 1)[1]}: task changes, test-farm and eval lines. "
                                 "Format: time LEVEL source event key=value."}])
                    titles[tid] = want
                    out.append(want)
                except HttpError as e:
                    if e.status == 429:      # Discord's 2 renames per 10 min: skip, the logs keep flowing, try later
                        self.state["retitle_after"] = time.time() + float((e.body or {}).get("retry_after") or 600)
                        break
        self.save()
        return out

    def find_threads(self, device_ids: list[str]) -> int:
        """Lost state (a power cut): the device threads already in the forum are found again by name ("P3 · ...",
        or the older "P3 log ..."), so nothing is made twice."""
        forum = self.ch("devices")
        known = self.state.setdefault("threads", {})
        if not forum:
            return 0
        found = []
        try:
            act = self.dc.call("GET", f"/guilds/{self.cfg['guild_id']}/threads/active") or {}
            found += [t for t in act.get("threads") or [] if t.get("parent_id") == forum]
            arc = self.dc.call("GET", f"/channels/{forum}/threads/archived/public?limit=100") or {}
            found += arc.get("threads") or []
        except HttpError:
            return 0
        n = 0
        for wid in device_ids:
            key = f"dev:{wid}"
            if known.get(key):
                continue
            t = next((t for t in found if re.match(rf"^{re.escape(wid)}( ·| log\b)", t.get("name") or "")), None)
            if t:
                known[key] = t["id"]
                self.state.setdefault("thread_titles", {})[t["id"]] = t["name"]
                n += 1
        self.save()
        return n

    def thread_for(self, key: str, forum: str, title: str, first: list[dict] | None = None) -> str | None:
        """A forum post (a thread) kept by key: made once with a first card, found again by its id after that."""
        threads_ = self.state.setdefault("threads", {})
        if threads_.get(key):
            return threads_[key]
        chan = self.ch(forum)
        if not chan:
            return None
        msg = {"embeds": first or [{"title": title, "color": BLUE}], "allowed_mentions": {"parse": []}}
        t = self.dc.call("POST", f"/channels/{chan}/threads", {"name": title[:100], "auto_archive_duration": 10080, "message": msg})
        threads_[key] = t["id"]
        self.save()
        return t["id"]

    # ---------- the live panel: two messages edited in place
    def panel(self) -> None:
        chan = self.ch("geeg-status")
        if not chan:
            return
        up = self.app.up()
        devices, tokens = [], None
        if up:
            try:
                devices = self.app.call("GET", "/devices") or []
            except (HttpError, OSError):
                devices = []
            try:
                day = time.time() - (time.time() % 86400)
                tokens = (self.app.call("GET", f"/tokens?since={day:.0f}") or {}).get("groups")
            except (HttpError, OSError):
                tokens = None
        if devices:
            self.retitle(devices)
        row, age = last_trace_row()
        msgs = {"health": [health_embed(row, up, age, tokens)], "board": [board_embed(devices)]}
        ids = self.state.setdefault("panel", {})
        if not ids.get("health") or not ids.get("board"):      # lost state: the pinned cards are found again
            try:
                for m in self.dc.call("GET", f"/channels/{chan}/pins") or []:
                    t = ((m.get("embeds") or [{}])[0].get("title") or "")
                    if t.startswith("🖥️ Laptop") and not ids.get("health"):
                        ids["health"] = m["id"]
                    elif t.startswith("📟 Devices") and not ids.get("board"):
                        ids["board"] = m["id"]
            except HttpError:
                pass
        for key, embeds in msgs.items():
            if ids.get(key):
                try:
                    self.dc.edit(chan, ids[key], None, embeds)
                    continue
                except HttpError as e:
                    if e.status != 404:      # deleted by hand: post a new one
                        raise
            ids[key] = self.dc.post(chan, None, embeds)["id"]
            try:
                self.dc.call("PUT", f"/channels/{chan}/pins/{ids[key]}")
            except HttpError:
                pass
        self.save()

    # ---------- logs
    def own_messages(self, chan: str, me: str, limit: int = 2000) -> list[dict]:
        """The bot's own messages in a channel or thread, newest first (pages of 100)."""
        out, before = [], None
        while len(out) < limit:
            page = self.dc.call("GET", f"/channels/{chan}/messages?limit=100" + (f"&before={before}" if before else "")) or []
            if not page:
                break
            out += [m for m in page if str((m.get("author") or {}).get("id")) == me]
            before = page[-1]["id"]
            if len(page) < 100:
                break
        return out

    def delete_many(self, chan: str, ids: list[str]) -> int:
        """Bulk delete for messages under 14 days old (2 to 100 at a time), one by one for the rest."""
        young = [i for i in ids if (time.time() * 1000 - ((int(i) >> 22) + 1420070400000)) < 13.5 * 86400 * 1000]
        old = [i for i in ids if i not in young]
        n = 0
        for k in range(0, len(young), 100):
            part = young[k:k + 100]
            if len(part) == 1:
                old += part
                continue
            self.dc.call("POST", f"/channels/{chan}/messages/bulk-delete", {"messages": part})
            n += len(part)
        for i in old:
            try:
                self.dc.call("DELETE", f"/channels/{chan}/messages/{i}")
                n += 1
            except HttpError:
                pass
        return n

    def tidy(self) -> dict:
        """Clears what older formats left: the bot's own log posts that are not standard log lines, old thread titles and
        first cards, and empty categories (not ticket ones). Nothing written by a person or another bot is touched."""
        me = str((self.dc.call("GET", "/users/@me") or {}).get("id"))
        out = {"messages": 0, "categories": []}
        logs = [self.ch("laptop-console")] + list((self.state.get("threads") or {}).values())
        for chan in [c for c in logs if c]:
            stale = [m["id"] for m in self.own_messages(chan, me)
                     if m["id"] != chan and not LOG_LINE.match(m.get("content") or "")]      # a thread's first card stays
            out["messages"] += self.delete_many(chan, stale) if stale else 0
        for key, tid in (self.state.get("threads") or {}).items():      # first cards with the plain title
            wid = key.split(":", 1)[1]
            title = self.title(wid)
            try:
                self.dc.edit(tid, tid, None, [{"title": title, "color": BLUE, "description":
                             f"Log of {wid}: task changes, test-farm and eval lines. Format: time LEVEL source event key=value."}])
            except HttpError:
                pass
        chans = self.dc.call("GET", f"/guilds/{self.cfg['guild_id']}/channels") or []
        used = {c.get("parent_id") for c in chans if c.get("type") != 4}
        for c in chans:
            if c.get("type") == 4 and c["id"] not in used and c["name"].lower() not in KEEP_EMPTY and c["id"] != self.state.get("category"):
                self.dc.call("DELETE", f"/channels/{c['id']}")
                out["categories"].append(c["name"])
        self.state["log_format"] = LOG_FORMAT
        self.save()
        return out

    def post_lines(self, chan: str | None, lines: list[str]) -> int:
        if not chan or not lines:
            return 0
        n = 0
        for msg in code_chunks(lines):
            self.dc.post(chan, msg)
            n += 1
        return n

    def tokens(self, since: float, until: float, by: str) -> dict:
        """{group: {"prompt", "completion"}} from the app's token log (GET /tokens); {} when it can't be read."""
        try:
            got = self.app.call("GET", f"/tokens?since={since:.0f}&until={until:.0f}&by={by}") or {}
        except (HttpError, OSError):
            return {}
        return {str(g.get(by)): g for g in got.get("groups") or []}

    def post_cards(self, chan: str | None, rows: list[tuple[float, str, str]], title: str = "") -> int:
        """The console style cfg kept (12:59Z): coloured ```ansi lines, in plain words."""
        return self.post_lines(chan, console_lines(rows))

    def logs(self) -> dict:
        cur = self.state.setdefault("cursors", {})
        sent = {}
        evs, off = new_events(int(cur.get("events") or 0))
        if "events" not in cur:      # first run: start from now, not from the whole history
            evs = []
        mem = self.state.setdefault("console_mem", {})
        rows = []
        for e in evs[-60:]:
            m = re.match(r"^(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d)\S*\s+(.*)$", e)
            at = time.mktime(time.strptime(m.group(1).replace("T", " "), "%Y-%m-%d %H:%M:%S")) if m else None
            what = m.group(2) if m else e
            began = mem.get("answer")
            line, lvl = say_event(what, mem, bool(self.cfg.get("show_n30_text")), at)
            if what.endswith(" finished") and began and at:      # what that answer cost, from the laptop's token log
                line += tok_words(self.tokens(began - 1, at + 5, "brain").get("L1"))
            rows.append((at or 0, line, lvl))
        sent["laptop-console"] = self.post_cards(self.ch("laptop-console"), rows, "🖥️ Laptop")
        cur["events"] = off
        try:
            devices = self.app.call("GET", "/devices") or []
        except (HttpError, OSError):
            self.save()
            return sent
        for d in devices:
            wid = str(d.get("id"))
            chan = self.thread_for(f"dev:{wid}", "devices", self.title(wid))
            if not chan:
                continue
            fk, lk = f"feed:{wid}", f"log:{wid}"
            first = fk not in cur
            feed = self.app.call("GET", f"/devices/{wid}/feed?after={int(cur.get(fk) or 0)}") or []
            log = self.app.call("GET", f"/devices/{wid}/log?after={float(cur.get(lk) or 0)}") or []
            if first:      # start from now on the first run
                cur[fk] = max([r["id"] for r in feed] or [0])
                cur[lk] = max([r["at"] for r in log] or [self.now()])
                continue
            rows = [(r.get("at") or 0, *say_feed(r, wid)) for r in feed]
            done = [r for r in log if r.get("to") == "completed"]
            per_task = self.tokens(min(r["at"] for r in done) - 3600, max(r["at"] for r in done) + 5, "task") if done else {}
            for r in log:
                line, lvl = say_log(r, wid)
                if r.get("to") == "completed":
                    line += tok_words(per_task.get(str(r.get("task"))))
                rows.append((r.get("at") or 0, line, lvl))
            sent[chan] = self.post_cards(chan, sorted(rows, key=lambda x: x[0])[-80:], f"📟 {wid}")
            if feed:
                cur[fk] = max(r["id"] for r in feed)
            if log:
                cur[lk] = max(r["at"] for r in log)
        chan = self.thread_for("dev:N30", "devices", self.title("N30"))
        if chan:
            try:
                rows = (self.app.call("GET", "/hub/log?limit=50&source=n30") or {}).get("rows") or []
            except (HttpError, OSError):
                rows = []
            # a line is posted once it has ended (ok set) so it shows how it went; at most a day back
            last = int(cur.get("hub") or 0)
            done = sorted((r for r in rows if r.get("id", 0) > last and (r.get("ok") is not None or self.now() - (r.get("at") or 0) > 600)),
                          key=lambda r: r["id"])
            if "hub" not in cur:
                cur["hub"] = max([r["id"] for r in rows] or [0])
            else:
                open_ = [r["id"] for r in rows if r.get("id", 0) > last and r not in done]
                take = [r for r in done if not open_ or r["id"] < min(open_)]
                sent["device-n30"] = self.post_cards(chan, [(r.get("at") or 0, *say_hub(r, bool(self.cfg.get("show_n30_text")))) for r in take],
                                                     "📱 N30")
                if take:
                    cur["hub"] = take[-1]["id"]
        self.save()
        return sent

    # ---------- outbox and docs
    def links(self, md: str) -> str:
        """<#geeg-status> in a doc becomes a real channel link once setup has made the channel."""
        chans = self.state.get("channels") or {}
        return re.sub(r"<#([a-z0-9-]+)>", lambda m: f"<#{chans[m.group(1)]}>" if m.group(1) in chans else f"#{m.group(1)}", md)

    def post_file(self, path: Path, channel: str | None = None) -> int:
        md = clean(path.read_text(encoding="utf-8"), 200000, personal_ok=True, fences_ok=True)
        name = path.name.lower()
        target = channel or ("reports" if name.startswith("report") else "geeg-dev" if name.startswith("dev")
                             else "updates" if name.startswith("update") else "docs")
        if not self.ch(target):
            raise RuntimeError(f"no {target} channel yet: run setup")
        title = next((ln.lstrip("#").strip() for ln in md.splitlines() if ln.startswith("# ")), path.stem)
        packs = [report_embeds(md)[i:i + 10] for i in range(0, len(report_embeds(md)), 10)] if target == "reports" \
            else doc_cards(self.links(md))
        if LAYOUT[target][1] == FORUM:      # a new thread in the forum
            t = self.dc.call("POST", f"/channels/{self.ch(target)}/threads",
                             {"name": title[:100], "auto_archive_duration": 10080,
                              "message": {"embeds": packs[0], "allowed_mentions": {"parse": []}}})
            for p in packs[1:]:
                self.dc.post(t["id"], None, p)
        else:
            for p in packs:
                self.dc.post(self.ch(target), None, p)
        return sum(len(p) for p in packs)

    def drain_outbox(self) -> int:
        n = 0
        if not self.outbox.is_dir():
            return 0
        for p in sorted(self.outbox.glob("*.md")):
            why = held_reason(p)
            if why:      # cfg 19:46Z: only full batch reports go to Discord; requests are asked in chat
                (self.outbox / "held").mkdir(exist_ok=True)
                os.replace(p, self.outbox / "held" / f"{time.strftime('%Y%m%d-%H%M%S')}-{p.name}")
                print("outbox: held", p.name, "-", why, flush=True)
                continue
            try:
                self.post_file(p)
            except (HttpError, RuntimeError, OSError) as e:
                print("outbox:", p.name, e, flush=True)
                continue
            (self.outbox / "sent").mkdir(exist_ok=True)
            os.replace(p, self.outbox / "sent" / f"{time.strftime('%Y%m%d-%H%M%S')}-{p.name}")
            n += 1
        return n

    def docs(self, folder: Path, branch: str = "main") -> dict:
        """docs/discord/*.md as cards: 01-welcome* in #start-here (pinned), every other doc its own thread in the docs
        forum. A doc that keeps its number of messages is edited in place; else its messages are posted again."""
        if not self.ch("docs") or not self.ch("start-here"):
            raise RuntimeError("no docs channels yet: run setup")
        self.owns_docs = True
        disk = load_json(self.state_path, {})
        if isinstance(disk, dict) and disk.get("docs2"):
            self.state["docs2"] = disk["docs2"]
        posted = self.state.setdefault("docs2", {})
        out = {}
        for p in sorted(folder.glob("*.md")):
            rel = p.relative_to(HERE.parent.parent).as_posix() if HERE.parent.parent in p.parents else p.name
            md = self.links(clean(p.read_text(encoding="utf-8"), 200000, personal_ok=True, fences_ok=True))
            packs = doc_cards(md, f"{REPO}/blob/{branch}/{rel}", branch)
            title = packs[0][0].get("title", p.stem)
            old = posted.get(p.name) or {}
            welcome = p.name.startswith("01-welcome")
            if old.get("msgs") and len(old["msgs"]) == len(packs):
                for mid, pk in zip(old["msgs"], packs):
                    self.dc.edit(old["chan"], mid, None, pk)
                out[p.name] = "edited"
                continue
            if welcome or not old.get("chan"):
                for mid in old.get("msgs") or []:
                    if mid != old.get("chan"):
                        try:
                            self.dc.call("DELETE", f"/channels/{old['chan']}/messages/{mid}")
                        except HttpError:
                            pass
            if welcome:
                chan = self.ch("start-here")
                ids = [self.dc.post(chan, None, pk)["id"] for pk in packs]
                try:
                    self.dc.call("PUT", f"/channels/{chan}/pins/{ids[0]}")
                except HttpError:
                    pass
            elif old.get("chan"):      # the doc's thread stays; its first card is edited, the rest posted again
                chan = old["chan"]
                self.dc.edit(chan, chan, None, packs[0])
                for mid in old["msgs"][1:]:
                    try:
                        self.dc.call("DELETE", f"/channels/{chan}/messages/{mid}")
                    except HttpError:
                        pass
                ids = [chan] + [self.dc.post(chan, None, pk)["id"] for pk in packs[1:]]
            else:
                t = self.dc.call("POST", f"/channels/{self.ch('docs')}/threads",
                                 {"name": re.sub(r"^\W+", "", title)[:100] or p.stem, "auto_archive_duration": 10080,
                                  "message": {"embeds": packs[0], "allowed_mentions": {"parse": []}}})
                chan = t["id"]
                ids = [chan] + [self.dc.post(chan, None, pk)["id"] for pk in packs[1:]]
            posted[p.name] = {"chan": chan, "msgs": ids}
            out[p.name] = f"posted {len(packs)}"
            self.save()
        self.save()
        return out

    # ---------- steering
    def steer_poll(self) -> int:
        chan = self.ch("steer")
        if not chan:
            return 0
        cur = self.state.setdefault("cursors", {})
        after = cur.get("steer")
        msgs = self.dc.call("GET", f"/channels/{chan}/messages?limit=50" + (f"&after={after}" if after else "")) or []
        msgs = sorted(msgs, key=lambda m: int(m["id"]))
        if after is None:      # first run: only messages from now on
            cur["steer"] = msgs[-1]["id"] if msgs else "0"
            self.save()
            return 0
        n = 0
        for m in msgs:
            cur["steer"] = m["id"]
            a = m.get("author") or {}
            if a.get("bot") or m.get("webhook_id") or str(a.get("id")) not in self.owners:
                continue      # only cfg's own account is obeyed
            self.save()
            try:
                self.handle(chan, m)
            except (HttpError, OSError) as e:
                self.reply(chan, m, f"⚠️ That didn't go through: {clean(str(e), 300)}")
            n += 1
        self.save()
        return n

    def reply(self, chan: str, m: dict, content: str | None = None, embeds: list | None = None):
        body = {"allowed_mentions": {"parse": []}, "message_reference": {"message_id": m["id"], "fail_if_not_exists": False}}
        if content:
            body["content"] = content[:MSG_MAX]
        if embeds:
            body["embeds"] = embeds
        return self.dc.call("POST", f"/channels/{chan}/messages", body)

    def handle(self, chan: str, m: dict):
        content = m.get("content") or ""
        if not content.strip():
            return self.reply(chan, m, "I got an empty message. If you typed something, the bot needs **Message Content** "
                                       "switched on in the Discord developer portal (Bot → Privileged Gateway Intents).")
        cmd = parse(content)
        if cmd["cmd"] == "help":
            return self.reply(chan, m, HELP)
        if cmd["cmd"] == "error":
            return self.reply(chan, m, "❔ " + cmd["error"])
        if cmd["cmd"] == "status":
            return self.reply(chan, m, None, [board_embed(self.app.call("GET", "/devices") or [])])
        if cmd["cmd"] == "confirm":
            got = self.pending.take(cmd.get("code") or "")
            if not got:
                return self.reply(chan, m, "⌛ No command waits for that code (they lapse after 60 s). Send the command again.")
            return self.run(chan, m, got, confirmed=True)
        return self.run(chan, m, cmd)

    def run(self, chan: str, m: dict, cmd: dict, confirmed: bool = False):
        c, dev, text = cmd["cmd"], cmd.get("device"), cmd.get("text") or ""
        if c in ("ask", "steer") and not confirmed and RISKY.search(text):
            code = self.pending.add(cmd)
            return self.reply(chan, m, f"🛑 This asks for an action (call, message, send, delete, pay, buy or install).\n"
                                       f"Reply `confirm {code}` within 60 s to go ahead.")
        if c == "loop":
            return self.reply(chan, m, self.loop_cmd(cmd["op"], cmd.get("id")))
        if c == "stop":
            self.app.call("POST", f"/devices/{dev}/tests", {"stop": True})
            return self.reply(chan, m, f"⏹️ Told the test run on **{dev}** to stop after the case it's on.")
        if c in ("hold", "free"):
            self.app.call("POST", f"/devices/{dev}/hold", {"on": c == "hold"})
            return self.reply(chan, m, f"{'⏸️' if c == 'hold' else '▶️'} **{dev}** is {'on hold: no new work' if c == 'hold' else 'back in the queue'}.")
        if c == "steer":
            doing = next((d.get("doing") for d in self.app.call("GET", "/devices") or [] if d.get("id") == dev), None)
            if not doing:
                return self.reply(chan, m, f"💤 **{dev}** isn't writing anything now. Use `ask {dev} …` for a new task.")
            try:
                self.app.call("POST", f"/devices/{dev}/steer", {"text": text, "task": doing["task"]})
            except HttpError as e:
                return self.reply(chan, m, "↩️ " + clean((e.body or {}).get("error") if isinstance(e.body, dict) else str(e), 400, personal_ok=True))
            return self.reply(chan, m, f"🧭 Note sent to **{dev}**, task #{doing['task']}. It rewrites its answer with it; watch <#{(self.state.get('threads') or {}).get('dev:' + dev) or chan}>.")
        if c == "approve":      # a hand-off Geeg itself held for a yes, and cfg confirmed it
            hid = cmd["hid"]
            self.app.call("POST", f"/tasks/{hid[1:]}/approve", {})
            sent = self.reply(chan, m, f"✅ Approved `{hid}`. Geeg is on it.")
            threading.Thread(target=self.follow, args=(chan, sent, hid, "queued"), daemon=True).start()
            return sent
        if c == "ask" and dev == "geeg":
            r = self.app.call("POST", "/handoff", {"text": text, "swarm": "auto", "source": "discord", "max_tokens": 700,
                                                   "needs_approval": False})
            if r.get("error"):
                return self.reply(chan, m, "⚠️ " + clean(r["error"], 300, personal_ok=True))
            if r.get("state") == "awaiting_approval" and str(r.get("id", "")).startswith("t"):
                if confirmed:
                    return self.run(chan, m, {"cmd": "approve", "hid": r["id"]}, True)
                code = self.pending.add({"cmd": "approve", "hid": r["id"]})
                return self.reply(chan, m, f"🛑 Geeg wants a yes before it does this (`{r['id']}`).\n"
                                           f"Reply `confirm {code}` within 60 s to go ahead.")
            sent = self.reply(chan, m, f"🤔 Geeg is on it (`{r.get('id')}`, {r.get('state')}).")
            threading.Thread(target=self.follow, args=(chan, sent, r.get("id"), r.get("state")), daemon=True).start()
            return sent
        if c == "ask":
            try:
                r = self.app.call("POST", f"/devices/{dev}/steer", {"text": text})
            except HttpError as e:
                return self.reply(chan, m, "↩️ " + clean((e.body or {}).get("error") if isinstance(e.body, dict) else str(e), 400, personal_ok=True))
            sent = self.reply(chan, m, f"📨 Task #{r.get('task')} queued for **{dev}**.")
            threading.Thread(target=self.follow, args=(chan, sent, f"t{r.get('task')}", "queued"), daemon=True).start()
            return sent
        return self.reply(chan, m, "❔ I didn't understand that. Type `help`.")

    def loop_cmd(self, op: str, lid: str | None = None) -> str:
        """One command file for the test loop: C:\\Geeg\\split\\inbox\\<time>-<op>.json, written whole (tmp, then rename)."""
        body = {"cmd": op, "by": "discord"}
        if lid:
            body["id"] = lid
        self.split_inbox.mkdir(parents=True, exist_ok=True)
        name = f"{time.time_ns()}-{op}.json"
        tmp = self.split_inbox / (name + ".tmp")
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, self.split_inbox / name)
        said = {"play": "Told the test loop to play.", "pause": "Told the test loop to pause after the step it's on.",
                "stop": "Told the test loop to stop.", "status": "Asked the test loop for its status. It posts it here in Discord.",
                "yes": f"Sent your yes for `{lid}` to the test loop.", "no": f"Sent your no for `{lid}` to the test loop."}
        return said[op]

    def follow(self, chan: str, sent: dict, hid: str | None, state: str | None, limit_s: float = 1800):
        """Edits the reply as the hand-off moves, and posts the answer when it ends."""
        if not hid or not sent:
            return
        end = self.now() + limit_s
        while self.now() < end:
            try:
                v = self.app.call("GET", f"/handoff/{hid}?since={state or ''}&wait=25", timeout=40)
            except (HttpError, OSError):
                time.sleep(5)
                continue
            if not v:
                return
            state = v.get("state")
            if v.get("final"):
                who = v.get("worker") or "the swarm"
                if v.get("text"):
                    body = clean(v["text"], 3900, personal_ok=True)
                    emb = {"title": f"✅ {hid} · answered by {who}", "description": body, "color": GREEN, "timestamp": iso(self.now())}
                else:
                    emb = {"title": f"❌ {hid} · {state}", "description": clean(v.get("error") or "no answer", 1000, personal_ok=True),
                           "color": RED, "timestamp": iso(self.now())}
                try:
                    self.dc.edit(chan, sent["id"], None, [emb])
                except HttpError:
                    self.dc.post(chan, None, [emb])
                return
            try:
                self.dc.edit(chan, sent["id"], f"🤔 `{hid}` · {clean(v.get('progress') or state, 120)}")
            except HttpError:
                pass

    # ---------- the loop
    def loop(self, stop: threading.Event | None = None):
        stop = stop or threading.Event()
        if self.state.get("log_format") != LOG_FORMAT:      # a new format: tidy the old one's posts first (cfg's rule)
            try:
                print("tidied:", self.tidy(), flush=True)
            except Exception as e:
                print("tidy failed:", clean(str(e), 300), flush=True)
        last = {"panel": 0.0, "logs": 0.0, "steer": 0.0}
        while not stop.is_set():
            now = time.time()
            for key, every, fn in (("steer", STEER_S, self.steer_poll), ("panel", PANEL_S, self.panel),
                                   ("logs", LOGS_S, lambda: (self.logs(), self.drain_outbox()))):
                if now - last[key] >= every:
                    last[key] = now
                    try:
                        fn()
                    except Exception as e:      # one bad tick never stops the bridge
                        print(time.strftime("%H:%M:%S"), key, "failed:", clean(str(e), 300), flush=True)
            stop.wait(1)


TOKEN_RX = re.compile(r"[\w-]{23,30}\.[\w-]{6,7}\.[\w-]{27,45}")
CFG_NAMES = ("discord.json", "discord.json.txt", "discord.txt")


def read_cfg(root: Path | None = None) -> tuple[dict, Path | None]:
    """C:\\Geeg\\discord.json, also when Windows saved it as discord.json.txt or it isn't JSON: the token is found by its shape."""
    root = root or ROOT
    for name in CFG_NAMES:
        p = root / name
        if not p.exists():
            continue
        raw = p.read_text(encoding="utf-8-sig", errors="replace")
        try:
            cfg = json.loads(raw)
            if isinstance(cfg, dict):
                return cfg, p
        except ValueError:
            pass
        cfg = {}
        tok = TOKEN_RX.search(raw)
        if tok:
            cfg["bot_token"] = tok.group(0)
        for key in ("guild_id", "server_id", "server"):
            m = re.search(key + r"\W{0,4}(\d{15,21})", raw, re.I)
            if m:
                cfg["guild_id"] = m.group(1)
        m = re.search(r"(owner|user)(_?ids?)?\W{0,4}(\d{15,21})", raw, re.I)
        if m:
            cfg["owner_ids"] = [m.group(3)]
        return cfg, p
    return {}, None


def complete_cfg(cfg: dict, dc: "Discord") -> dict:
    """Fills what the token alone can tell: cfg's id (the owner of the bot's application) and the server (the only one
    the bot is in). Asks for the rest in words, never by printing the token."""
    cfg = dict(cfg)
    if not cfg.get("owner_ids"):
        app = dc.call("GET", "/oauth2/applications/@me") or {}
        team = (app.get("team") or {}).get("members") or []
        ids = [str(m["user"]["id"]) for m in team if m.get("user")] or ([str(app["owner"]["id"])] if app.get("owner") else [])
        if not ids:
            raise SystemExit("Couldn't tell whose bot this is: add \"owner_ids\": [\"<your Discord user id>\"] to discord.json.")
        cfg["owner_ids"] = ids
    if not cfg.get("guild_id"):
        gs = dc.call("GET", "/users/@me/guilds") or []
        if len(gs) != 1:
            names = ", ".join(g.get("name", "?") for g in gs) or "none yet"
            raise SystemExit(f"The bot is in {len(gs)} servers ({names}): invite it to exactly one, or add \"guild_id\".")
        cfg["guild_id"] = str(gs[0]["id"])
    cfg["owner_ids"] = [str(x) for x in cfg["owner_ids"]]
    cfg.setdefault("private", True)
    cfg.setdefault("show_n30_text", False)
    return cfg


def make(root: Path | None = None) -> Bridge:
    root = root or ROOT
    cfg, path = read_cfg(root)
    if not cfg.get("bot_token"):
        raise SystemExit(f"No bot token found in {root}\\discord.json (see docs/discord/04-setup.md).")
    dc = Discord(cfg["bot_token"])
    full = complete_cfg(cfg, dc)
    if full != cfg or path is None or path.name != "discord.json":
        save_json(root / "discord.json", full)      # stays on the laptop; the token is never printed
    keys = load_json(root / "laptop.json", {})
    token = os.environ.get("GEEG_SWARM_TOKEN") or keys.get("swarm_token") or keys.get("token")
    if not token:
        raise SystemExit("No app token: set GEEG_SWARM_TOKEN or check C:\\Geeg\\laptop.json (swarm_token).")
    return Bridge(full, dc, App(APP_URL, token), root / "discord_state.json")


TASK = "Geeg Discord bridge"


class _Tee:
    """The bridge's own log, however it was started (Startup shortcut, scheduled task, by hand): C:\\Geeg\\logs\\
    discord_bridge.log, cut to the newest half once it passes 2 MB, so a stop can always be traced."""

    def __init__(self, path: Path, keep: int = 2 * 2 ** 20):
        self.path, self.keep = path, keep
        path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, s: str):
        try:
            if self.path.exists() and self.path.stat().st_size > self.keep:
                data = self.path.read_bytes()[-self.keep // 2:]
                self.path.write_bytes(data)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(s.replace("\n", "\n" + time.strftime("%Y-%m-%d %H:%M:%S ")) if s.strip() else s)
        except OSError:
            pass
        return len(s)

    def flush(self):
        pass


def run_forever(make_bridge=None, sleep=time.sleep, tries: int | None = None) -> int:
    """`run`: one bridge at a time (127.0.0.1:8779), then it waits for the network, Discord and the laptop app instead of
    giving up, so a start at boot or right after a power cut always ends up running."""
    import socket
    one = socket.socket()
    try:
        one.bind(("127.0.0.1", int(os.environ.get("GEEG_DISCORD_LOCK_PORT") or 8779)))
    except OSError:
        print("a Discord bridge is already running", flush=True)
        return 0
    wait, n = 15, 0
    while True:
        n += 1
        try:
            b = (make_bridge or make)()
            if not set(LAYOUT) <= set(b.state.get("channels") or {}):      # a new channel in LAYOUT is made on start
                b.setup([d["id"] for d in b.app.call("GET", "/devices") or []])
            break
        except (SystemExit, HttpError, OSError, ValueError, KeyError) as e:
            print(f"not ready yet ({clean(str(e), 200)}); trying again in {wait} s", flush=True)
            if tries is not None and n >= tries:
                return 1
            sleep(wait)
            wait = min(wait * 2, 300)
    print("Geeg Discord bridge running", flush=True)
    b.loop()
    return 0


def install(run=None) -> list[str]:
    """Windows, no admin needed: a scheduled task that checks every 5 minutes, also on battery (after a power cut the
    laptop runs on battery) and with no time limit, plus a Startup-folder shortcut for the start at sign-in. A second
    start just leaves (the lock), so this only ever brings a stopped bridge back. No window shows."""
    import subprocess
    run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, creationflags=0x08000000 if os.name == "nt" else 0))
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
    script = HERE / "discord_bridge.py"
    ps = (f"$a = New-ScheduledTaskAction -Execute '{pyw}' -Argument '\"{script}\" run' -WorkingDirectory '{HERE}'; "
          "$t = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5); "
          "$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
          "-ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew -StartWhenAvailable; "
          f"Register-ScheduledTask -TaskName '{TASK}' -Action $a -Trigger $t -Settings $s -Force | Out-Null")
    r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps])
    out = [f"{TASK}: {'ok' if getattr(r, 'returncode', 1) == 0 else (getattr(r, 'stderr', '') or 'failed').strip()[:200]}"]
    lnk = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / f"{TASK}.lnk"
    ps2 = (f"$w = New-Object -ComObject WScript.Shell; $l = $w.CreateShortcut('{lnk}'); $l.TargetPath = '{pyw}'; "
           f"$l.Arguments = '\"{script}\" run'; $l.WorkingDirectory = '{HERE}'; $l.WindowStyle = 7; $l.Save()")
    r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps2])
    out.append(f"Startup shortcut: {'ok' if getattr(r, 'returncode', 1) == 0 else (getattr(r, 'stderr', '') or 'failed').strip()[:200]}")
    return out


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Geeg on Discord: live panel, device logs, docs, reports, steering.")
    ap.add_argument("what", choices=["run", "setup", "docs", "post", "map", "organize", "tidy", "install", "check"])
    ap.add_argument("file", nargs="?")
    ap.add_argument("channel", nargs="?")
    ap.add_argument("--branch", default=os.environ.get("GEEG_DOCS_BRANCH") or "claude/project-thread-5m2v38",
                    help="where the docs' GitHub links point (main once v1 is merged)")
    a = ap.parse_args(argv)
    if a.what == "run":
        if sys.stdout is None or Path(sys.executable).name.lower() == "pythonw.exe":
            sys.stdout = sys.stderr = _Tee(ROOT / "logs" / "discord_bridge.log")
        return run_forever()
    if a.what == "install":
        print("\n".join(install()))
        return 0
    b = make()
    if a.what == "setup":
        ids = [d["id"] for d in b.app.call("GET", "/devices") or []]
        print(b.setup(ids))
    elif a.what == "check":      # one made-up log line per device through the app's own feed, to see each thread post it
        for d in b.app.call("GET", "/devices") or []:
            b.app.call("POST", f"/devices/{d['id']}/feed", {"source": "farm", "kind": "log", "text": "discord log check"})
            print("asked", d["id"])
    elif a.what == "tidy":
        print(b.tidy())
    elif a.what == "map":
        for c in b.server_map():
            print(c["type"], repr(c["category"]), repr(c["name"]))
    elif a.what == "organize":      # C:\\Geeg\\discord_layout.json: {"category": ["channel", ...]}
        print(b.organize(load_json(Path(a.file) if a.file else ROOT / "discord_layout.json", {})))
    elif a.what == "docs":
        print(b.docs(HERE.parent.parent / "docs" / "discord", a.branch))
    elif a.what == "post":
        print("posted", b.post_file(Path(a.file), a.channel), "message(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
