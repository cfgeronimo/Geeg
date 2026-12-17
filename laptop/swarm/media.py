"""Films, music and HomeHub by voice, through the laptop app (docs/COMMANDS.md section 15). Standard library only.

    parse(text) -> (command, argument) | None       the fixed rule table, no model
    Media(get, save).run(command, argument) -> {"ok", "text", "command", "seconds"}
    Media.suggest() -> one line from HomeHub, or ""

Only play controls and reads. Each command is a fixed argument list run without a shell, hidden, with a time limit;
HomeHub is only ever read (GET /api/status and /api/jellyfin/home on 127.0.0.1). Nothing here can delete a Jellyfin
item or change HomeHub.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
MAX_ARG = 200
DEFAULTS = {"on": True, "suggest": True, "movie": r"C:\Tools\movie-play\movie.py",
            "spotify_python": r"C:\Tools\spotify-play\.venv\Scripts\python.exe", "spotify": r"C:\Tools\spotify-play\play.py",
            "hub": "http://127.0.0.1:8080"}
MOVIE_NOARG = ("pause", "resume", "stop", "restart", "mute", "unmute", "random", "now")
COMMANDS = tuple("movie." + c for c in MOVIE_NOARG + ("play", "skip", "back", "volume", "next")) + ("spotify.play", "hub.status", "hub.home")

_TV = r"(?:(?:on|to) (?:the )?(?:apple ?tv|tv|television|big screen))"
_FILM = r"(?:movie|film)"
_UNITS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
          "seventeen eighteen nineteen").split()
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_NUMW = (r"(?:(?:" + "|".join(_TENS) + r")(?:[ -](?:" + "|".join(_UNITS[1:10]) + r"))?|" + "|".join(sorted(_UNITS, key=len, reverse=True))
         + r"|a couple(?: of)?|a few|an?|half an?)")
_UNIT = r"(?:s|sec|secs|seconds?|m|min|mins|minutes?|h|hours?)"
_AMOUNT = (r"(?:(?:like|about|around|roughly|maybe|just) )?(\d+(?::\d\d){1,2}|\d+\s*" + _UNIT + r"?|" + _NUMW + r"\s+" + _UNIT
           + r"|" + _NUMW + r"(?= |$))")


def _digits(amount: str) -> str:
    """'five minutes' -> '5 minutes', 'twenty five seconds' -> '25 seconds', 'a minute' -> '1 minute', 'half a minute' -> '30 seconds'."""
    a = amount.strip()
    m = re.match(r"^half an? (minute|hour)s?$", a)
    if m:
        return "30 seconds" if m.group(1) == "minute" else "30 minutes"
    words = a.replace("-", " ").split()
    n, used = None, 0
    if words[:2] == ["a", "couple"]:
        n, used = 2, 2 + (words[2:3] == ["of"])
    elif words[:2] == ["a", "few"]:
        n, used = 3, 2
    elif words[0] in ("a", "an"):
        n, used = 1, 1
    elif words[0] in _TENS:
        n, used = _TENS[words[0]], 1
        if len(words) > 1 and words[1] in _UNITS[1:10]:
            n, used = n + _UNITS.index(words[1]), 2
    elif words[0] in _UNITS:
        n, used = _UNITS.index(words[0]), 1
    if n is None:
        return a
    rest = " ".join(words[used:])
    return f"{n} {rest}".strip()
_RULES = [
    (re.compile(rf"^(?:what(?:'s| is) (?:playing|on)(?: (?:right )?now)?(?: {_TV})?|what am i watching|what {_FILM} is (?:this|playing|on))$"), "movie.now", None),
    (re.compile(rf"^(?:pause|hold)(?: (?:the|this|my))?(?: {_FILM}| tv| it)?(?: {_TV})?$"), "movie.pause", None),
    (re.compile(rf"^(?:resume|unpause)(?: (?:the|this|my))?(?: {_FILM}| tv| it| playing)?(?: {_TV})?$|"
                rf"^(?:continue|keep playing)(?: (?:the|this|my))?(?: {_FILM}| tv)(?: {_TV})?$"), "movie.resume", None),
    (re.compile(rf"^(?:stop|turn off|end)(?: (?:the|this|my))?(?: {_FILM}| tv| it)(?: {_TV})?$"), "movie.stop", None),
    (re.compile(rf"^(?:restart|start over|start (?:the|this) {_FILM} (?:over|again)|play (?:it|the {_FILM}) from the (?:start|beginning))(?: (?:the|this) {_FILM})?$"), "movie.restart", None),
    (re.compile(r"^unmute(?: the)?(?: tv| movie| film| it)?$"), "movie.unmute", None),
    (re.compile(r"^mute(?: the)?(?: tv| movie| film| it)?$"), "movie.mute", None),
    (re.compile(rf"^(?:(?:set|turn|put) )?(?:the )?(?:tv|{_FILM}) volume (?:to |at )?(\d{{1,3}})(?: percent|%)?$"), "movie.volume", 1),
    (re.compile(rf"^(?:set|turn|put) (?:the )?volume (?:to |at )?(\d{{1,3}})(?: percent|%)? {_TV}$"), "movie.volume", 1),
    (re.compile(rf"^(?:skip|fast forward|go forward|jump)(?: ahead| forward)?(?: (?:by )?{_AMOUNT})?(?: (?:in|on) the {_FILM})?$"), "movie.skip", 1),
    (re.compile(rf"^(?:go back|rewind|back up|skip back(?:wards?)?)(?: (?:by )?{_AMOUNT})?(?: (?:in|on) the {_FILM})?$"), "movie.back", 1),
    (re.compile(rf"^(?:play|put on|pick|choose)(?: me)? (?:a |any |some )?random {_FILM}(?: {_TV})?$|^surprise me with a {_FILM}$"), "movie.random", None),
    (re.compile(r"^(?:play (?:the )?)?next episode(?: of (.+?))?(?: " + _TV + r")?$"), "movie.next", 1),
    (re.compile(rf"^(?:play|watch|put on|start) (?:the )?{_FILM} (.+?)(?: {_TV})?$"), "movie.play", 1),
    (re.compile(rf"^(?:watch|put on) (.+?)(?: {_TV})?$"), "movie.play", 1),
    (re.compile(rf"^(?:play|put|start) (.+?) {_TV}$"), "movie.play", 1),
    (re.compile(r"^(?:play|listen to|put on) (?:the )?(?:song|track|music) (.+?)(?: on spotify)?$"), "spotify.play", 1),
    (re.compile(r"^(?:play|listen to) (.+?) on spotify$"), "spotify.play", 1),
    (re.compile(r"^listen to (.+)$"), "spotify.play", 1),
    (re.compile(r"^play (?!a game\b|with\b|along\b|it safe\b|the role\b)(.+)$"), "spotify.play", 1),
    (re.compile(r"^(?:is|are) (?:the |my )?(?:media server|home ?hub|jelly ?fin|plex|movie server)s? (?:up|running|on|online|working|ok(?:ay)?|down)$|"
                r"^(?:media server|home ?hub|jelly ?fin) status$|^how(?:'s| is) the (?:media server|home ?hub)(?: doing)?$"), "hub.status", None),
    (re.compile(rf"^what(?:'s| is) new (?:on (?:the |my )?(?:media )?server|on jelly ?fin|to watch)$|^what (?:was|were|am) (?:i|we) watch(?:ing|in)(?: (?:last night|yesterday|earlier|before|last))?$|"
                rf"^(?:show |what(?:'s| is) in )?(?:my )?continue watching$|^what (?:should|can|could) (?:i|we) watch(?: tonight| now| next)?$|"
                rf"^(?:any )?new {_FILM}s?(?: on the server)?$"), "hub.home", None),
]


def parse(text: str) -> tuple[str, str | None] | None:
    """A media command said in plain words -> (command, argument). None when it is not one."""
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    t = re.sub(r"^(?:hey geeg[,.]? |geeg[,.]? |ok(?:ay)? |please |can you |could you |would you |go ahead and )+", "", t)
    t = re.sub(r"(?:[,.]? please| for me| now)?[.!?]*$", "", t).strip()
    if not t or len(t) > 160:
        return None
    for rx, cmd, grp in _RULES:
        m = rx.match(t)
        if m:
            arg = (m.group(grp) or "").strip() if grp else None
            if cmd in ("movie.play", "spotify.play") and (not arg or arg in ("it", "that", "this", "something", "music", "a song", "a movie", "a film")):
                return None                    # nothing named: the brain asks what cfg wants
            if cmd in ("movie.skip", "movie.back") and arg:
                arg = _digits(arg)
            if cmd == "spotify.play":
                arg = re.sub(r"\s+by\s+", " ", arg)
            return cmd, (arg or None)
    return None


def plain(cmd: str, ok: bool, out: str) -> str:
    """The tool's own sentence, with the fixes cfg can act on said in plain words."""
    line = next((ln.strip() for ln in reversed((out or "").strip().splitlines()) if ln.strip()), "")
    if "Traceback" in (out or ""):
        line = "It couldn't reach the service (a network error)."
    line = re.sub(r"^Error:\s*", "", line)
    low = line.lower()
    if not ok:
        if cmd.startswith("movie.") and "moonfin" in low and ("not" in low or "no " in low):
            return "Open Moonfin on the Apple TV first, then ask again."
        if cmd == "spotify.play" and ("can't see" in low or "cannot see" in low or "no active device" in low):
            return "Open Spotify on your iPhone, then ask again."
        if cmd == "spotify.play" and ("--login" in low or "401" in low):
            return "Spotify needs a new sign-in on the laptop before I can play music."
        return line or "That didn't work, and the tool gave no reason."
    return line or "Done."


def _names(node, keys: tuple, limit: int = 3) -> list[dict]:
    """Items under any key whose name contains one of `keys`, wherever HomeHub puts them: [{name, pos, year, show}]."""
    found = []

    def walk(n, hit):
        if len(found) >= limit:
            return
        if isinstance(n, dict):
            name = n.get("Name") or n.get("name") or n.get("title") or n.get("Title")
            if hit and isinstance(name, str) and name:
                ticks = (n.get("UserData") or {}).get("PlaybackPositionTicks") or n.get("position_ticks") or 0
                secs = n.get("position_s") or n.get("resume_s") or (ticks / 10_000_000 if ticks else 0)
                found.append({"name": name, "pos": int(secs or 0), "year": n.get("ProductionYear") or n.get("year"),
                              "show": n.get("SeriesName") or n.get("series")
                              or (n.get("subtitle") if str(n.get("type") or "").lower() == "episode" else "") or ""})
                return
            for k, v in n.items():
                walk(v, hit or any(x in str(k).lower() for x in keys))
        elif isinstance(n, list):
            for v in n:
                walk(v, hit)
    walk(node, False)
    return found


def _mins(s: int) -> str:
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{max(1, s // 60)} min"


class Media:
    def __init__(self, get=lambda: {}, save=lambda d: None, run=subprocess.run, fetch=None, python: str = sys.executable):
        self.get, self.save, self._run, self.python = get, save, run, python
        self.fetch = fetch or self._fetch
        self.last = {}

    def conf(self) -> dict:
        return {**DEFAULTS, **(self.get() or {})}

    def set(self, d: dict) -> dict:
        c = self.conf()
        for k in ("on", "suggest"):
            if k in d:
                c[k] = bool(d[k])
        self.save(c)
        return self.status()

    def status(self) -> dict:
        c = self.conf()
        return {"on": c["on"], "suggest": c["suggest"], "movie_tool": os.path.isfile(c["movie"]),
                "spotify_tool": os.path.isfile(c["spotify"]) and os.path.isfile(c["spotify_python"]), "last": self.last}

    def argv(self, cmd: str, arg: str | None) -> list[str]:
        """The exact argument list for a command. ValueError for anything not on the list."""
        c = self.conf()
        if cmd not in COMMANDS or cmd.startswith("hub."):
            raise ValueError("unknown command")
        arg = (arg or "").strip()
        if len(arg) > MAX_ARG or any(ord(ch) < 32 for ch in arg) or arg.startswith("-"):
            raise ValueError("bad argument")
        if cmd == "spotify.play":
            if not arg:
                raise ValueError("say which song")
            return [c["spotify_python"], c["spotify"], arg]
        verb = cmd[6:]
        base = [self.python, "-I", c["movie"], verb]
        if verb in MOVIE_NOARG:
            return base
        if verb == "play":
            if not arg:
                raise ValueError("say which film")
            return base + [arg]
        if verb == "volume":
            if not arg.isdigit() or not 0 <= int(arg) <= 100:
                raise ValueError("volume is 0 to 100")
            return base + [arg]
        if verb in ("skip", "back"):
            if arg and not re.fullmatch(r"\d+(?::\d\d){1,2}|\d+\s*[a-z]*", arg):
                raise ValueError("bad amount")
            m = re.fullmatch(r"(\d+)\s*([a-z]*)", arg) if arg else None
            if m:      # the tool takes 90, 5m or 1:02:03
                unit = m.group(2)[:1]
                arg = m.group(1) + ("m" if unit == "m" else "") if unit != "h" else str(int(m.group(1)) * 60) + "m"
            return base + ([arg] if arg else [])
        return base + ([arg] if arg else [])      # next ["show"]

    def _fetch(self, url: str, timeout: float = 6):
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=timeout) as r:
            return json.loads(r.read())

    def run(self, cmd: str, arg: str | None = None) -> dict:
        t0 = time.time()
        if not self.conf()["on"]:
            return self._done(cmd, False, "Media control is switched off in Settings.", t0)
        if cmd == "hub.status":
            return self._done(cmd, *self.hub_status(), t0)
        if cmd == "hub.home":
            return self._done(cmd, *self.hub_home(), t0)
        if cmd == "movie.volume" and (arg or "").isdigit() and int(arg) > 100:
            return self._done(cmd, False, "TV volume goes from 0 to 100.", t0)    # said, so the phone doesn't fall back to its own volume
        try:
            argv = self.argv(cmd, arg)
        except ValueError as e:
            return self._done(cmd, False, f"I can't do that: {e}.", t0)
        try:
            r = self._run(argv, capture_output=True, text=True, timeout=200 if cmd in ("movie.play", "movie.next", "movie.random") else 45,
                          creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return self._done(cmd, False, "Spotify didn't answer in time. It may need a new sign-in on the laptop." if cmd == "spotify.play"
                              else "The Apple TV didn't start playing in time.", t0)
        except OSError:
            return self._done(cmd, False, "That tool isn't installed on this laptop.", t0)
        ok = r.returncode == 0
        return self._done(cmd, ok, plain(cmd, ok, (r.stdout or "") if ok else ((r.stderr or "") or (r.stdout or ""))), t0)

    def _done(self, cmd: str, ok: bool, text: str, t0: float) -> dict:
        self.last = {"at": int(time.time()), "command": cmd, "ok": ok, "text": text[:200]}
        return {"ok": ok, "text": text, "command": cmd, "seconds": round(time.time() - t0, 1)}

    # ----- HomeHub, read only -----
    def hub_status(self) -> tuple[bool, str]:
        try:
            st = self.fetch(self.conf()["hub"] + "/api/status")
        except (OSError, ValueError):
            return False, "The media server isn't running on the laptop."
        bits = []
        for name in ("jellyfin", "adguard"):
            v = _find(st, name)
            if v is not None:
                up = v if isinstance(v, bool) else str(v.get("running", v.get("up", v.get("state", v.get("status", "")))) if isinstance(v, dict) else v).lower() \
                    in ("true", "running", "up", "ok", "online", "started")
                bits.append(f"{'Jellyfin' if name == 'jellyfin' else 'AdGuard'} is {'running' if up else 'not running'}")
        return True, ("HomeHub is up. " + ", ".join(bits) + "." if bits else "HomeHub is up.")

    def home(self) -> dict:
        data = self.fetch(self.conf()["hub"] + "/api/jellyfin/home")
        return {"resume": _names(data, ("resume", "continue")), "new": _names(data, ("latest", "new", "recent", "added"))}

    def hub_home(self) -> tuple[bool, str]:
        try:
            h = self.home()
        except (OSError, ValueError):
            return False, "I couldn't reach the media server."
        out = []
        if h["resume"]:
            out.append("You were watching " + ", ".join(self._label(i, True) for i in h["resume"]) + ".")
        if h["new"]:
            out.append("New on the server: " + ", ".join(self._label(i, False) for i in h["new"]) + ".")
        return True, " ".join(out) or "Nothing is waiting to be finished and nothing new was added."

    @staticmethod
    def _label(i: dict, pos: bool) -> str:
        name = (i["show"] + ": " if i["show"] and i["show"] != i["name"] else "") + i["name"]
        return name + (f" ({_mins(i['pos'])} in)" if pos and i["pos"] >= 60 else "")

    def suggest(self) -> str:
        """One line worth offering, or "" (switched off, HomeHub down, or nothing to offer)."""
        c = self.conf()
        if not (c["on"] and c["suggest"]):
            return ""
        try:
            h = self.home()
        except (OSError, ValueError):
            return ""
        if h["resume"]:
            i = h["resume"][0]
            return f"You're {_mins(i['pos'])} into {self._label(i, False)}. Say \"resume the movie\" or \"play the movie {i['name']}\" to pick it up." \
                if i["pos"] >= 60 else f"You started {self._label(i, False)}. Want to pick it up?"
        if h["new"]:
            return "New on the media server: " + ", ".join(self._label(i, False) for i in h["new"][:2]) + "."
        return ""


def _find(node, key: str):
    if isinstance(node, dict):
        for k, v in node.items():
            if str(k).lower() == key:
                return v
        for v in node.values():
            r = _find(v, key)
            if r is not None:
                return r
    elif isinstance(node, list):
        for v in node:
            if isinstance(v, dict) and str(v.get("name") or v.get("svc") or v.get("id") or "").lower() == key:
                return v
            r = _find(v, key)
            if r is not None:
                return r
    return None
