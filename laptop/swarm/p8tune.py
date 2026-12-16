"""P8 heat test (coordinator, 10:28Z): same model, three thread/core settings, 5 minutes of steady work each.

For each setting: serve.conf THREADS/CPUMASK changed (undo line in /data/geeg/tune/undo.sh), server restarted by the
worker loop, then 5 minutes of short generations back to back while big-core (cpu-1-*) and little-core (cpu-0-*)
temperatures and the heat guard's pauses are recorded. Keeps the best setting that had no pause, else puts the
original back. P8 is held from jobs for the test.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import provision as p  # noqa: E402
import testfarm as tf  # noqa: E402
import workerbake as wb  # noqa: E402

WID = "P8"
SETTINGS = [("a: 2 threads, big cores", 2, "c0"), ("b: 4 threads, little cores", 4, "3f"),
            ("c: 3 threads, little cores", 3, "3f")]
PROMPTS = ["List three uses for a paper clip.", "Explain what a hash map is in two sentences.",
           "Write a haiku about rain."]
WINDOW_S = 300


def temps(s: str) -> tuple[int, int]:
    out = str(p.su(s, "for z in /sys/class/thermal/thermal_zone*; do echo $(cat $z/type)=$(cat $z/temp); done",
                   check=False))
    big = [int(v) for k, v in re.findall(r"(cpu-1-\d-usr)=(\d+)", out)]
    little = [int(v) for k, v in re.findall(r"(cpu-0-\d-usr)=(\d+)", out)]
    return max(big or [0]), max(little or [0])


def pauses(s: str) -> int:
    out = str(p.su(s, "grep -c 'model server paused' /data/geeg/worker.log", check=False)).strip()
    return int(out) if out.isdigit() else 0


def tok_s(wk, prompt: str) -> float | None:
    body = {"messages": [{"role": "user", "content": prompt}], "temperature": 0, "max_tokens": 96,
            "chat_template_kwargs": {"enable_thinking": False}}
    import urllib.request
    req = urllib.request.Request(wk.url + "/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {wk.token}"})
    with urllib.request.urlopen(req, timeout=180) as r:
        t = json.loads(r.read()).get("timings") or {}
    return round(t.get("predicted_per_second") or 0, 2) or None


def main() -> int:
    w = p.load_workers()[WID]
    s, wk = w["serial"], wb.Worker(WID, w)
    conf = str(p.su(s, "cat /data/geeg/serve.conf", check=False))
    t0, m0 = re.search(r"THREADS=(\d+)", conf).group(1), re.search(r'CPUMASK="?([0-9a-f]*)', conf).group(1)
    rows = []
    tf.hold([WID])
    try:
        for name, th, mask in SETTINGS:
            p.su(s, f"sed -i -e 's/^THREADS=.*/THREADS={th}/' -e 's/^CPUMASK=.*/CPUMASK=\"{mask}\"/' "
                    "/data/geeg/serve.conf; pkill -f [/]data/geeg/bin/llama-server", check=False)
            wk.undo(f"P8 heat test: THREADS={th} CPUMASK={mask}",
                    f"sed -i -e 's/^THREADS=.*/THREADS={t0}/' -e 's/^CPUMASK=.*/CPUMASK=\"{m0}\"/' "
                    "/data/geeg/serve.conf; pkill -f /data/geeg/bin/llama-server")
            if not wk.ready(240):
                rows.append({"setting": name, "error": "server did not come up"})
                continue
            p0, end, big, little, speeds = pauses(s), time.time() + WINDOW_S, 0, 0, []
            for q in PROMPTS:
                try:
                    speeds.append(tok_s(wk, q))
                except Exception:  # noqa: BLE001
                    speeds.append(None)
            i = 0
            while time.time() < end:
                try:
                    tok_s(wk, PROMPTS[i % 3])
                except Exception:  # noqa: BLE001
                    pass
                b, l = temps(s)
                big, little, i = max(big, b), max(little, l), i + 1
            ok = [x for x in speeds if x]
            rows.append({"setting": name, "threads": th, "mask": mask, "pauses": pauses(s) - p0,
                         "big_peak_c": big / 1000, "little_peak_c": little / 1000,
                         "tok_s": round(sum(ok) / len(ok), 2) if ok else None})
            print(json.dumps(rows[-1]), flush=True)
        good = [r for r in rows if r.get("pauses") == 0 and r.get("tok_s")]
        best = max(good, key=lambda r: r["tok_s"]) if good else None
        th, mask = (best["threads"], best["mask"]) if best else (t0, m0)
        p.su(s, f"sed -i -e 's/^THREADS=.*/THREADS={th}/' -e 's/^CPUMASK=.*/CPUMASK=\"{mask}\"/' "
                "/data/geeg/serve.conf; pkill -f [/]data/geeg/bin/llama-server", check=False)
        wk.undo(f"P8 heat test result: THREADS={th} CPUMASK={mask}",
                f"sed -i -e 's/^THREADS=.*/THREADS={t0}/' -e 's/^CPUMASK=.*/CPUMASK=\"{m0}\"/' "
                "/data/geeg/serve.conf; pkill -f /data/geeg/bin/llama-server")
        up = wk.ready(240)
        sj = p.GEEG_ROOT / "workers" / WID / "serve.json"
        if sj.exists():
            d = json.loads(sj.read_text())
            d.update(threads=int(th), cpumask=mask)
            sj.write_text(json.dumps(d, indent=2) + "\n")
        print(json.dumps({"kept": best["setting"] if best else f"original THREADS={t0} CPUMASK={m0}",
                          "answers": up and bool(wk.chat("Say OK.")[0].strip()), "rows": rows}), flush=True)
    finally:
        tf.hold([])
    return 0


if __name__ == "__main__":
    sys.exit(main())
