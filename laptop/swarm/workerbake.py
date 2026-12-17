"""Model bake-off straight at the worker phones' own llama-server (an experiment, never a swap).

    py workerbake.py run [--phones P1,P5] [--models all|<file,...>] [--sets dev]

For each phone (at most 5 side by side, P8 only when named), for each library model that fits its RAM:
  4 GB: 0.8B Q8_0, 2B Q4_K_M; 6 GB: + 2B Q8_0, 4B i1-IQ4_XS, 4B Q3_K_M; 8 GB and the Pixel 4: + 4B Q4_K_M
  1. hold the phone from jobs; note its serving model (serve.conf MODEL) and which model files it already has
  2. push the model if missing (sha256 checked; one push at a time across phones), point serve.conf at it, restart
     the server through the worker loop (its memory guard, heat and battery pauses stay on; no mlock)
  3. the bank's single-turn cases (memory-recall cases skipped: they need the app) as plain chat requests:
     temperature 0, a short neutral system line, max 400 tokens, thinking off, 180 s limit
  4. code tests for "tests" cases in Termux on the same phone; evalbrain.fixed(); privacy.gate() on every answer
  5. evalloop/runs/<date>-bake-<phone>-<model tag>/results.jsonl, packet, commit, push
Every change goes into /data/geeg/tune/undo.sh with its undo line (copied to C:\\Geeg\\workers\\<ID>\\). Finally the
phone's serving model goes back, the server must answer, and models this run pushed are deleted again.
No call to the laptop model or to any judge model.
"""
from __future__ import annotations

import os
import json
import re
import statistics
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evalfarm as ef  # noqa: E402

LIB = Path(r"C:\Models\library")
TIERS = {
    4: ["Huihui-Qwen3.5-0.8B-abliterated.Q8_0.gguf", "Huihui-Qwen3.5-2B-abliterated.Q4_K_M.gguf"],
    6: ["Huihui-Qwen3.5-2B-abliterated.Q8_0.gguf", "Huihui-Qwen3.5-4B-abliterated.i1-IQ4_XS.gguf",
        "Huihui-Qwen3.5-4B-abliterated.Q3_K_M.gguf"],
    8: ["Huihui-Qwen3.5-4B-abliterated.Q4_K_M.gguf"],
}
SYSTEM = "You are a helpful assistant. Answer clearly and briefly."
MEMORY_MARKS = ("4421", "oat milk", "Sam Sample", "40 cm", "beach")
LIMIT_S = 180
MAX_SIDE_BY_SIDE = 5
GIT = threading.Lock()


def fits(ram_gb: int, name: str) -> list[str]:
    """The library models this phone may try, smallest tier first."""
    tier = 8 if ram_gb >= 8 or "pixel 4" in name.lower() else 6 if ram_gb >= 6 else 4
    return [m for t in sorted(TIERS) if t <= tier for m in TIERS[t]]


def tag(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9.]+", "-", model.replace("Huihui-", "").replace("-abliterated", "")
                  .removesuffix(".gguf")).strip("-")


def single_turn(cases: list[dict], sets: tuple[str, ...]) -> list[dict]:
    return [c for c in cases if "say" in c and c.get("set", "dev") in sets
            and not any(m in json.dumps(c) for m in MEMORY_MARKS)]


class Worker:
    """One phone's server, over adb and its USB forward (a fake replaces it in tests)."""

    def __init__(self, wid: str, w: dict):
        import provision as p
        self.p, self.id, self.s = p, wid, w["serial"]
        self.url = f"http://127.0.0.1:{18090 + int(wid[1:])}"
        wj = p.GEEG_ROOT / "workers" / wid / "worker.json"
        self.token = json.loads(wj.read_text())["token"] if wj.exists() else ""
        self.pushed: list[str] = []

    def undo(self, change: str, undo: str) -> None:
        self.p.su(self.s, "mkdir -p /data/geeg/tune && "
                          f"echo {json.dumps('# ' + change)} >> /data/geeg/tune/undo.sh && "
                          f"echo {json.dumps(undo)} >> /data/geeg/tune/undo.sh", check=False)
        local = self.p.GEEG_ROOT / "workers" / self.id / "undo.sh"
        out = self.p.su(self.s, "cat /data/geeg/tune/undo.sh", check=False)
        local.write_text(str(out), newline="\n")

    def serving(self) -> str:
        """The MODEL line of serve.conf; falls back to the laptop's record (serve.json) and never returns ""."""
        out = str(self.p.su(self.s, "grep ^MODEL= /data/geeg/serve.conf", check=False))
        m = re.search(r'^MODEL="?([^"\s]+)"?', out, re.M)
        if m:
            return m.group(1)
        rec = self.p.GEEG_ROOT / "workers" / self.id / "serve.json"
        got = json.loads(rec.read_text()).get("model") if rec.exists() else None
        if not got:
            raise RuntimeError(f"{self.id}: serving model unknown; not switching")
        return got

    def has(self) -> set[str]:
        return set(str(self.p.su(self.s, "ls /data/geeg/models", check=False)).split())

    def push(self, model: str) -> None:
        """Over Wi-Fi into /data/geeg/evalmodels (kept), then linked into /data/geeg/models; never a USB copy."""
        import wifimodel as wm
        if not wm.kept(self.p, self.s, model):
            r = wm.copy_to(self.id, LIB / model, self.p)
            if not r.get("ok"):
                raise RuntimeError(f"Wi-Fi model copy to {self.id}: {r.get('why')}")
        if not wm.place(self.p, self.s, model, "/data/geeg/models"):
            raise RuntimeError(f"could not place {model} on {self.id}")
        self.p.su(self.s, f"chmod 600 /data/geeg/models/{model}", check=False)
        self.pushed.append(model)
        self.undo(f"bake-off pushed {model}", f"rm -f /data/geeg/models/{model}")

    def switch(self, model: str) -> None:
        if not model:
            raise ValueError("refusing to set an empty MODEL")
        old = self.serving()
        self.cur = model
        self.p.su(self.s, f"sed -i 's/^MODEL=.*/MODEL=\"{model}\"/' /data/geeg/serve.conf; "
                          "pkill -f [/]data/geeg/bin/llama-server", check=False)
        if model != old:
            self.undo(f"bake-off serve {model}", f"sed -i 's/^MODEL=.*/MODEL=\"{old}\"/' /data/geeg/serve.conf; "
                                                 "pkill -f /data/geeg/bin/llama-server")

    def ready(self, wait_s: int = 240) -> bool:
        end = time.time() + wait_s
        while time.time() < end:
            try:
                req = urllib.request.Request(self.url + "/health", headers={"Authorization": f"Bearer {self.token}"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    if r.status == 200:
                        return True
            except Exception:  # noqa: BLE001
                pass
            time.sleep(5)
        return False

    def chat(self, say: str) -> tuple[str, float]:
        body = {"messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": say}],
                **({"model": self.cur.removesuffix(".gguf")} if getattr(self, "cur", None) else {}),  # router mode
                "temperature": 0, "max_tokens": 400, "chat_template_kwargs": {"enable_thinking": False}}
        req = urllib.request.Request(self.url + "/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"})
        t = time.time()
        with urllib.request.urlopen(req, timeout=LIMIT_S) as r:
            out = json.loads(r.read())
        self.last = {"timings": out.get("timings"), "usage": out.get("usage"), "s": time.time() - t}
        return out["choices"][0]["message"].get("content") or "", time.time() - t

    def mem_avail_kb(self) -> int:
        out = str(self.p.su(self.s, "grep MemAvailable /proc/meminfo", check=False))
        m = re.search(r"(\d+)", out)
        return int(m.group(1)) if m else 0

    def guards(self) -> int:
        """How many memory-guard stops the worker log holds (a rise during a model's run means it tripped)."""
        out = str(self.p.su(self.s, "grep -c 'memory guard' /data/geeg/worker.log", check=False)).strip()
        return int(out) if out.isdigit() else 0

    def run_tests(self, code: str) -> bool:
        import evalapp
        return evalapp.AppPhones.run_tests(self, {"serial": self.s}, code)

    def remove_pushed(self) -> None:
        for m in self.pushed:
            self.p.su(self.s, f"rm -f /data/geeg/models/{m}", check=False)
        self.pushed = []


def bake_phone(wk, ram_gb: int, name: str, cases: list[dict], models: list[str] | None, push_lock, log,
               root: Path, sh, push: bool, day: str, feed=None, exact: bool = False, prefix: str = os.environ.get("GEEG_BAKE_PREFIX", "bake"),
               min_free_kb: int = 0) -> list[dict]:
    """All models for one phone; the phone always ends on the model it started with.
    exact: run `models` as given (not limited to fits()); min_free_kb: after the first answer, less free RAM than
    this stops the model as "doesn't fit" (never forced)."""
    import evalbrain
    import privacy
    import evalapp
    from feed import NoFeed, steer
    feed = feed or NoFeed()
    lines = []
    start = wk.serving()
    have = wk.has()
    try:
        for model in (list(models) if exact and models else [m for m in fits(ram_gb, name) if not models or m in models]):
            run_id = f"{day}-{prefix}-{wk.id}-{tag(model)}" + os.environ.get("GEEG_BAKE_SUFFIX", "")
            free_kb, tps, t_run0 = None, [], time.time()
            stopped, rows = None, []
            if model not in have:
                with push_lock:  # bytes one phone at a time
                    wk.push(model)
            wk.switch(model)
            g0 = wk.guards()
            if not wk.ready():
                stopped = "server did not come up with this model"
            feed.line(wk.id, "start", run=run_id, of=len(cases), model=model.removesuffix(".gguf"))
            skips: set = set()
            timeouts = 0
            for n, c in enumerate(cases if not stopped else [], 1):
                s = steer(feed, wk.id, c["id"], run_id, skips)
                if s == "stop":
                    stopped = "stopped by cfg"
                    break
                if s == "skip":
                    rows.append({"case": c["id"], "trial": 1, "phone": wk.id, "answer": None, "ms": 0, "fixed": "open",
                                 "cause": None, "error": "skipped by cfg", "model": model.removesuffix(".gguf"),
                                 "device": f"{name} {ram_gb}GB"})
                    feed.line(wk.id, "answer", run=run_id, case=c["id"], ok=False, n=n, of=len(cases),
                              text="skipped by cfg")
                    continue
                feed.line(wk.id, "case", run=run_id, case=c["id"], text=c["say"])
                try:
                    got, secs = wk.chat(c["say"])
                    err = None
                except Exception as e:  # noqa: BLE001
                    got, secs, err = "", LIMIT_S, f"{type(e).__name__}"
                try:
                    privacy.gate(got, "evalloop results")
                except privacy.Refused:
                    got, err = "", "privacy gate"
                if not err and getattr(wk, "last", None) and (wk.last.get("timings") or {}).get("predicted_per_second"):
                    tps.append(float(wk.last["timings"]["predicted_per_second"]))
                if not err and getattr(wk, "last", None):
                    import swarmtokens
                    swarmtokens.call(wk.id, "bake", c["id"], timings=wk.last.get("timings"), usage=wk.last.get("usage"),
                                     seconds=wk.last.get("s"), model=model, run=run_id)
                if secs >= LIMIT_S and not err:  # over the limit: a timeout row (no answer), not a stop
                    got, err = "", f"timeout (over {LIMIT_S} s)"
                tests_ok = wk.run_tests(evalapp.code_of(got) + "\n\n" + c["tests"]) if c.get("tests") and got else None
                fixed, cause = evalbrain.fixed(c, got, tests_ok)
                rows.append({"case": c["id"], "trial": 1, "phone": wk.id, "answer": got or None,
                             "ms": int(secs * 1000), "fixed": fixed, "cause": cause or None, "error": err,
                             "model": model.removesuffix(".gguf"), "device": f"{name} {ram_gb}GB"})
                feed.line(wk.id, "answer", run=run_id, case=c["id"], text=got or err or "", ok=fixed == "pass",
                          ms=int(secs * 1000), n=n, of=len(cases))
                timeouts = timeouts + 1 if secs >= LIMIT_S else 0
                if timeouts >= 3:
                    stopped = f"three answers in a row took over {LIMIT_S} s"
                    break
                if free_kb is None and hasattr(wk, "mem_avail_kb"):
                    free_kb = wk.mem_avail_kb()
                    if min_free_kb and free_kb < min_free_kb:
                        stopped = f"doesn't fit: {free_kb // 1024} MB free after loading (under {min_free_kb // 1024} MB)"
                        break
                if wk.guards() > g0:
                    stopped = "memory guard tripped"
                    break
            if stopped:
                feed.line(wk.id, "error", run=run_id, text=stopped)
            feed.done(wk.id, run=run_id, n=len(rows), of=len(cases))
            ef.write_results(run_id, rows, root)
            import phonelog
            rj = root / "runs" / run_id / "run.json"
            rj.write_text(json.dumps({**(json.loads(rj.read_text()) if rj.exists() else {}), "run": run_id,
                                      "model": model, "phones": [wk.id], "via": "worker server",
                                      "phone_log": phonelog.run_window([wk.id], t_run0)}, indent=1) + "\n")
            mj = root / "runs" / run_id / "meta.json"  # judged as a worker: coding, complexity, tasks only
            mj.write_text(json.dumps({**(json.loads(mj.read_text()) if mj.exists() else {}), "kind": "worker"}) + "\n")
            with GIT:  # phones run side by side; one git or packet step at a time
                sh([sys.executable, "evalbrain.py", "packet", "--run", run_id], HERE)
                if push:
                    repo = root.parent
                    sh(["git", "add", f"evalloop/runs/{run_id}"], repo)
                    sh(["git", "commit", "-q", "-m", f"Eval loop bake-off {run_id} (worker server, code checks)"], repo)
            ms = [r["ms"] for r in rows]
            line = {"run": run_id, "phone": wk.id, "model": model, "answered": sum(1 for r in rows if not r["error"]),
                    "median_s": round(statistics.median(ms) / 1000, 1) if ms else None,
                    "pass": sum(r["fixed"] == "pass" for r in rows), "fail": sum(r["fixed"] == "fail" for r in rows),
                    "open": sum(r["fixed"] == "open" for r in rows), "stopped": stopped,
                    "worst_s": round(max(ms) / 1000, 1) if ms else None,
                    "tok_s": round(statistics.median(tps), 2) if tps else None,
                    "free_mb": free_kb // 1024 if free_kb is not None else None}
            log(json.dumps(line))
            lines.append(line)
    finally:
        wk.switch(start)
        back = wk.ready()
        ok = False
        if back:
            try:
                ok = bool(wk.chat("Say OK.")[0].strip())
            except Exception:  # noqa: BLE001
                ok = False
        wk.remove_pushed()
        lines.append({"phone": wk.id, "restored": start, "answers": ok})
    return lines


def run(phones: list[tuple[str, dict]], cases: list[dict], models: list[str] | None = None, make=Worker,
        root: Path = ef.ROOT, sh=ef._sh, push: bool = True, log=print, farm: Path | None = None,
        feed=None, gate=None) -> list[dict]:
    import testfarm as tf
    import waves
    gate = gate or waves.default_gate(log)
    farm = farm or tf.FARM
    day = time.strftime("%Y%m%d")
    out: list[dict] = []
    push_lock = threading.Lock()
    tf.hold([wid for wid, _ in phones], farm)
    try:
        ths = []  # every phone runs, in waves (waves.py: at most 3 at once, 20 s apart, one of P1/P2/P4)
        for wave in waves.plan([wid for wid, _ in phones]):
            for wid in wave:
                w = dict(phones)[wid]

                def go(wid=wid, w=w):
                    with gate.slot(wid):
                        out.extend(bake_phone(make(wid, w), int(w.get("ram_gb") or 4), w.get("model") or wid, cases,
                                              models, push_lock, log, root, sh, push, day, feed))
                ths.append(threading.Thread(target=go, daemon=True))
        for t in ths:
            t.start()
        for t in ths:
            t.join()
    finally:
        tf.hold([], farm)
        if push:
            sh(["git", "push", "-q"], root.parent)
    return out


def spread(cases: list[dict], n: int) -> list[dict]:
    """n cases taken round-robin across areas (same input, same pick)."""
    by: dict[str, list[dict]] = {}
    for c in sorted(cases, key=lambda c: c["id"]):
        by.setdefault(c.get("area") or "chat", []).append(c)
    out, i = [], 0
    while len(out) < n and any(i < len(v) for v in by.values()):
        out += [v[i] for v in by.values() if i < len(v)]
        i += 1
    return out[:n]


def someone_else_waiting(me: str = "swarm-thread") -> str | None:
    """A reason to stop at a chunk boundary: another job waits for heavy.lock, or the phones are held by another
    process (the run thread's quick check or batch)."""
    import heavylock
    import os
    import testfarm as tf
    try:
        w = json.loads(heavylock.WAIT.read_text())
        if w.get("who") != me and time.time() - float(w.get("at", 0)) < heavylock.WAIT_STALE_S:
            return f"{w.get('who')} is waiting for heavy.lock ({w.get('what')})"
    except (OSError, ValueError):
        pass
    try:
        h = json.loads((tf.FARM / "hold.json").read_text())
        if h.get("ids") and h.get("pid") != os.getpid():
            return f"phones held by another run (pid {h.get('pid')})"
    except (OSError, ValueError):
        pass
    return None


def chunked(phones: list[tuple[str, dict]], cases: list[dict], per: int = 40, stop=someone_else_waiting,
            run_=None, log=print, only: list[str] | None = None) -> dict:
    """The bake-off in chunks: one model x `per` cases on every phone it fits, side by side. Every chunk ends with
    each phone back on its own model (run() restores it); between chunks it stops if another job waits."""
    run_ = run_ or run
    pick = spread(cases, per)
    models = []
    for wid, w in phones:
        for m in fits(int(w.get("ram_gb") or 4), w.get("model") or wid):
            if m not in models and (not only or m in only):
                models.append(m)
    done, lines = [], []
    for m in models:
        why = stop()
        if why:
            return {"chunks_done": done, "stopped": why, "lines": lines, "left": [x for x in models if x not in done]}
        here = [(wid, w) for wid, w in phones if m in fits(int(w.get("ram_gb") or 4), w.get("model") or wid)]
        log(f"chunk {len(done) + 1}/{len(models)}: {m} on {','.join(w for w, _ in here)}")
        lines += run_(here, pick, [m])
        done.append(m)
    return {"chunks_done": done, "stopped": None, "lines": lines, "left": []}


def main(argv: list[str]) -> int:
    import argparse
    import provision as p
    import testfarm as tf
    a = argparse.ArgumentParser()
    a.add_argument("cmd", choices=("run",))
    a.add_argument("--phones", default="P1,P2,P3,P4,P5,P6,P7")
    a.add_argument("--models", default="all")
    a.add_argument("--sets", default="dev")
    a.add_argument("--cases", help="JSON list of case ids: exactly these, the same for every model")
    a.add_argument("--chunk", type=int, default=0, help="chunks of one model x N cases; stop between if others wait")
    o = a.parse_args(argv)
    ws = p.load_workers()
    live = {ph["id"]: ph for ph in tf.Phones().list()}
    pick = [(wid, ws[wid]) for wid in o.phones.split(",") if wid in ws and wid in live
            and tf.eligible(live[wid]) in (None, "busy") and (live[wid].get("batt_level") or 0) >= 20
            and ws[wid]["serial"] != "de55e241"]
    cases = single_turn(ef.load_bank(), tuple(o.sets.split(",")))
    if o.cases:
        want = json.loads(Path(o.cases).read_text())
        want = want.get("cases", want) if isinstance(want, dict) else want
        cases = [c for c in ef.load_bank() if c["id"] in set(want)]
    if o.chunk:  # no long heavy.lock: model copies go over Wi-Fi, the phones answer on their own
        print(json.dumps(chunked(pick, cases, o.chunk, only=None if o.models == "all" else o.models.split(","))))
        return 0
    from heavylock import heavy
    with heavy("model bake-off at the worker servers"):
        out = run(pick, cases, None if o.models == "all" else o.models.split(","))
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
