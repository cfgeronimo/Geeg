"""Eval loop run on the worker phones' sandbox N30 build (app.geeg.test, FarmReplayTest) with a real chat model.

    py evalapp.py run --run 20261216-01 --commit <sha> --apk A --test-apk T --model GGUF [--phones P1,P2,P3,P4,P7]

Per phone, one at a time for everything that moves bytes (install, model push), side by side for the cases:
  1. hold the phone from jobs, check RAM (>= 3 GB free once its worker model server is stopped) and storage
  2. install both farm APKs (scanned first), stop the worker's llama-server (touch /data/geeg/disable)
  3. push the model into the test app's files/models/ and the cases file into files/ (tmp, su mv, chown to the
     test app's uid:gid, restorecon); the cases file carries only id, kind, say/turns, area, rubric (no expect,
     ideal, tests or set) and passes privacy.gate first
  4. am instrument -e class app.geeg.farm.FarmReplayTest -e cases <file>, in chunks; a phone whose answer takes
     over 180 s or whose app cannot load the model is stopped and named
  5. pull farm_results.jsonl; a case with "tests" has its first Python code block (or the whole answer) run with
     the tests appended, 10 s limit, in Termux as the unprivileged Termux user on that same phone
  6. cleanup: uninstall both test apps (their files folder and the model go with them; checked), delete pushed
     files, clear logs, remove the disable flag and restart the worker's llama-server, release the phone
Then evalloop/runs/<run>/results.jsonl (case, trial, phone, answer, ms, fixed, cause, error; every answer through
privacy.gate), `py evalbrain.py packet --run <run>`, commit and push evalloop/runs/<run>/.
No call to the laptop model or to any judge model.
"""
from __future__ import annotations

import base64
import json
import re
import shlex
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evalfarm as ef  # noqa: E402
import testfarm as tf  # noqa: E402

FILES = f"/sdcard/Android/data/{tf.APP_PKG}/files"
CASE_FIELDS = ("id", "kind", "say", "turns", "area", "rubric", "tools", "persona")  # tools on; persona false = A/B off
CASE_LIMIT_MS = 180_000
CHUNK = 8
MIN_FREE_KB = 3_000_000
MODEL_PHONES = ("P1", "P2", "P3", "P4", "P7")


def phone_cases(items: list[dict]) -> list[dict]:
    """What may go to a phone: only id, kind, say/turns, area, rubric, tools, persona; through the privacy gate."""
    import privacy
    out = []
    for it in items:
        c = {k: it[k] for k in CASE_FIELDS if k in it}
        privacy.gate(c, "evalloop cases")
        out.append(c)
    return out


# Long coding answers on the slower phones (batch 1: 137-140 s on P3 and P7) count as slow over 90 s
PHONE_LIMIT_MS = {("P3", "coding"): 90_000, ("P7", "coding"): 90_000}
# Slower model phones take a smaller share and no long-answer area while a faster phone is free (dry run: P4's
# median 29.4 s against 12-24 s on the others).
SPEED = {"P4": 0.6}
LONG_AREAS = ("coding", "complexity")


def batch_no(run_id: str) -> int:
    """The batch number in a run name ("20261216-b2" -> 2); 0 when there is none."""
    m = re.search(r"-b(\d+)(?:$|-)", run_id or "")
    return int(m.group(1)) if m else 0


def split_by_area(items: list[dict], phones: list[str], rotate: int = 0) -> dict[str, list[dict]]:
    """Whole areas to a phone where possible (biggest first onto the least loaded, by speed), so answers of one
    area come from one device. rotate (the batch number) shifts which phone wins a tie, so the areas move to the
    next phone each batch and over a few batches every model phone covers every area (P4 still no long areas)."""
    if phones:
        k = rotate % len(phones)
        phones = list(phones[k:]) + list(phones[:k])
    by: dict[str, list[dict]] = {}
    for it in items:
        by.setdefault(it.get("area") or "chat", []).append(it)
    load = {p: [] for p in phones}
    w = lambda p: len(load[p]) / SPEED.get(p, 1.0)  # noqa: E731
    for area in sorted(by, key=lambda a: -len(by[a])):
        fit = [p for p in load if not (area in LONG_AREAS and p in SPEED)] or list(load)
        p = min(fit, key=w)
        load[p] += by[area]
    # even out by speed: move the tail of the busiest share to the least busy while that helps
    while True:
        big, small = max(load, key=w), min(load, key=w)
        if w(big) - w(small) <= max(2, len(items) // (len(phones) * 4)) \
                or (len(load[big]) - 1) / SPEED.get(big, 1.0) < (len(load[small]) + 1) / SPEED.get(small, 1.0):
            break
        moved = next((i for i in range(len(load[big]) - 1, -1, -1)
                      if not (small in SPEED and (load[big][i].get("area") in LONG_AREAS))), None)
        if moved is None:
            break
        load[small].append(load[big].pop(moved))
    return {p: v for p, v in load.items() if v}


def flag_tokens(rows: list[dict], times: float = 4.0, floor: int = 2000) -> None:
    """A background warm-up during a case is counted in that case: a line reading more than `times` the run's median
    (and over `floor`) gets "tokens_flag", so it can be left out of the token sums."""
    def read(r):
        t = r.get("tokens") if isinstance(r.get("tokens"), dict) else {}
        if t.get("prompt") is not None:
            return int(t["prompt"]) - int(t.get("reused") or 0)
        return r.get("prompt_tokens")
    vals = sorted(v for v in (read(r) for r in rows) if v is not None)
    if len(vals) < 5:
        return
    med = vals[len(vals) // 2]
    for r in rows:
        v = read(r)
        if v is not None and v > max(floor, times * med):
            r["tokens_flag"] = f"read {v} tokens, over {times:g}x the run's median {med} (warm-up during the case?)"


def code_of(answer: str) -> str:
    m = re.search(r"```(?:python|py)?\s*\n(.*?)```", answer or "", re.S | re.I)
    return m.group(1) if m else (answer or "")


class AppPhones:
    """adb side of the run (a fake replaces it in tests)."""

    def __init__(self):
        import provision as p
        self.p = p

    def free_kb(self, ph) -> int:
        out = self.p.su(ph["serial"], "sed -n 's/^MemAvailable: *\\([0-9]*\\).*/\\1/p' /proc/meminfo", check=False)
        try:
            return int(str(out).strip().split()[0])
        except (ValueError, IndexError):
            return 0

    def storage_kb(self, ph) -> int:
        out = str(self.p.adb(ph["serial"], "shell", "df -k /sdcard | tail -1", check=False)).split()
        try:
            return int(out[3])
        except (ValueError, IndexError):
            return 0

    def pause_worker(self, ph, minutes: int = 15) -> None:
        """Stop the worker's model server until now + minutes on the phone's own clock (renewed while the run
        lasts); if the run dies the phone serves again by itself once the time is past."""
        self.p.su(ph["serial"], f"echo $(( $(date +%s) + {minutes * 60} )) > /data/geeg/pause-until; "
                                "chmod 644 /data/geeg/pause-until", check=False)

    def stop_worker(self, ph) -> None:
        self.pause_worker(ph)
        self.p.su(ph["serial"], "sleep 16; pkill -f [/]data/geeg/bin/llama-server", check=False, timeout=60)

    def start_worker(self, ph) -> None:
        s = ph["serial"]
        self.p.su(s, "rm -f /data/geeg/pause-until; pgrep -f '[g]eeg-worker.sh' >/dev/null || "
                     "setsid sh /data/adb/service.d/geeg-worker.sh </dev/null >/dev/null 2>&1",
                  check=False, timeout=60)
        # cfg's kill switch is never cleared here; but a phone left with it on is said out loud, not silent
        if str(self.p.su(s, "ls /data/geeg/disable 2>/dev/null", check=False)).strip():
            import phonelog
            phonelog.event(ph["id"], "worker_off", why="/data/geeg/disable is set: its model server stays off")

    def worker_up(self, ph) -> bool:
        return bool(str(self.p.su(ph["serial"], "pgrep -f /data/geeg/bin/llama-server", check=False)).strip())

    def _owner(self, ph) -> str:
        return str(self.p.su(ph["serial"], f"stat -c '%u:%g' {FILES}", check=False)).strip()

    def push_file(self, ph, local: Path, remote_dir: str, name: str) -> None:
        s = ph["serial"]
        self.p.adb(s, "shell", f"monkey -p {tf.APP_PKG} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1; sleep 3; "
                               f"am force-stop {tf.APP_PKG}", check=False)  # makes the app's files folder
        self.p.adb(s, "push", str(local), f"/data/local/tmp/{name}", check=False, timeout=1800)
        own = self._owner(ph)
        self.p.su(s, f"mkdir -p {remote_dir} && mv /data/local/tmp/{name} {remote_dir}/{name} && "
                     f"chown -R {own} {FILES} && restorecon -R {FILES}", check=False, timeout=300)

    def put_model(self, ph, model: Path) -> str | None:
        """The model over Wi-Fi (kept in /data/geeg/evalmodels, fetched once per phone), copied into the app's
        files/models. Big files never go over USB. None when in place, else why not."""
        import wifimodel as wm
        s = ph["serial"]
        if not wm.kept(self.p, s, model.name):
            r = wm.copy_to(ph["id"], model, self.p)
            if not r.get("ok"):
                return f"Wi-Fi model copy: {r.get('why')}"
        self.p.adb(s, "shell", f"monkey -p {tf.APP_PKG} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1; sleep 3; "
                               f"am force-stop {tf.APP_PKG}", check=False)
        if not wm.place(self.p, s, model.name, f"{FILES}/models", self._owner(ph), FILES):
            return "model could not be placed in the app's folder"
        return None

    def run_cases(self, ph, name: str | None, timeout: float, model: str | None = None,
                  memory_pack: str | None = None) -> str:
        """name None: the app's own built-in cases (tool, sorter, recall, ...; chat skipped without a model).
        memory_pack: a pack file already in FILES, loaded into the memory store before the first case."""
        args = (["-e", "cases", name] if name else []) + (["-e", "model", model] if model else []) \
            + (["-e", "memory_pack", memory_pack] if memory_pack else [])
        out = str(self.p.adb(ph["serial"], "shell", "am", "instrument", "-w", "-r", "-e", "class",
                             "app.geeg.farm.FarmReplayTest", *args, tf.RUNNER, check=False, timeout=timeout))
        log = tf.FARM / "evalapp" / f"{ph['id']}.log"   # the runner's own words, for when a phone gives no answers
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write(f"--- {time.strftime('%H:%M:%S')} {name}\n{out[-4000:]}\n")
        return out

    def crash_log(self, ph) -> str:
        """The crash buffer's last lines (the test app's own stack; made-up data only), kept with the runner log."""
        out = str(self.p.adb(ph["serial"], "logcat", "-d", "-b", "crash", "-t", "80", check=False))
        if out.strip():
            import phonelog
            sig = re.search(r"signal \d+ \((SIG\w+)\)", out)
            tomb = re.search(r"Tombstone written to: (\S+)", out)
            phonelog.event(ph["id"], "crash", why=sig[1] if sig else "crash buffer",
                           tombstone=tomb[1] if tomb else None, stack="\n".join(out.strip().splitlines()[:6]))
        log = tf.FARM / "evalapp" / f"{ph['id']}.log"
        with log.open("a", encoding="utf-8") as f:
            f.write(f"--- crash buffer\n{out[-6000:]}\n")
        return out

    def results(self, ph) -> list[dict]:
        out = str(self.p.su(ph["serial"], f"cat {FILES}/farm_results.jsonl 2>/dev/null; "
                                          f"rm -f {FILES}/farm_results.jsonl", check=False))
        rows = []
        for line in out.splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
        return rows

    def run_tests(self, ph, code: str) -> bool:
        """Termux python as the Termux user (tx.sh drops root), 10 s limit; exit code 0 = tests pass."""
        s, b64 = ph["serial"], base64.b64encode(code.encode()).decode()
        t = tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, newline="\n")
        t.write(f"cd $HOME && echo {b64} | base64 -d > evalt.py && timeout 10 python evalt.py >/dev/null 2>&1; "
                f"echo EXIT=$?; rm -f evalt.py\n")
        t.close()
        try:
            self.p.adb(s, "push", t.name, "/data/local/tmp/evalt.sh", check=False)
            self.p.su(s, "chmod 644 /data/local/tmp/evalt.sh", check=False)
            out = str(self.p.su(s, "sh /data/geeg/tx.sh /data/local/tmp/evalt.sh; rm -f /data/local/tmp/evalt.sh",
                                check=False, timeout=60))
        finally:
            Path(t.name).unlink()
        return "EXIT=0" in out

    def cleanup(self, ph) -> bool:
        """Both test apps off (their files folder, cases and model go with them), logs cleared. True when clean."""
        phones = tf.Phones()
        phones.uninstall(ph)
        self.p.su(ph["serial"], f"rm -rf /sdcard/Android/data/{tf.APP_PKG} /data/local/tmp/*.gguf "
                                f"/data/local/tmp/cases-*.jsonl /data/local/tmp/evalt.sh", check=False)
        left = str(self.p.adb(ph["serial"], "shell", f"pm list packages | grep {tf.APP_PKG}; "
                                                     f"ls /sdcard/Android/data/{tf.APP_PKG} 2>/dev/null", check=False))
        return not left.strip()


def device_name(ph: dict) -> str:
    """e.g. "ONEPLUS A5010 8GB" from workers.json."""
    try:
        import provision as p
        w = p.load_workers().get(ph["id"], {})
        return f"{w.get('model') or ph['id']} {w.get('ram_gb') or '?'}GB"
    except Exception:  # noqa: BLE001
        return ph["id"]


def pick_apk(ph, apk, apk_fast, tfp) -> str:
    """The fast (dot-product) build only where the CPU has it."""
    return apk_fast if apk_fast and hasattr(tfp, "fast") and tfp.fast(ph) else apk


import heavylock as _hl

LOCK = _hl.NoBrief()   # set by run(): heavy.lock only around the steps that load the laptop or USB


def prepare(ph, apk, test_apk, model: Path, api, tfp, apk_fast=None) -> str | None:
    """Install, stop the worker server, check RAM and storage, place the model. None when ready, else why not."""
    with LOCK.step(f"install {ph['id']}"):
        tfp.install(ph, pick_apk(ph, apk, apk_fast, tfp), test_apk)
    api.stop_worker(ph)
    if api.free_kb(ph) < MIN_FREE_KB:
        return "not enough free RAM for the model"
    if api.storage_kb(ph) < model.stat().st_size // 1024 + 500_000:
        return "not enough storage for the model"
    if hasattr(api, "put_model"):
        return api.put_model(ph, model)
    api.push_file(ph, model, f"{FILES}/models", model.name)
    return None


PACK_KINDS = ("PERSON", "FACT", "NOTE", "PREFERENCE", "EVENT")


def make_pack(items: int, out_dir: Path | None = None, rows: list[dict] | None = None) -> Path:
    """evalbrain's made-up memory pack of `items` facts as a JSON-lines file, only {"category","text"} with an allowed
    category, through the privacy gate (raises privacy.Refused)."""
    import evalbrain
    import privacy
    rows = rows if rows is not None else evalbrain.memory_pack(items)
    keep = [{"category": str(r["category"]), "text": str(r["text"])} for r in rows
            if str(r.get("category")) in PACK_KINDS and str(r.get("text", "")).strip()]
    privacy.gate(keep, "eval/memory_pack")
    p = Path(out_dir or tempfile.gettempdir()) / f"memory-pack-{len(keep)}.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in keep), encoding="utf-8")
    return p


def pack_setup(rows: list[dict]) -> tuple[list[dict], int | None]:
    """Takes the app's "_memory_pack" setup line out of the results: (case rows, M items in memory or None)."""
    m, keep = None, []
    for r in rows:
        if r.get("id") == "_memory_pack":
            hit = re.search(r"(\d+)\s+items in memory", str(r.get("got") or r.get("text") or r))
            m = int(hit[1]) if hit else m
        else:
            keep.append(r)
    return keep, m


def play(ph, items, api, tfp, run_id, log, feed=None, model: str | None = None, pack: Path | None = None) -> dict:
    """The phone's share of cases in chunks; stops the phone on no answers or an answer over 180 s. Lines go to the
    laptop app's device thread; between chunks cfg may stop the phone or skip a case there."""
    import evalbrain
    from feed import NoFeed
    feed = feed or NoFeed()
    pid = ph["id"]
    st = {"phone": pid, "rows": [], "stopped": None, "partial": False, "memory_items": None}
    if pack:
        with LOCK.step(f"memory pack to {pid}"):
            api.push_file(ph, pack, FILES, pack.name)
    name = f"cases-{run_id}-{pid}.jsonl"
    cases_file = Path(tempfile.gettempdir()) / name
    todo, n = list(items), 0
    feed.line(pid, "start", of=len(items), model=model)
    import phonelog
    phonelog.event(pid, "run_start", run=run_id, cases=len(items), model=model)
    stop_renew = threading.Event()

    def renew():
        while not stop_renew.wait(240):
            if hasattr(api, "pause_worker"):
                api.pause_worker(ph)
    threading.Thread(target=renew, daemon=True).start()
    try:
        tfp.wake(ph)
        while todo:
            steer = feed.ask(pid)
            if steer.get("stop"):
                st["stopped"], st["partial"] = "stopped by cfg", True
                break
            if steer.get("skip"):
                for it in [i for i in todo if i["id"] == steer["skip"] or i.get("_case") == steer["skip"]]:
                    todo.remove(it)
                    st["rows"].append({"id": it["id"], "got": "", "error": "skipped by cfg"})
                    n += 1
                    feed.line(pid, "answer", case=it["id"], ok=False, n=n, of=len(items), text="skipped by cfg")
            part, todo = todo[:CHUNK], todo[CHUNK:]
            if not part:
                continue
            for it in part:
                feed.line(pid, "case", case=it["id"], text=it.get("say") or "\n---\n".join(it.get("turns") or []))
            cases_file.write_text("".join(json.dumps(c) + "\n" for c in phone_cases(part)), encoding="utf-8")
            with LOCK.step(f"cases to {pid}"):
                api.push_file(ph, cases_file, FILES, name)
            api.run_cases(ph, name, timeout=CASE_LIMIT_MS / 1000 * len(part) + 120, model=model,
                          **({"memory_pack": pack.name} if pack else {}))
            with LOCK.step(f"results from {pid}"):
                raw = api.results(ph)
            got, m = pack_setup(raw)
            if m is not None:
                st["memory_items"] = m
                feed.line(pid, "setup", text=f"memory pack: {m} items in memory")
            st["rows"] += got
            byid = {i["id"]: i for i in part}
            for r in got:
                n += 1
                it = byid.get(r.get("id")) or {}
                fixed = None if it.get("tests") or not it else evalbrain.fixed(it, r.get("got") or "", None,
                                                                               r.get("actions"))[0]
                feed.line(pid, "answer", case=r.get("id"), text=r.get("got") or "", ms=r.get("ms"), n=n,
                          of=len(items), ok={"pass": True, "fail": False}.get(fixed))
                phonelog.event(pid, "case", run=run_id, case=r.get("id"), ms=r.get("ms"),
                               ok={"pass": True, "fail": False}.get(fixed))
            seen = {r.get("id") for r in got}
            if got:  # a try the app skipped without a word is named, not lost
                for it in part:
                    if it["id"] not in seen:
                        st["rows"].append({"id": it["id"], "got": "", "error": "no answer from the app"})
                        phonelog.event(pid, "failure", run=run_id, case=it["id"], why="no answer from the app")
            if not got:
                st["stopped"] = "the app gave no answers (model not loaded?)"
                feed.line(pid, "error", text=st["stopped"])
                if hasattr(api, "crash_log"):
                    api.crash_log(ph)
                break
            if any((r.get("ms") or 0) > CASE_LIMIT_MS for r in got):
                st["stopped"] = "an answer took over 180 s"
                feed.line(pid, "error", text=st["stopped"])
                break
        log(f"{pid}: {len(st['rows'])} answers")
        return st
    except Exception as e:  # noqa: BLE001
        feed.line(pid, "error", text=f"{type(e).__name__}")
        raise
    finally:
        stop_renew.set()
        feed.done(pid, n=n, of=len(items))
        phonelog.event(pid, "run_end", run=run_id, cases=len(items), answered=n, stopped=st.get("stopped"))
        cases_file.unlink(missing_ok=True)


def run(run_id: str, apk: str, test_apk: str, model: Path, api=None, tfp=None, phones=MODEL_PHONES,
        root: Path = ef.ROOT, sh=ef._sh, push: bool = True, farm: Path = tf.FARM, log=print,
        sets: tuple[str, ...] = ("dev", "regression", "heldout"), meta: dict | None = None,
        limit: int | None = None, case_files: list[Path] | None = None, only_ids: list[str] | None = None,
        feed=None, apk_fast: str | None = None, nonmodel: tuple[str, ...] = (), tier: int | None = 1,
        pack_items: int = 0, lock=None, persona_ab: bool = False) -> dict:
    """pack_items > 0: preload evalbrain's made-up memory pack of that size (tier 2+; install fresh per tier) and
    write meta.json memory_items from what the app reports it holds."""
    import phonelog
    t_run0 = time.time()
    allowed: list = []
    bad = tf.scan_apk(apk, allowed) + tf.scan_apk(test_apk, allowed) + (tf.scan_apk(apk_fast, allowed) if apk_fast else [])
    if bad:
        return {"refused": bad}
    api, tfp = api or AppPhones(), tfp or tf.Phones()
    if case_files:  # cases outside bank/ (the together round); the packet is told about them with --cases
        pool = [json.loads(l) for p in case_files for l in Path(p).read_text(encoding="utf-8").splitlines()
                if l.strip() and not l.lstrip().startswith("#")]
    else:
        pool = ef.load_bank(root)
    # memory tier: only cases of this tier or with none (tier 2-4 need a preloaded memory pack)
    cases = {c["id"]: c for c in pool if c.get("set", "dev") in sets and (not only_ids or c["id"] in only_ids)
             and (tier is None or int(c.get("tier") or 1) <= tier)}
    items = ef.trials(list(cases.values())[:limit] if limit else list(cases.values()))
    ab = [c for c in cases.values() if c.get("persona_ab")]
    if persona_ab:  # the same cases once more with the persona off (the farm build must know "persona")
        items += [dict(it, id=it["id"] + "-p0", persona=False, _persona=False) for it in ef.trials(ab)]
    meta = dict(meta or {}, persona_ab="ran" if persona_ab else
                (f"skipped: the farm build has no persona flag yet ({len(ab)} cases)" if ab else "none in the bank"))
    listed = tfp.list()
    free = [p for p in listed if p["id"] in phones and tf.eligible(p) in (None, "busy")
            and (p.get("batt_level") or 0) >= 20]
    small = [p for p in listed if p["id"] in nonmodel and p["id"] not in phones and tf.eligible(p) in (None, "busy")
             and (p.get("batt_level") or 0) >= 20]
    left_out = [{"phone": p["id"], "why": tf.eligible(p) or "battery under 20%"} for p in listed
                if (p["id"] in phones or p["id"] in nonmodel) and p not in free and p not in small]
    shares = split_by_area(items, [p["id"] for p in free], rotate=batch_no(run_id))
    byid = {p["id"]: p for p in free}
    states: dict[str, dict] = {}
    pack = make_pack(pack_items) if pack_items else None
    global LOCK
    LOCK = lock or _hl.NoBrief()
    tf.hold(list(shares) + [p["id"] for p in small], farm)
    t0 = time.time()
    app_rows: list[dict] = []
    try:
        def builtin(ph):  # phones without room for the model: the app's own non-model cases
            try:
                with LOCK.step(f"install {ph['id']}"):
                    tfp.install(ph, pick_apk(ph, apk, apk_fast, tfp), test_apk)
                api.run_cases(ph, None, timeout=900)
                with LOCK.step(f"results from {ph['id']}"):
                    got_small = api.results(ph)
                for r in got_small:
                    r["phone"] = ph["id"]
                    if str(r.get("id", "")).startswith("chat-") and not r.get("pass"):
                        r["pass"], r["skipped"] = None, "no model on this phone"  # not a failure
                    app_rows.append(r)
                    phonelog_event(ph["id"], "case", run=run_id, case=r.get("id"), ms=r.get("ms"), ok=r.get("pass"))
            except Exception as e:  # noqa: BLE001
                app_rows.append({"phone": ph["id"], "error": type(e).__name__})
        import phonelog
        import waves
        phonelog_event = phonelog.event
        gate = waves.default_gate(log)

        def builtin_w(ph):
            with gate.slot(ph["id"]):
                builtin(ph)
        side = [threading.Thread(target=builtin_w, args=(p,), daemon=True) for p in small]
        for th in side:
            th.start()
        # bytes one phone at a time (install, model push), then the cases side by side
        ready = []
        for pid in shares:
            why = prepare(byid[pid], apk, test_apk, model, api, tfp, apk_fast)
            if why:
                states[pid] = {"phone": pid, "rows": [], "stopped": why}
            else:
                ready.append(pid)

        def one(pid):
            with gate.slot(pid):  # in waves with the small phones' own cases (waves.py)
                states[pid] = play(byid[pid], shares[pid], api, tfp, run_id, log, feed, model.name, pack)
        threads = [threading.Thread(target=one, args=(pid,), daemon=True) for pid in ready]
        for th in threads:
            th.start()
        for th in threads:
            th.join(CASE_LIMIT_MS / 1000 * 60 * waves.rounds(len(ready) + len(small)))
        for th in side:
            th.join(1000)
    finally:
        clean = {}
        for p in small:
            try:
                with LOCK.step(f"cleanup {p['id']}"):
                    clean[p["id"]] = api.cleanup(p)
            except Exception:  # noqa: BLE001
                clean[p["id"]] = False
        for pid in shares:
            ph = byid[pid]
            try:
                with LOCK.step(f"cleanup {pid}"):
                    clean[pid] = api.cleanup(ph)
            finally:
                api.start_worker(ph)
        tf.hold([], farm)
    # results: code checks (tests on the phone that answered), privacy gate, file, packet, push
    import evalbrain
    import privacy
    devices = {pid: device_name(byid[pid]) for pid in shares}
    rows = []
    for pid, st in states.items():
        for r in st["rows"]:
            item = next((i for i in items if i["id"] == r.get("id")), None)
            if item is None:
                continue
            case = cases[item["_case"]]
            got = r.get("got") or ""
            err = r.get("error") or (None if got else "no answer")
            try:
                privacy.gate(got, "evalloop results")
            except privacy.Refused:
                got, err = "", "privacy gate"
            tests_ok = api.run_tests(byid[pid], code_of(got) + "\n\n" + case["tests"]) \
                if case.get("tests") and got else None
            fixed, cause = evalbrain.fixed(case, got, tests_ok, r.get("actions"))
            lim = case.get("limit_ms") or PHONE_LIMIT_MS.get((pid, case.get("area")))
            timed, note = r.get("ms"), None
            if case.get("limit_ms") and case.get("limit_on") == "first_word":  # the limit is on the first word
                timed = r.get("first_token_ms")
                if timed is None:
                    lim, note = None, "limit on first word not applied: no first_token_ms"
            if lim and (timed or 0) > lim and fixed != "fail":
                fixed, cause = "fail", "slow"
            rows.append({"case": item["_case"], "trial": item["_trial"], "phone": pid, "answer": got or None,
                         **({"persona": False} if item.get("_persona") is False else {}),
                         **({"note": note} if note else {}),
                         "ms": r.get("ms"), "fixed": fixed, "cause": cause or None, "error": err,
                         "model": model.name[:-5] if model.name.endswith(".gguf") else model.name,
                         "device": devices.get(pid, pid), "route": r.get("route"),
                         **{k: r[k] for k in ("prompt_tokens", "completion_tokens", "tokens", "first_token_ms", "actions")
                            if r.get(k) is not None}})
    # a try that never got to run (its phone stopped, or never started) is a row too: evalbrain counts it as a failure
    done = {(r["case"], r["trial"], r.get("persona", True)) for r in rows}
    owner = {i["id"]: p for p, v in shares.items() for i in v}
    for it in items:
        if (it["_case"], it["_trial"], it.get("_persona", True)) not in done:
            p = owner.get(it["id"])
            why = (states.get(p) or {}).get("stopped") or "not run"
            rows.append({"case": it["_case"], "trial": it["_trial"], "phone": p, "answer": None,
                         **({"persona": False} if it.get("_persona") is False else {}),
                         "ms": None, "fixed": "fail", "cause": "no answer", "error": f"no answer ({why})",
                         "model": model.name[:-5] if model.name.endswith(".gguf") else model.name,
                         "device": devices.get(p, p)})
    rows.sort(key=lambda r: (r["case"], r["trial"]))
    flag_tokens(rows)
    ef.write_results(run_id, rows, root)
    if small:  # the app's own non-model cases from the small phones, apart from the bank's results
        (root / "runs" / run_id / "app_cases.json").write_text(json.dumps(
            [{k: r.get(k) for k in ("phone", "id", "kind", "pass", "skipped", "ms", "error")} for r in app_rows], indent=1) + "\n")
    (root / "runs" / run_id / "run.json").write_text(json.dumps(
        {"run": run_id, "model": model.name, "phones": sorted(states), "sets": list(sets), **(meta or {}),
         "shards": {"rotation": batch_no(run_id),
                    **{p: sorted({i.get("area") or "chat" for i in v}) for p, v in shares.items()}},
         "phone_log": phonelog.run_window(set(states) | {p["id"] for p in small}, t_run0)}, indent=1) + "\n")
    held = {p: st.get("memory_items") for p, st in states.items() if st.get("memory_items") is not None}
    if pack and held:  # what the app says it holds, not what was asked for; the smallest if phones differ
        meta = dict(meta or {}, memory_items=min(held.values()), memory_items_by_phone=held)
    if meta and "memory_items" in meta:  # the memory tier evalbrain scores against
        (root / "runs" / run_id / "meta.json").write_text(json.dumps(
            {k: meta[k] for k in ("memory_items", "memory_items_by_phone") if k in meta}) + "\n")
    sh([sys.executable, "evalbrain.py", "packet", "--run", run_id]
       + [x for p in (case_files or []) for x in ("--cases", str(Path(p).resolve()))], HERE)
    if push:
        repo = root.parent
        sh(["git", "add", f"evalloop/runs/{run_id}"], repo)
        sh(["git", "commit", "-q", "-m", f"Eval loop run {run_id}: answers from the farm build, code checks"], repo)
        sh(["git", "push", "-q"], repo)
    per = {}
    for pid, st in states.items():
        ms = [r.get("ms") or 0 for r in st["rows"]]
        per[pid] = {"answers": len(st["rows"]), "stopped": st["stopped"], "clean": clean.get(pid),
                    "median_s": round(statistics.median(ms) / 1000, 1) if ms else None,
                    "worst_s": round(max(ms) / 1000, 1) if ms else None}
    return {"run": run_id, "phones": per, "items": len(items), "answers": len(rows),
            "errors": sum(1 for r in rows if r["error"]),
            "pass": sum(r["fixed"] == "pass" for r in rows), "fail": sum(r["fixed"] == "fail" for r in rows),
            "open": sum(r["fixed"] == "open" for r in rows), "seconds": round(time.time() - t0, 1),
            "allowed_files": allowed, "partial": any(st.get("partial") for st in states.values()),
            "left_out": left_out,
            "app_cases": {p["id"]: {"ran": sum(1 for r in app_rows if r.get("phone") == p["id"] and "pass" in r
                                               and not r.get("skipped")),
                                    "skipped": sum(1 for r in app_rows if r.get("phone") == p["id"] and r.get("skipped")),
                                    "passed": sum(1 for r in app_rows if r.get("phone") == p["id"] and r.get("pass")),
                                    "error": next((r["error"] for r in app_rows if r.get("phone") == p["id"]
                                                   and r.get("error")), None)} for p in small}}


def main(argv: list[str]) -> int:
    import argparse
    a = argparse.ArgumentParser()
    a.add_argument("cmd", choices=("run",))
    a.add_argument("--run", required=True)
    a.add_argument("--apk", required=True)
    a.add_argument("--test-apk", required=True)
    a.add_argument("--model", required=True)
    a.add_argument("--phones", default=",".join(MODEL_PHONES))
    a.add_argument("--no-push", action="store_true")
    o = a.parse_args(argv)
    out = run(o.run, o.apk, o.test_apk, Path(o.model), phones=tuple(o.phones.split(",")), push=not o.no_push,
              lock=_hl.Brief(f"eval loop run {o.run}"))
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
