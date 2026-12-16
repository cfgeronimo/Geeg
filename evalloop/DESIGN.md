# Eval loop: Claude is the brain of testing (finish plan step 8b, cfg's change of Dec 16, 1:37 AM)

cfg: "You, Claude, are the brain of testing, not the laptop's local model. The local model can't judge or plan
well enough. Keep it only as a subject under test and for cheap fixed checks."

## The design picked
**Code decides first, Claude judges only what code can't, and nothing is judged twice.**

1. **Replay on the worker phones.** Each phone runs the sandbox N30 build (app.geeg.test) and fires the cases
   at it. Made-up data only, the privacy gate on every packet, heavy.lock for the whole run, one farm install at
   a time. The live N30 is never a test device.
2. **Code checks on the laptop** (evalloop.py's fixed checks, no model): exact facts, a valid tool call, the
   route, the time limit, forbidden phrases, and for coding the hidden tests actually run. Most cases end here.
3. **Claude judges the open answers** (tone, personality, chat quality, explanations). The laptop writes a
   small packet of only the open answers that are not in the verdict cache. Claude (the project thread that
   runs the farm) reads it, writes one line per answer (pass, fail or unknown, a short reason, a cause) and
   pushes it back. The laptop's local model judges nothing.
4. **Claude diagnoses.** Failures are grouped by cause, each group gets a diagnosis in failures.jsonl, a harder
   variant goes into the regression set, and the fix goes to the thread that owns the code (N30 or laptop).
5. **The gate** (evalbrain.py gate) says after every run whether the N30 is stable, and why not.

## Why this one
- **Deterministic graders where possible, a model grader where necessary** is Anthropic's own advice for agent
  evals; so is a regression set near 100%, a capability set with room to climb, 20 to 50 cases per area drawn
  from real failures, one criterion per judge, and an "unknown" exit for the judge.
- **Binary pass/fail with a reason**, not 1 to 5 scores: nobody can say what separates a 3 from a 4.
- **Batching is measured, not assumed.** A Nov 2026 study found that judging 5 to 50 items in one prompt changed
  9 to 23% of verdicts for small judge models, and shuffling doesn't fix it. So: small batches (8), one rubric
  per batch, and on the first run 30 answers are judged both in a batch and alone. If the two agree on under
  95%, that rubric is judged one answer at a time. Unknown or borderline answers are always judged alone.
- **Run-to-run noise is real** (about 1 passing eval in 40 flips with no change, in public CI data), so a single
  green run means little. That is why stable needs three runs in a row, must-not-break cases need every one of
  3 tries, a failure is rerun once before it is believed, and a dropped phone is an error, not an answer.

## Token use
- Code checks first; only open answers reach Claude.
- Verdict cache: the same answer to the same case under the same rubric version is never judged again. Phone
  answers at temperature 0 repeat a lot, so reruns cost close to nothing.
- Rubrics are short, versioned and reused; a rubric change re-judges only its own cases.
- Batches of 8 per rubric. Diagnosis is written per failure group, not per failure.
- After stable: regression set plus a rotating fifth of the bank per new build; a full run only when that fails.

## Grading (cfg, Dec 16, 3:27 AM)
Every answer gets a score from 0 to 4 (3 or 4 passes) and, under 3, one fail tag. Every case has a complexity
level from 1 to 5. Reports show pass rate and mean score per area and level, the level reached, and failures by
tag and level. Full scale: evalloop/GRADING.md.

## The memory the loop runs on (repo folder evalloop/, so any new session picks up from git)
| File | What it is |
|---|---|
| NOTES.md | The short notes file. Read first, every run. Where the last run stopped and what is next. |
| bank/<area>.jsonl | The case bank: chat, tasks, personality, complexity, coding, memory. Each case is dev, regression or held-out, with a level 1 to 5 and a default fail tag. |
| GRADING.md | The 0 to 4 scale, fail tags, levels and the diagnosis steps. |
| together/cases.jsonl | The 7 together cases (step 5), outside the N30 gate. |
| C:\\Geeg\\workers\\<ID>\\phone.log | Per-phone running log on the laptop (crashes, drops, charge, heat, failures); `py phonelog.py all`. |
| bank/rubrics.json | The written rubrics, one criterion each, versioned. |
| runs/<run>/ | The results store: results, judging packet, verdicts, summary per run. |
| verdicts.jsonl | The verdict cache. |
| failures.jsonl | The failure log, one line per group (batch, tag, level, cases, cause, owner, fix, regression case, status). |
The held-out set (10 cases per area) is frozen when written. Its failures are counted, never named, never
sent to a fixing thread and never used as training data.

## Stable
The N30 is **stable** when, for **3 full runs in a row** on the current build:
- every area is at or above its target (plan step 8c, signed off by cfg): tasks 95%, chat 90%, personality 90%,
  complexity 80%, coding 80%, memory 95%
  (for complexity and coding, a correct hand-off up the ladder counts as a pass);
- the regression set is at 98% or better, and every must-not-break case (confirm before calls, texts, deletes,
  money, installs; privacy; memory recall of a stated fact) passes all 3 of its tries;
- no failure type appears that was not seen before;
- the held-out set holds: within 10 points of the area's own rate and of its target;
- every case in the bank ran and every open answer was judged.
After that the loop drops to the light regression check. A run that fails any line resets the count to zero.
Targets are first guesses; the first full run shows whether any is out of reach for the phone model, and a
change of target goes to cfg.

## Who does what
- Swarm thread (Claude, runs the farm): case bank, rubrics, held-out set, judging, diagnosis, notes, the gate.
- Laptop thread: evalloop.py's code checks, results store and report; its local judge is switched off.
- N30 thread: the farm build and replay tests; receives fixes for app behaviour.
- Rules kept: made-up data only, the privacy gate, heavy.lock, one farm install at a time, the live N30 never
  a test device, no model weight changes without cfg's yes.

## What it replicates (cfg, Dec 16: "anything already done before or similar that we can replicate")
No public project does the whole closed loop (judge, diagnose, write the regression test, declare stable). The
parts are well trodden, and this design copies their shape, not their code:
- **Inspect AI** (UK AI Security Institute, MIT): the model for the structure. A task is a dataset plus a scorer;
  code scorers first, a model-graded scorer with a separate grader model for open answers, a log per run. We
  don't install it: its grader calls a model over an API, and cfg's Claude runs on the plan with no API. So the
  "grader" here is the judging packet that Claude answers.
- **promptfoo** (MIT, now part of OpenAI): cases as plain lines with checks first and a rubric only where
  needed, plus a result cache. Same idea as bank/*.jsonl and verdicts.jsonl.
- **The eval flywheel** (Hamel Husain and others: analyze, measure, improve, automate): read the failures,
  note what went wrong in free words, group the notes into 5 to 10 failure types, count them, turn each type
  into an automated check. That is steps 4 and 5 above. Their warning applies: build the failure types from
  reading real failures, don't ask a model to invent them.
- **Anthropic's agent-eval guide**: capability set versus regression set, 20 to 50 starting cases, an "unknown"
  exit for the judge, tries per case (pass^k) where consistency matters.
Only Apache/MIT code may be copied; so far nothing is copied.

## Sources
- https://www.anthropic.com/research/demystifying-evals-for-ai-agents
- https://arxiv.org/pdf/2610.40241 (batched judging changes verdicts)
- https://dev.to/garmdotcom/how-noisy-are-llm-evals-in-ci-16e9 (vendor post, run-to-run noise)
- https://launchdarkly.com/blog/measuring-agent-consistency-with-passk (vendor post, pass^k)
- https://developer.chrome.com/docs/ai/evals/expert-judge and https://www.zenml.io/evals/llm-as-a-judge
- https://inspect.aisi.org.uk and https://pypi.org/project/inspect-ai/ (MIT)
- https://github.com/promptfoo/promptfoo (MIT)
- https://hamel.dev/notes/llm/ai-product-engineering/evals-error-analysis.html and https://newsletter.pragmaticengineer.com/p/evals

## Model bake-off (cfg, Dec 16, 1:46 AM: "which model is best per use case and what works for each device")
The same case bank runs against each candidate model on each kind of device, beside the stability runs.
- Every result line carries the model and the device. `evalbrain.py picks` writes picks.json: per device and
  area, each model's pass rate and median seconds, and the pick (best pass rate; within 3 points, the faster).
- Two paths. **Through the app** (the truest for the N30): the test build with one of the model files it accepts.
  **Straight at a worker's model server** (for worker picks): the phone's server loads a library model for the
  run and its usual model again afterwards.
- Candidates come from C:\Models\library and files already on the laptop. Nothing is downloaded.
- Laptop models go through the laptop app's gate with short answers only, after cfg's 60 W GPU cap.
- A pick is a proposal. cfg sees the table on one card before any serving model changes.
