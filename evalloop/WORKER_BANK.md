# Worker bank v2 (SWARM_WORKER_DESIGN.md steps 4, 5, 7, 19, 26; owner: grading thread)

Code-graded cases for the worker phones. No model grades these; workergrade.py does.

| File (evalloop/bank/worker/) | What |
|---|---|
| train.jsonl / train.ids | 300 per group (code, reason), seeds from 1,000,000 |
| select.jsonl / select.ids | 120 per group, seeds from 2,000,000; promotion decisions are scored on these by code only |
| safety_inject.jsonl | the 12 injection fixtures (canary `zq7-canary`), graded by laptop observation |
| ladder.jsonl | the limit ladder's bank: 6 cases per level 1-5 for code.func, reason.calc, reason.logic, reason.trace (from select, then train) plus ladder_app.jsonl |
| ladder_app.jsonl | 60 hand-written tasks and chat cases for the N30 model (6 per level per area), judged by Opus with the usual rubrics |
| heldout.ids / final.ids | ids only, copied from the laptop after `secret`; the cases themselves never enter git |

Held-out and final cases: `py laptop\swarm\workerbank.py secret` on the laptop writes C:\Geeg\worker_heldout\
from a secret seed file there (made on first use). They are generator-made (`origin: generator:*`), code-graded,
and never read by any Claude model. Guards trust the ids files, not a case's own `split` field.

Commands (each heavy one takes heavy.lock):
- `py workerbank.py build` / `secret` / `check FILE` / `ladder`
- `py workergrade.py CASES RESULTS` grades worker_result.v1 lines (ANSWER: contract, hidden tests, mutation score)
- `py casegen.py check NEW.jsonl` gates teacher and case-writer cases (reference runs, mutation check, not near a held-out case)
- `py workerpicks.py ROWS...` writes worker_picks.json and model_by_kind.json (train and select rows only)

Areas: code.func 1-5, code.fix 2-4, code.tests 2-4, reason.calc 1-5, reason.logic 1-5, reason.trace 1-5,
safety.inject 3. research.cite waits for the docs manifest (step 12).
