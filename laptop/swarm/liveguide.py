"""The Step 10 live guide, walked by the built-in Test agent (cfg Dec 16 21:45Z: "Make it so the guide is actually
prompted by the built in agent within Geeg."). docs/COMMANDS.md section 18. Standard library only; no model call
anywhere here: the walk is code, so it costs no tokens.

    parse_guide(md, goals=()) -> [check]          the guide's checks, in its order
    load_checks(repo=REPO) -> [check]             docs/testing/live_checks.json (made by `python liveguide.py build`
                                                  from docs/testing/TEST_GUIDE_step10_live.md), or the guide itself
                                                  when the JSON is missing or older than the guide
    Guide(root, checks, split_root=None, bank=None, clock=time)
      .start(restart=False) .prompt() .answer(verb, note="", check=None) .back() .skip_part() .summary()

A check: {"id", "group", "part", "say", "pass_if", "status" (setup | built | after_build | planned), "kind"}.
kind "loop": a built command goal that has cases in evalloop/bank/commands.jsonl; the split loop runs those (the
guide sends {"cmd": "run", "set": "commands"} to its inbox once per round) and they are never asked of cfg.
kind "live": everything only cfg can check on the N30 (voice feel, timing, cut-in, hearing, real device actions,
the TV, the look); asked one at a time.

Results: <root>/live_checks.jsonl, one row per answer ({"round", "check", "result", "note", "build", "at"}), so a
walk goes on where it stopped, in any chat and after a restart. "restart guide" starts a new round. A note that
fails the privacy screen is not kept (the result is).
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
GUIDE = Path("docs") / "testing" / "TEST_GUIDE_step10_live.md"
CHECKS = Path("docs") / "testing" / "live_checks.json"
RESULTS = ("pass", "fail", "skip", "odd")
DONE = ("pass", "fail", "skip", "odd")

_ROW = re.compile(r"^\|(.+)\|\s*$")
_CG = re.compile(r"^CG\d+$")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in _ROW.match(line).group(1).split("|")]


def _plain(s: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"\1", s).strip()


def parse_guide(md: str, goals=()) -> list[dict]:
    """Every check of the guide, in order. goals: the command-goal ids (CGnn) that have cases in the bank; a built
    goal in that set is kind "loop", every other check is "live"."""
    goals = {str(g).upper() for g in goals}
    out: list[dict] = []
    sec = sub = group = note = ""
    status = "built"
    n_in: dict = {}
    for raw in md.splitlines():
        line = raw.rstrip()
        m = re.match(r"^## (\d+)\.\s*(.+)$", line)
        if m:
            sec, sub, group, note = m.group(1), "", m.group(2).strip(), ""
            if sec == "1":
                out.append({"id": "S1", "group": "Before you start", "part": "setup", "status": "setup",
                            "kind": "live", "say": "Set up as in section 1 of the guide: note the build, set the "
                            "switches (Phone tools, Smart conversation, Projects and memory; Laptop hand-off for "
                            "media), add the test contacts Testy Tester, Sam Sample and Sam Sampleton.",
                            "pass_if": "You're ready: the build is noted (say 'build <id>') and the switches are set."})
            continue
        m = re.match(r"^### (.+)$", line)
        if m:
            sub, note = m.group(1).strip(), ""
            group = sub
            if sec == "4":
                status = "planned" if sub.lower().startswith("planned") else "built"
            continue
        if sec not in ("2", "3", "4"):
            continue
        if sec == "3" and line.startswith("Switches:"):
            note = line
            continue
        if sec == "4" and re.match(r"^\*\*(.+?)\*\*", line):
            group = _plain(re.match(r"^\*\*(.+?)\*\*(.*)$", line).group(1))
            note = _plain(line[len(group) + 4:]).strip(" ()")
            continue
        if _ROW.match(line):
            cells = _cells(line)
            if not cells or set(cells[0]) <= set("-: ") or cells[0] in ("#", "Id"):
                continue
            if sec == "2" and len(cells) >= 3:
                out.append({"id": f"Q{cells[0]}", "group": "Quick pass", "part": "quick", "status": "built",
                            "kind": "live", "say": _plain(cells[1]), "pass_if": _plain(cells[2])})
            elif sec == "4" and _CG.match(cells[0]):
                if status == "planned" and len(cells) >= 4:
                    say, pass_if, name = cells[2], cells[3], cells[1]
                else:
                    say, pass_if, name = cells[1], cells[2], ""
                cid = cells[0]
                kind = "loop" if status == "built" and cid in goals else "live"
                c = {"id": cid, "group": group, "part": "commands", "status": status, "kind": kind,
                     "say": _plain(say), "pass_if": _plain(pass_if)}
                if name:
                    c["name"] = _plain(name)
                if note:
                    c["note"] = note
                out.append(c)
            continue
        m = re.match(r"^- \[ \] (.+)$", line)
        if m and sec == "3":
            text = m.group(1).strip()
            part = sub.split(" ")[0] if re.match(r"^10\.\d", sub) else ("batch2" if sub.lower().startswith("batch")
                                                                         else sub)
            lm = re.match(r"^\*\*([a-z]\d?)[,:]", text)
            n_in[part] = n_in.get(part, 0) + 1
            cid = f"{part} {lm.group(1)}" if lm else f"{part} #{n_in[part]}"
            c = {"id": cid, "group": sub, "part": part, "kind": "live",
                 "status": "after_build" if "after it is built" in sub else "built",
                 "say": _plain(text), "pass_if": ""}
            if note:
                c["note"] = note
            out.append(c)
    return out


def bank_goals(bank: Path) -> dict:
    """{CGnn: [case ids]} from the bank's command-goal cases (held-out ones never)."""
    out: dict = {}
    for f in sorted(Path(bank).glob("*.jsonl")):
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for ln in lines:
            try:
                c = json.loads(ln)
            except ValueError:
                continue
            if not isinstance(c, dict) or not c.get("goal") or not c.get("id"):
                continue
            st = str(c.get("set") or c.get("split") or "").replace("-", "").replace("_", "").lower()
            if st in ("heldout", "final") or c.get("held_out"):
                continue
            out.setdefault(str(c["goal"]).upper(), []).append(str(c["id"]))
    return out


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def build(repo: Path = REPO) -> dict:
    md = (repo / GUIDE).read_text(encoding="utf-8")
    checks = parse_guide(md, bank_goals(repo / "evalloop" / "bank"))
    return {"source": str(GUIDE).replace("\\", "/"), "guide_sha": _sha(md), "checks": checks}


def load_checks(repo: Path = REPO, guide: Path | None = None) -> list[dict]:
    """The committed checks file; the guide parsed again when the JSON is missing or was built from another guide
    (a newer copy of the guide always wins). guide: another copy of the guide (the agent's live_guide_file setting)."""
    gp = Path(guide) if guide else repo / GUIDE
    try:
        md = gp.read_text(encoding="utf-8")
    except OSError:
        md = None
    try:
        d = json.loads((repo / CHECKS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = None
    if isinstance(d, dict) and d.get("checks") and (md is None or d.get("guide_sha") == _sha(md)):
        return d["checks"]
    return parse_guide(md or "", bank_goals(repo / "evalloop" / "bank"))


# ---------- answers ----------
_VERBS = {"pass": "pass", "p": "pass", "passed": "pass", "ok": "pass", "done": "pass", "✓": "pass", "✅": "pass",
          "fail": "fail", "f": "fail", "failed": "fail", "x": "fail", "❌": "fail",
          "skip": "skip", "s": "skip", "later": "skip", "n/a": "skip", "na": "skip",
          "odd": "odd", "weird": "odd"}
# Words that also start ordinary sentences ("ok so how is the loop doing?", "later can you check the pool"):
# an answer only when they are the whole message, or when an explicit check id follows ("ok CG12").
_LOOSE = {"p", "ok", "done", "f", "x", "s", "later", "n/a", "na", "weird"}


def parse_answer(text: str, ids=()) -> dict | None:
    """cfg's one-word (or one-line) answer: {"verb", "note", "check"} or None when it is not an answer.
    "pass", "fail too slow", "skip", "odd: felt laggy", "FAIL CG12: read-back said Testy" (an explicit id),
    "back", "skip part", "next" (show the current check again)."""
    t = " ".join(str(text or "").strip().split())
    low = t.lower().rstrip(".!")
    if low in ("back", "undo", "go back", "previous"):
        return {"verb": "back", "note": "", "check": None}
    if low in ("skip part", "skip section", "skip this part", "skip the part", "not built", "not installed"):
        return {"verb": "skip_part", "note": "", "check": None}
    if low in ("next", "again", "repeat", "what's next", "whats next", "current"):
        return {"verb": "show", "note": "", "check": None}
    m = re.match(r"^(\S+)\s*[:,-]?\s*(.*)$", t)
    if not m:
        return None
    word = m.group(1).lower().rstrip(":,.-")
    verb = _VERBS.get(word)
    if verb is None:
        return None
    rest = m.group(2).strip()
    loose = word in _LOOSE and bool(rest)
    check = None
    idmap = {i.lower(): i for i in ids}
    for n in (2, 1):                                  # "10.3 g" (two words) or "CG12" / "Q3" (one)
        words = rest.split(" ")
        if len(words) >= n:
            cand = " ".join(words[:n]).rstrip(":,.").lower()
            if cand in idmap:
                check = idmap[cand]
                rest = " ".join(words[n:]).lstrip(":,- ").strip()
                break
    if loose and check is None:                       # "ok so how is ..." is chat, not an answer
        return None
    return {"verb": verb, "note": rest[:300], "check": check}


# ---------- the walk ----------
class Guide:
    def __init__(self, root, checks: list[dict], *, split_root=None, bank=None, clock=time, screen=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "live_checks.jsonl"
        self.checks = checks
        self.by_id = {c["id"]: c for c in checks}
        self.split_root = Path(split_root) if split_root else None
        self.bank = Path(bank) if bank else REPO / "evalloop" / "bank"
        self.clock = clock
        self.screen = screen or (lambda s: None)

    # ----- rows -----
    def rows(self) -> list[dict]:
        out = []
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return out
        for ln in lines:
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if isinstance(d, dict):
                out.append(d)
        return out

    def add(self, **row) -> dict:
        t = float(self.clock.time())
        row = {"at": _dt.datetime.fromtimestamp(t).isoformat(timespec="seconds"), "t": round(t, 3), **row}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    def round(self) -> int:
        return max([int(r.get("round") or 0) for r in self.rows() if r.get("event") == "start"] or [0])

    def state(self) -> dict:
        rnd = self.round()
        answers: dict = {}
        build, sent = "", None
        for r in self.rows():
            if int(r.get("round") or 0) != rnd:
                continue
            if r.get("event") == "start":
                build = r.get("build") or build
            elif r.get("event") == "build":
                build = r.get("build") or build
            elif r.get("event") == "loop_sent":
                sent = r
            elif r.get("check"):
                if r.get("result") == "undo":
                    answers.pop(r["check"], None)
                elif r.get("result") in RESULTS:
                    answers[r["check"]] = r
        return {"round": rnd, "build": build, "answers": answers, "loop_sent": sent}

    def live(self) -> list[dict]:
        return [c for c in self.checks if c["kind"] == "live"]

    def current(self, st: dict | None = None) -> dict | None:
        st = st or self.state()
        return next((c for c in self.live() if c["id"] not in st["answers"]), None)

    # ----- the loop's part -----
    def loop_ids(self) -> list[str]:
        return [c["id"] for c in self.checks if c["kind"] == "loop"]

    def send_loop(self, rnd: int) -> str:
        """One {"cmd": "run", "set": "commands"} in the split loop's inbox for this round's built command goals."""
        ids = self.loop_ids()
        if not ids or self.split_root is None:
            return ""
        on = False
        try:
            on = bool(json.loads((self.split_root / "settings.json").read_text(encoding="utf-8")).get("commands_run"))
        except (OSError, ValueError, AttributeError):
            pass
        box = self.split_root / "inbox"
        box.mkdir(parents=True, exist_ok=True)
        name = f"{time.strftime('%Y%m%dT%H%M%S', time.localtime(self.clock.time()))}-guide-{os.getpid() % 1000:03d}.json"
        tmp = box / (name + ".tmp")
        tmp.write_text(json.dumps({"cmd": "run", "set": "commands", "by": "test-agent-guide"}), encoding="utf-8")
        tmp.replace(box / name)
        self.add(round=rnd, event="loop_sent", ids=ids, commands_run=on, file=name)
        msg = f"I sent the {len(ids)} built command goals the loop can check by itself to the split loop (one run command)"
        if not on:
            msg += (". Its commands run is off: set \"commands_run\": true in the loop's settings.json and restart the "
                    "loop, or the command is dropped (say 'resend loop' after)")
        return msg + ". I'll only ask you what needs you on the phone."

    def loop_results(self, st: dict | None = None) -> dict:
        """{CGnn: "pass" | "fail" | "open"} from the first commands batch that ended after this round's run command
        (rows mapped to goals by the bank). {} when none has ended yet."""
        st = st or self.state()
        sent = st.get("loop_sent")
        if not sent or self.split_root is None:
            return {}
        hist = []
        try:
            hist = [json.loads(x) for x in (self.split_root / "history.jsonl").read_text(encoding="utf-8").splitlines()
                    if x.strip()]
        except (OSError, ValueError):
            pass
        since = _dt.datetime.fromisoformat(sent["at"]).strftime("%Y-%m-%dT%H:%M")
        h = next((h for h in hist if str(h.get("planned_by") or "").startswith("commands")
                  and str(h.get("ended") or "") >= since), None)
        if h is None:
            return {}
        try:
            done = json.loads((self.split_root / "batches" / h["batch"] / "checkpoint.done.json").read_text(
                encoding="utf-8"))
        except (OSError, ValueError, KeyError):
            return {}
        goal_of = {cid: g for g, cids in bank_goals(self.bank).items() for cid in cids}
        out: dict = {}
        for r in done.get("rows") or []:
            g = goal_of.get(r.get("case"))
            if not g:
                continue
            cur = out.get(g, "pass")
            if r.get("pass") is False:
                out[g] = "fail"
            elif r.get("pass") is None and cur != "fail":
                out[g] = "open"
            else:
                out[g] = cur
        out["_batch"] = h["batch"]
        return out

    # ----- what cfg sees -----
    def prompt(self, st: dict | None = None, lead: str = "") -> str:
        st = st or self.state()
        c = self.current(st)
        live = self.live()
        done = sum(1 for x in live if x["id"] in st["answers"])
        if c is None:
            return (lead + "\n\n" if lead else "") + "That was the last live check of this round.\n\n" + self.summary(st)
        grp = [x for x in live if x["group"] == c["group"]]
        pos = grp.index(c) + 1
        head = f"**{c['id']}** ({c['group']}, {pos} of {len(grp)}; {done}/{len(live)} done)"
        if c["status"] in ("after_build", "planned"):
            head += ". Only once it is installed; else say *skip part*"
        lines = [head]
        if c.get("note") and pos == 1:
            lines.append(f"_{c['note']}_")
        if c.get("pass_if"):
            lines += [f"Do: {c['say']}", f"Pass if: {c['pass_if']}"]
        else:
            lines.append(f"Check: {c['say']}")
        lines.append("Answer *pass*, *fail <note>*, *odd <note>*, *skip* (or *skip part*, *back*, *guide summary*, "
                     "*stop guide*).")
        return (lead + "\n\n" if lead else "") + "\n".join(lines)

    def start(self, restart: bool = False, build: str = "") -> str:
        st = self.state()
        lead = []
        if restart or st["round"] == 0:
            rnd = st["round"] + 1
            self.add(round=rnd, event="start", build=build or st.get("build") or "")
            lead.append(f"Live guide, round {rnd}: {len(self.live())} checks for you, one at a time; your answers "
                        "are kept on the laptop, so you can stop and pick up later in any chat.")
            sent = self.send_loop(rnd)
            if sent:
                lead.append(sent)
            st = self.state()
        else:
            done = len(st["answers"])
            lead.append(f"Picking up round {st['round']} where you stopped ({done} answered).")
        return self.prompt(st, " ".join(lead))

    def set_build(self, build: str) -> str:
        st = self.state()
        if st["round"] == 0:
            return self.start(build=build)
        self.add(round=st["round"], event="build", build=build)
        return f"Build {build} noted for round {st['round']}."

    def answer(self, verb: str, note: str = "", check: str | None = None) -> str:
        st = self.state()
        if st["round"] == 0:
            return self.start()
        c = self.by_id.get(check) if check else self.current(st)
        if c is None:
            return self.prompt(st)
        kept = note
        if note and self.screen(note):
            kept = "[note not kept: it failed the privacy screen; use made-up names]"
        self.add(round=st["round"], check=c["id"], result=verb, note=kept, build=st.get("build") or "")
        lead = f"{c['id']}: {verb}" + (f" ({kept})" if kept else "") + "."
        return self.prompt(None, lead)

    def back(self) -> str:
        st = self.state()
        last = None
        for r in reversed(self.rows()):
            if int(r.get("round") or 0) == st["round"] and r.get("check") and r.get("result") in RESULTS \
                    and r["check"] in st["answers"]:
                last = r["check"]
                break
        if last is None:
            return self.prompt(st, "Nothing to go back to.")
        self.add(round=st["round"], check=last, result="undo")
        return self.prompt(None, f"Back to {last}.")

    def skip_part(self) -> str:
        st = self.state()
        c = self.current(st)
        if c is None:
            return self.prompt(st)
        n = 0
        for x in self.live():
            if x["group"] == c["group"] and x["id"] not in st["answers"]:
                self.add(round=st["round"], check=x["id"], result="skip", note="part skipped",
                         build=st.get("build") or "")
                n += 1
        return self.prompt(None, f"Skipped {n} check(s) of {c['group']}.")

    def resend(self) -> str:
        st = self.state()
        return self.send_loop(st["round"] or 1) or "There is no split loop folder to send it to."

    def summary(self, st: dict | None = None) -> str:
        st = st or self.state()
        if st["round"] == 0:
            return "No live guide round yet. Say *start guide*."
        live = self.live()
        groups: dict = {}
        for c in live:
            g = groups.setdefault(c["group"], {"pass": 0, "fail": 0, "odd": 0, "skip": 0, "open": 0})
            r = st["answers"].get(c["id"])
            g[r["result"] if r else "open"] += 1
        tot = {k: sum(g[k] for g in groups.values()) for k in ("pass", "fail", "odd", "skip", "open")}
        lines = [f"**Live guide round {st['round']}**" + (f", build {st['build']}" if st.get("build") else "") +
                 f": {tot['pass']} pass, {tot['fail']} fail, {tot['odd']} odd, {tot['skip']} skipped, "
                 f"{tot['open']} still to do (of {len(live)})."]
        for name, g in groups.items():
            if g["fail"] or g["odd"] or (g["pass"] and g["open"]):
                lines.append(f"- {name}: {g['pass']} pass, {g['fail']} fail, {g['odd']} odd, {g['open']} open")
        bad = [r for r in st["answers"].values() if r["result"] in ("fail", "odd")]
        for r in bad:
            lines.append(f"- {r['result'].upper()} {r['check']}" + (f": {r['note']}" if r.get("note") else ""))
        lr = self.loop_results(st)
        n = len(self.loop_ids())
        if st.get("loop_sent") and lr:
            res = [v for k, v in lr.items() if not k.startswith("_")]
            fails = sorted((k for k, v in lr.items() if v == "fail"), key=lambda x: int(x[2:]) if x[2:].isdigit() else 0)
            lines.append(f"Split loop (batch {lr['_batch']}): {res.count('pass')} of {n} built command goals pass, "
                         f"{len(fails)} fail" + (f" ({', '.join(fails)})" if fails else "") +
                         f", {res.count('open')} left to the judge.")
        elif st.get("loop_sent"):
            lines.append(f"Split loop: {n} built command goals sent at {st['loop_sent']['at'][11:16]}; no commands "
                         "batch has finished since.")
        if bad:
            lines.append("To report: one line each in #steer or the project chat (section 5 of the guide).")
        return "\n".join(lines)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["build"]:
        d = build(REPO)
        (REPO / CHECKS).write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        kinds = {}
        for c in d["checks"]:
            kinds[c["kind"]] = kinds.get(c["kind"], 0) + 1
        print(f"{len(d['checks'])} checks ({kinds}) -> {CHECKS}")
        return 0
    print("usage: python liveguide.py build")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
