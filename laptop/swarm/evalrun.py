"""One line per eval round (cfg: "Automate the entire test and just show me results").

    py evalrun.py --build <commit> --models serving|<gguf,...> --phones all|P1,P2 [--sets dev,regression,heldout]
                  [--via app|workers|laptop] [--no-push]

via app (default): the farm build on the phones (evalapp), once per model; run ids <date>-NN-<model tag>
via workers: the worker servers' own llama-server (workerbake), library models that fit each phone
via laptop: the laptop model through the laptop app's /handoff (laptopbake), 50-case slice
Each run: replay, code checks, privacy gate on every answer, packet, commit and push of evalloop/runs/<run>/.
heavy.lock only around installs, pushes, pulls and cleanup (heavylock.Brief); holds and cleanup in try/finally. "serving" = the file the live N30 serves.
Prints one line per run.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

MODELS = Path(r"C:\Models")
SERVING = "Huihui-gemma-4-E2B-it-abliterated.i1-Q4_0.gguf"
APP_MODELS = ("Huihui-gemma-4-E2B-it-abliterated.i1-Q4_0.gguf", "Huihui-gemma-4-E2B-it-abliterated.Q4_K_M.gguf",
              "Huihui-Qwen3.5-4B-abliterated.i1-Q4_0.gguf", "Huihui-Qwen3.5-4B-abliterated.Q4_K_M.gguf")
APK = Path(r"C:\projects\Geeg\app\build\outputs\apk")
ALL = ("P1", "P2", "P3", "P4", "P5", "P6", "P7")


def find_model(name: str) -> Path | None:
    for d in (MODELS, MODELS / "library"):
        if (d / name).exists():
            return d / name
    return None


def next_ids(day: str, models: list[str], root: Path) -> list[str]:
    import workerbake as wb
    used = [p.name for p in (root / "runs").glob(f"{day}-*")] if (root / "runs").exists() else []
    n = max([int(x.split("-")[1]) for x in used if x.split("-")[1].isdigit()] or [0]) + 1
    return [f"{day}-{n:02}-{wb.tag(m)}" if len(models) > 1 else f"{day}-{n:02}" for m in models]


def line(out: dict) -> str:
    if "phones" in out and isinstance(out["phones"], dict):
        parts = [f"{p}: {v['answers']} answers, median {v['median_s']} s" + (f", stopped ({v['stopped']})"
                 if v["stopped"] else "") + ("" if v.get("clean") else ", NOT CLEAN") for p, v in out["phones"].items()]
        return (f"{out['run']}: {out['answers']} answers, {out['errors']} errors; code checks pass {out['pass']} / "
                f"fail {out['fail']} / open {out['open']}; " + "; ".join(parts))
    return json.dumps(out)


def main(argv: list[str], app=None, bake=None, laptop=None, log=print, root: Path | None = None) -> int:
    import argparse
    import evalfarm as ef
    a = argparse.ArgumentParser()
    a.add_argument("--build", required=True)
    a.add_argument("--models", default="serving")
    a.add_argument("--phones", default="all")
    a.add_argument("--sets", default="dev,regression,heldout")
    a.add_argument("--via", choices=("app", "workers", "laptop"), default="app")
    a.add_argument("--apk", default=str(APK / "farm" / "app-farm.apk"))
    a.add_argument("--test-apk", default=str(APK / "androidTest" / "farm" / "app-farm-androidTest.apk"))
    a.add_argument("--apk-fast", help="dot-product app build for phones whose CPU has it")
    a.add_argument("--sha", help="expected SHA-256: app=..,test=..[,fast=..]; refused on any mismatch")
    a.add_argument("--small", default="P5,P6,P8", help="phones without room for the model: the app's own cases")
    a.add_argument("--no-push", action="store_true")
    a.add_argument("--run", help="run id (e.g. 20261216-b2); default the next free <day>-NN")
    a.add_argument("--tier", type=int, default=1, help="memory tier: cases of this tier or none")
    a.add_argument("--pack-items", type=int, default=0, help="preload a made-up memory pack of N items (tier 2+)")
    a.add_argument("--name", help="what the run is, for run.json (e.g. 'batch 2')")
    a.add_argument("--persona-ab", action="store_true",
                   help="run persona_ab cases again with persona off (only once the farm build knows the flag)")
    o = a.parse_args(argv)
    root = root or ef.ROOT
    phones = ALL if o.phones == "all" else tuple(o.phones.split(","))
    sets = tuple(o.sets.split(","))
    meta = {"build": o.build, "memory_tier": o.tier, **({"name": o.name} if o.name else {}),
            **({"memory_items": 5} if not o.pack_items else {})}  # tier 1: the seed facts only
    day = time.strftime("%Y%m%d")
    from feed import Feed, NoFeed
    feed = NoFeed() if app or bake or laptop else Feed("eval" if o.via == "app" else "bake", f"{day}-{o.via}")
    if o.via == "app" and app is None:
        import testfarm as tf
        want = dict(x.split("=", 1) for x in (o.sha or "").split(",") if "=" in x)
        got = {"app": o.apk, "test": o.test_apk, **({"fast": o.apk_fast} if o.apk_fast else {})}
        bad = [k for k, f in got.items() if not want.get(k) or (tf.sha256(f) or "").lower() != want[k].lower()]
        if bad:
            log(f"refused: APK hash not given or not matching: {', '.join(bad)}")
            return 2
    if o.via == "app":
        names = [SERVING] if o.models == "serving" else list(APP_MODELS) if o.models == "all" else o.models.split(",")
        missing = [n for n in names if n not in APP_MODELS or not find_model(n)]
        if missing:
            log(f"not run: the test app does not accept or the laptop does not have {', '.join(missing)}")
            names = [n for n in names if n not in missing]
        if app is None:
            import evalapp
            from heavylock import Brief

            def app(run_id, model, **kw):  # heavy.lock only for installs, pushes, pulls and cleanup (AGENTS.md rule 2)
                return evalapp.run(run_id, o.apk, o.test_apk, model, feed=Feed("eval", run_id), apk_fast=o.apk_fast,
                                   nonmodel=tuple(x for x in o.small.split(",") if x),
                                   lock=Brief(f"eval loop run {run_id}"), **kw)
        ids = [o.run] if o.run and len(names) == 1 else next_ids(day, names, root)
        for run_id, name in zip(ids, names):
            out = app(run_id, find_model(name), phones=tuple(p for p in phones if p not in o.small.split(",") and (p != "P8" or "P8" in o.phones)),
                      sets=sets, meta=dict(meta, sha=o.sha), push=not o.no_push, tier=o.tier, pack_items=o.pack_items,
                      **({"persona_ab": True} if o.persona_ab else {}))
            log(line(out))
            if out.get("refused"):
                return 2
        return 0
    if o.via == "workers":
        import provision as p
        import workerbake as wb
        ws = p.load_workers()
        pick = [(w, ws[w]) for w in phones if w in ws and ws[w]["serial"] != "de55e241"]
        cases = wb.single_turn(ef.load_bank(root), sets)
        for r in (bake or wb.run)(pick, cases, None if o.models in ("all", "serving") else o.models.split(","),
                                  push=not o.no_push, log=lambda m: None, **({} if bake else {"feed": feed})):
            log(json.dumps(r))
        return 0
    import laptopbake as lb
    if laptop is None:
        import teacher
        laptop = lambda run_id, cases, **kw: lb.run(run_id, cases, teacher._post, teacher._get,  # noqa: E731
                                                    teacher._helm_token(), teacher.HANDOFF_URL, **kw)
    kw = {} if isinstance(feed, NoFeed) else {"feed": feed}
    log(json.dumps(laptop(f"{day}-bake-L1", lb.slice50(ef.load_bank(root)), push=not o.no_push, **kw)))
    feed.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
