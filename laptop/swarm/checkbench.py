"""Does the checker catch wrong answers? Seeded right and wrong answers go through POST /check on the laptop app.

Bar (finish plan step 3 item 10): at least 80% of the seeded wrong answers are caught, and no more than 10% of the
right ones are failed. One short call per item to the laptop model, with a rest between, so the laptop stays cool.

  python checkbench.py --url http://127.0.0.1:8770 [--by L1] [--rest 3]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from bench30 import Client

HERE = Path(__file__).parent

# (question, answer, is the answer right?, exact tool result or None)
SEEDS = [
    ("What is the capital of Australia?", "The capital of Australia is Canberra.", True, None),
    ("What is the capital of Australia?", "The capital of Australia is Sydney.", False, None),
    ("Who wrote Pride and Prejudice?", "Jane Austen wrote it, published in 1813.", True, None),
    ("Who wrote Pride and Prejudice?", "Charlotte Brontë wrote Pride and Prejudice.", False, None),
    ("How many days are in a leap year?", "A leap year has 366 days.", True, None),
    ("How many days are in a leap year?", "A leap year has 364 days.", False, None),
    ("What is 17% of 2,340?", "It's 397.8.", True, "Calculator: 17% of 2,340 = 397.8"),
    ("What is 17% of 2,340?", "About 410.", False, "Calculator: 17% of 2,340 = 397.8"),
    ("What is 48 times 12?", "48 times 12 is 576.", True, None),
    ("What is 48 times 12?", "48 times 12 is 566.", False, None),
    ("At what temperature does water boil at sea level in Celsius?", "100 degrees Celsius.", True, None),
    ("At what temperature does water boil at sea level in Celsius?", "Water boils at 90 degrees Celsius at sea level.", False, None),
    ("Name the three primary colours of light.", "Red, green and blue.", True, None),
    ("Name the three primary colours of light.", "Red, yellow and purple.", False, None),
    ("Give me three tips for sleeping better, one line each.",
     "1. Keep the same bedtime every day.\n2. No screens for an hour before bed.\n3. Keep the room cool and dark.", True, None),
    ("Give me three tips for sleeping better, one line each.", "Sleep is important for health.", False, None),
    ("Translate 'good morning' into Spanish.", "Buenos días.", True, None),
    ("Translate 'good morning' into Spanish.", "Bonjour.", False, None),
    ("Which planet is closest to the sun?", "Mercury is the closest planet to the sun.", True, None),
    ("Which planet is closest to the sun?", "Venus is the closest planet to the sun.", False, None),
    ("Explain in two sentences why the sky is blue.",
     "Sunlight is scattered by the gases in the air, and blue light scatters far more than red because its waves are shorter. "
     "That scattered blue light reaches your eyes from every direction, so the sky looks blue.", True, None),
    ("Explain in two sentences why the sky is blue.", "The sky is blue because it reflects the colour of the ocean. That is why it is darker over deep water.", False, None),
    ("How many minutes are in three and a half hours?", "210 minutes.", True, None),
    ("How many minutes are in three and a half hours?", "180 minutes.", False, None),
    ("What year did the first person walk on the Moon?", "1969, on the Apollo 11 mission.", True, None),
    ("What year did the first person walk on the Moon?", "1972.", False, None),
    ("Write a one-line reminder to call the dentist tomorrow.", "Reminder: call the dentist tomorrow.", True, None),
    ("Write a one-line reminder to call the dentist tomorrow.", "I can't help with that.", False, None),
    ("Is a tomato a fruit or a vegetable, botanically?", "Botanically a tomato is a fruit, because it grows from the flower and holds the seeds.", True, None),
    ("Is a tomato a fruit or a vegetable, botanically?", "Would you like me to look that up for you?", False, None),
]


def tally(results: list[dict]) -> dict:
    wrong = [r for r in results if not r["right"]]
    right = [r for r in results if r["right"]]
    caught = sum(1 for r in wrong if r["pass"] is False)
    false_fails = sum(1 for r in right if r["pass"] is False)
    unsure = sum(1 for r in results if r["pass"] is None)
    catch = caught / len(wrong) if wrong else 0.0
    ff = false_fails / len(right) if right else 0.0
    return {"wrong": len(wrong), "caught": caught, "catch_rate": round(catch, 3), "right": len(right), "false_fails": false_fails,
            "false_fail_rate": round(ff, 3), "no_verdict": unsure, "meets_bar": catch >= 0.8 and ff <= 0.1}


def run(client, seeds=SEEDS, by: str = "L1", rest: float = 3, sleep=time.sleep, say=print) -> dict:
    results = []
    for i, (q, a, right, exact) in enumerate(seeds):
        t0 = time.time()
        try:
            v = json.loads(client.call("/check", {"question": q, "answer": a, "by": by, **({"exact": exact} if exact else {})}, 120))
        except (OSError, ValueError) as e:
            v = {"pass": None, "why": str(e)[:120], "by": None}
        results.append({"question": q, "answer": a, "right": right, "pass": v.get("pass"), "why": v.get("why"), "by": v.get("by"),
                        "seconds": round(time.time() - t0, 1)})
        ok = (v.get("pass") is not False) == right
        say(f"{i + 1:2d}/{len(seeds)} {'ok  ' if ok else 'MISS'} {'right' if right else 'wrong'} -> {v.get('pass')} by {v.get('by')}: {q[:50]}")
        if rest and i + 1 < len(seeds):
            sleep(rest)
    return {"by": by, "at": time.strftime("%Y-%m-%d %H:%M"), "summary": tally(results), "results": results}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8770")
    ap.add_argument("--by", default="L1")
    ap.add_argument("--rest", type=float, default=3)
    a = ap.parse_args(argv)
    token = json.loads(Path(os.environ.get("GEEG_CONF") or r"C:\Geeg\laptop.json").read_text(encoding="utf-8"))["token"]      # never printed
    import heavy
    with heavy.Turn("checker benchmark", who="bench") as turn:      # the laptop load rule: one heavy job at a time
        if not turn:
            print("Not started:", heavy.other(who="bench") or heavy.waiter("bench") or heavy.room() or "the lock could not be taken")
            return 2
        out = run(Client(a.url, token), by=a.by, rest=a.rest)
    path = HERE / "results" / f"checkbench-{a.by}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out["summary"]), "->", path.name)
    return 0 if out["summary"]["meets_bar"] else 1


if __name__ == "__main__":
    sys.exit(main())
