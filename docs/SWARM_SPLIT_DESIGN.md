# Swarm split process: full design and build plan

Design only. Written Dec 16, 2026, for cfg's ask (15:54Z): "send the swarm split process to be worked on
researched with how it will be implemented." No code, device or laptop changes were made for this doc,
and nothing here touches the running bake-off.

Builds on `/mnt/project-files/geeg/research/SWARM_SPLIT_RESEARCH.md` (plan step 9c, decisions D1 to D10)
and keeps its rules: the laptop merges and writes code, Opus only plans and steers, merges stay short.
Code read for this doc: swarm line at afa5e28 (waves.py, charge.py, privacy.py, agent_hub.py, workmem.py,
evalbrain.py), laptop line at 7af9eaf (laptop_app.py Jobs, ladder.py, learner.py, helm.py, relay.py,
codetools.py, sandbox.py), N30 line at 31a9ad9 (AGENTS.md, docs/devices/, TaskPlacement.kt).

Marks: **[Code]** read in the repo, **[Measured]** from earlier runs in the device files, **[Source]**
an outside project or paper (section 13), **[Mine]** a design choice made here.

---

## 0. The answer in five lines

1. **One process, many models.** The logic lives in a fixed pipeline (intake, plan, contract, schedule,
   verify, merge) run by code on the laptop. Models only fill in steps that have a fixed input and a
   fixed output format, so any device can swap its model and the pipeline stays the same.
2. **Split is for width and for accuracy, not speed.** Measured: the laptop 9B writes about 38 tok/s and
   one phone 5 to 9 tok/s; with the power rule (3 phones at once) the swarm writes about 18 to 25 tok/s
   together [Measured]. So a split only wins when a job has several independent pieces, when votes and
   code checks catch errors a single model makes, or when the laptop model is busy or off.
3. **The N30 decides, the laptop conducts, the phones do steps, code checks.** The N30 scores the task
   and keeps everything personal. The laptop app plans (local model, or Opus when chosen), schedules,
   checks and merges. Phones answer one short step each. Code (sandbox, Python math, date library) is
   the first judge whenever an answer can be computed.
4. **Every step has an owner, an input, an output and a fallback.** The fallback chain is always the
   same: retry on another device, then one tier up, then solo on the laptop, then an honest "not sure"
   on the N30. Nothing silently disappears.
5. **Built in 12 small steps** on the laptop app's existing Jobs code, each with its own tests, and
   measured by the four-arm loop (A phone alone, B laptop alone, C Opus plan + swarm + laptop merge,
   D laptop plan + swarm + laptop merge) inside the approved Batch Flow.

---

## 1. The whole flow (text diagram)

```
 cfg (voice/text/file)
        |
        v
+-------------------- N30 (master, personal) --------------------+
| 1 INTAKE   classify kind, score 0-10, input types, privacy cut |
|            -> SOLO_N30 | SOLO_LAPTOP | SPLIT | OUTSIDE(cfg opt) |
| personal facts stay here; the task card is scrubbed            |
+--------------------------|-------------------------------------+
                           | task card (USB/Wi-Fi, /v1 hand-off)
                           v
+-------------------- LAPTOP APP :8770 (conductor) --------------+
| 2 PLANNER   tier P1 laptop model / P2 Opus (claude -p, capped) |
|             -> plan.v1 (DAG of steps)  -> PLAN CHECK (code)    |
| 3 CONTRACT  each step = subtask.v1 (fixed schema)              |
| 4 REGISTRY  devices x models x kinds (learner DB + /props)     |
| 5 SCHEDULER DAG list-scheduling under the power gate:          |
|             waves of <=3 phones, 20 s apart, 1 of P1/P2/P4,    |
|             charge.py cap, heat/RAM/battery stops, leases      |
+----|------------------|-------------------|--------------------+
     v                  v                   v
  P1..P8 phones      laptop L1 gate      code tools / sandbox
  (llama-server,     (400 tok, 25 s,     (python math, dates,
   agent packets)     60 s rest; sim      tests on :8779)
                      while l1.off)
     |                  |                   |
     +--------> 6 VERIFY: hard checks -> format -> self-check by code
                          -> votes -> checker model (other family)
                          -> conflict rule
                           |
                           v
                 7 MERGE (laptop model, short, in pieces)
                   code assembles code; model writes the words
                   score + "how I got this"; fallback: solo laptop
                           |
                           v
+-------------------- N30 ---------------------------------------+
| 8 DELIVER  re-insert personal details, final cheap check,      |
|            speak/show, ask cfg's yes for any send or action    |
+----------------------------------------------------------------+
 9 LOG + LEARN  job.jsonl, tokenlog, per-device Discord lines,
                learner tables, arms A-D per batch, failures -> tests
```

Routes beside the main one:
- **Laptop route:** the N30 hands the whole task to the laptop, which answers solo (ladder: phone, L1,
  helm) without a split. This is today's `/v1` hand-off [Code].
- **Outside-model route:** a step or the whole task goes to an outside model through an adapter. Opus
  (cfg's plan via `claude -p`) may plan. A paid model (DeepSeek) or a free cloud model (relay C1..C8)
  runs only when cfg picks it for that task or turns it on; nothing personal goes to either [Code:
  relay.py starts every provider on hold; AGENTS.md rules 3 and 6].

---

## 2. Layer 1: task intake (owner: N30, mirrored on the laptop)

### 2.1 Input types
| Type | How it arrives | What intake extracts |
|---|---|---|
| text | typed or chat | words, named deliverables, constraints |
| voice | Moonshine transcript | same as text, plus "spoken" flag (answer must be short first) |
| code | pasted code, repo path, "build/fix" ask | language, files named, tests named |
| files | attachment, project file on N30 or laptop | size, kind (pdf, csv, md), personal or not |
| research | "compare", "look into", "find" | angles named, need for web |
| actions | "text Sam", "book", "play" | actions that need cfg's yes (RiskyAction) |

### 2.2 Complexity score (code only, no model) [Mine, built from ladder.difficulty and TaskPlacement]
Score 0 to 10, summed from cheap signs:

| Sign | Points |
|---|---|
| kind CODE_OR_BUILD or BIG_THINKING (TaskPlacement) | +3 |
| kind LONG_RESEARCH | +2 |
| named deliverables (items joined by "and", commas, a list) | +1 each, max +3 |
| order words ("then", "after", "before", "by noon") | +1 |
| HARD words (ladder.HARD) | +2 |
| over 220 words, or a file over 4,000 tokens | +2 |
| code or file input | +1 |
| an action needing a yes | +1 (and flags `needs_yes`) |
| past result for this kind (learner: solo pass rate under 70%) | +1 |

Level = 1 (0 to 1 points), 2 (2 to 3), 3 (4 to 5), 4 (6 to 7), 5 (8+). Level matches the eval bank's
1 to 5 labels so tests and real use speak the same language.

### 2.3 Solo or split (the threshold)
```
level 1-2                      -> SOLO_N30 (ladder from the phone up as today)
level 3                        -> SOLO_LAPTOP (ladder)
level 4-5 and width >= 2       -> SPLIT, if the kind is "promoted" (see 10.3), or cfg said "use the swarm",
                                  or a test arm asks for it
level 4-5 and width 1          -> SOLO_LAPTOP with votes (one step, 2-3 phones vote, laptop checks)
laptop unreachable             -> SOLO_N30 light answer + "I'll finish it when the laptop's back"
cfg picked an outside model    -> OUTSIDE (only that task)
```
`width` = the number of deliverables that do not depend on each other (from 2.2). Until a kind is
promoted by the four-arm loop, real requests use split only when cfg asks; tests always run all arms.
This follows the research's finding that a split never speeds up a small job [Measured: routing ladder].

### 2.4 The task card (what leaves the N30)
```json
{"card": "task.v1", "id": "n30-20261216-0042", "level": 5, "kind": "CODE_OR_BUILD",
 "route": "SPLIT", "input_types": ["text", "code"], "goal": "<scrubbed request>",
 "deliverables": ["parser", "shift", "writer", "tests"], "constraints": ["python stdlib only"],
 "personal_slots": {"P_1": "kept on N30"}, "needs_yes": [], "spoken": false,
 "budget_s": 300, "outside_ok": false, "created": 1765900000}
```
Personal words are replaced by slots (`P_1`, `P_2`) before the card leaves; the N30 keeps the map.
The laptop holds a synced read copy of memory, so the laptop may fill a slot for its own merge when the
answer needs it, but no slot value is ever put into a phone step or an outside step [AGENTS.md rule 3].

---

## 3. Layer 2: planner (owner: laptop app)

### 3.1 Who plans at each tier
| Tier | Planner | When |
|---|---|---|
| P0 | none (template plan in code) | known shapes: "compare A, B, C on X, Y" makes one step per pair; votes-only for width 1 |
| P1 | laptop model (L1 through the gate; Haiku stand-in marked simulated while `l1.off`) | default for level 4 and for level 5 kinds where arm C has not beaten arm D by 5 points |
| P2 | Opus (helm, `claude -p`, no tools, capped) | level 5 kinds where C beats D by 5 points; or a replan after a failed P1 plan; or cfg asks |
| P3 | outside model | only if cfg picked one for this task |

Opus never answers a step, never merges and never writes code (cfg, Dec 16 3:53 AM PT) [Code: D3].
Code, not the planner, picks devices: the planner names a kind and a size class only.

### 3.2 Plan format (plan.v1)
```json
{"plan": "plan.v1", "job": "j-0042", "planner": "L1|helm|template", "goal": "...",
 "facts": ["facts and constraints copied from the card"],
 "trap": "the thing a quick answer gets wrong, or empty",
 "steps": [ <subtask.v1>, ... ],               // 1 to 6 steps (MAX_PARTS = 6 today)
 "merge": {"style": "answer|report|code", "order": ["s1","s2"], "max_tokens": 400,
           "accept": ["each deliverable is present", "tests pass"]},
 "budget_s": 300}
```

### 3.3 Plan check (code, before anything runs)
1. Valid JSON against the schema; 1 to 6 steps; ids unique.
2. Dependencies point only to earlier steps; the graph has no cycle.
3. Every deliverable in the card is covered by at least one step (word match on the deliverable names).
4. Every step has an output format and at least one check (section 7).
5. Kinds are known (`MIN_MODEL_B` keys); size class is S, M, L or XL.
6. No step text carries a personal slot value or fails `privacy.screen` [Code: privacy.py].
7. In tests: the plan text does not contain the case's expected answer (the earlier rule).
8. Predicted time (registry speeds x step tokens, through the wave plan) fits `budget_s`.
9. Steps a code tool can do (arithmetic, dates, sorting, counting) are marked `code_able` and go to code.

A plan that fails gets one replan by the same planner with the list of failures; a second failure moves
one tier up (P1 to P2) if Opus is on and in budget, else the job runs SOLO_LAPTOP and records `plan` as
the failure tag.

---

## 4. Layer 3: the subtask contract (subtask.v1)

One schema for every step. A model sees only the rendered prompt; the contract is for code.
```json
{"id": "s3", "job": "j-0042", "kind": "draft",            // MIN_MODEL_B key
 "size": "M",                                              // S<=1B, M 2B, L 4B, XL 9B and up
 "title": "write shift_times(lines, seconds)",
 "inputs": {"text": "...", "from": ["s1"], "ctx": "fp:9a1c"},   // earlier outputs, context fingerprint (ctxjobs)
 "template": "code.function.v1",                           // prompt template id (prompts/split/)
 "vars": {"lang": "python", "signature": "def shift_times(lines: list[str], seconds: float) -> list[str]"},
 "output": {"format": "code", "lang": "python", "max_tokens": 350,
            "schema": null},                               // number | short_text | list | json | code | verdict
 "checks": ["hard", "format", "exec:tests/s5", "checker"], // in order, cheapest first
 "votes": {"start": 1, "max": 3, "lead": 2},               // 1 = no vote; code steps vote by tests, not by text
 "limits": {"ctx_tokens": 2048, "thinking": false, "temperature": 0.2},
 "timeout_s": 90,                                          // PART_DEADLINE_S today
 "retries": {"same": 0, "other": 1, "up": "L1"},           // then up one tier
 "deps": ["s1"], "code_able": false, "privacy": "work-only",
 "priority": 2, "est_tokens": {"in": 600, "out": 300}}
```
Rules:
- Output formats are small and checkable: a number, a short text, a list, a JSON object with a schema,
  code in one language, or a pass/fail verdict. Where the server allows it, JSON steps use
  `response_format` with a strict schema (already used for plans and checks) [Code].
- Templates are plain text with `{vars}`, one file per template, versioned (`code.function.v1`). The
  adapter wraps them for the model family (section 9), so the template never names a model.
- `est_tokens` comes from the learner's answer-length table (`record_answer_len`) [Code].

---

## 5. Layer 4: capability registry (owner: laptop app; human view in docs/devices/)

### 5.1 One record per device and model
```json
{"device": "P7", "hw": {"name": "Pixel 4", "ram_gb": 6, "soc": "SD855", "draw_class": "low",
                        "battery_health": "ok", "link": "usb:18097", "backup_link": "wifi"},
 "model": {"file": "Qwen3.5-4B.IQ4_XS.gguf", "sha256": "...", "family": "qwen", "size_b": 4,
           "quant": "IQ4_XS", "ctx": 4096, "adapter": "llama_server"},
 "speed": {"pp_tps": 40, "tg_tps": 5.2, "n": 120},                 // learner.learn_speed
 "skills": {"draft": {"pass": 0.78, "first_try": 0.64, "mean_s": 31, "n": 40}, ...},   // learn_quality(+_len)
 "live": {"online": true, "busy": false, "cpu_c": 61, "batt_c": 33, "batt_pct": 72, "charging": false,
          "free_mb": 1400, "lease": null},
 "limits": {"stop_cpu_c": 85, "stop_batt_c": 45, "min_free_mb": 300, "low_batt_pct": 20},
 "state": "active"}                                                 // probation | active | held | off
```
Sources: `workers.json` (hardware, never reassigned), llama-server `/props` and `/health` (model file,
ctx), the learner DB (speed, skills, decay 0.98 a day), the guard and charge readings (heat, battery),
the memory guard (free RAM) [Code]. The device files in `docs/devices/` stay the human summary, written
by the manager after each batch from the same numbers (AGENTS.md rule 11).

### 5.2 How a new model registers itself
1. A model swap happens only with cfg's yes (unchanged). After it, the phone's server reports a new
   file hash in `/props`.
2. The registry marks the pair `probation`, keeps the old skill rows under the old model key, and starts
   the new key at its size prior (`size_prior`) [Code: learner].
3. A calibration pack runs on idle time inside the wave rules: 5 made-up cases per kind, practice only,
   never cfg's data. It fills speed and first skill rows.
4. With 5 results per kind the pair goes `active` for kinds whose pass rate clears `MIN_MODEL_B` and
   the kind's floor. Until then it gets no real steps.
5. An outside model registers the same way through its adapter config, but starts `held` (relay.py's
   "on hold"), and paid ones stay held until cfg picks them for a task.

---

## 6. Layer 5: scheduler (owner: laptop app)

### 6.1 What it must respect (all from cfg's rules)
- Waves: at most 3 phones working at once (`MAX_ACTIVE=3`), each start at least 20 s after the last,
  at most one of P1, P2, P4 per wave; no new phone while heavy.lock is held for laptop GPU work [Code:
  waves.Gate].
- Charging: `charge.py auto` (idle phone at 50% or more paused, under 40% charges, total about 2.5 A,
  all resume at the end); phones come back one at a time after a cut [Code: charge.py].
- Heat and RAM: pause a phone at 85 °C CPU or 45 °C battery; stop its server under 300 MB free for 30 s;
  skip a phone whose battery is low; P8's battery is dead, so P8 only runs while on charge and never
  first in a wave [Code: guard; Measured].
- Laptop: one L1 answer at a time through the gate (400 tokens, thinking off, 25 s cut, 60 s rest);
  while `l1.off` the Haiku stand-in answers and the result is marked simulated [Code].

### 6.2 The method: DAG list scheduling with power slots [Mine; Source: HEFT-style list scheduling,
LLMCompiler's task-fetching unit]
```
ready = steps whose deps are done
loop:
  for step in ready, highest priority first (critical path length, then priority):
     if step.code_able: run in code tools now (no slot needed)
     candidates = registry devices where state=active, fits(kind,size), not hot, not low battery,
                  not leased, family allowed by privacy class
     score(dev) = expected_finish(dev)                     # wait for a slot + tokens / tg_tps
                  * (1 + 0.5 * (1 - pass_rate(kind, model)))
                  - 0.1 * cache_affinity(dev, template)     # same template as its last step: warm prompt
     pick best; ask waves.Gate for a slot (blocks for the 20 s gap and the high-draw rule)
     lease the device for timeout_s (agent packet /agent/next), start the step
  on result: verify (section 7); mark done or retry/reroute
  on lease expiry or device offline: free the lease, mark device held, re-queue the step on another
     device (retries.other), else up one tier
  straggler: a step past 1.5x its expected time while a slot is free gets a backup copy on another
     device; the first verified answer wins, the other is cancelled [Source: MapReduce backup tasks]
until all steps done or budget_s spent (then SOLO_LAPTOP with what is verified so far)
```
Votes are scheduled as extra copies of a step: start with `votes.start` copies (2 for short answers),
add one copy at a time until one answer leads by `votes.lead` or `votes.max` is reached [Source: MAKER].
With 3 phones per wave, a 2-copy vote plus one other step fills a wave.

Each phone keeps one kind of work for a run where possible, so its cached prompt prefix is reused
(llama-server prompt cache) [Measured: routing ladder research; Source: llama.cpp server].

---

## 7. Layer 6: context and memory (owner: N30 for personal, laptop for work)

| Layer | Who holds it | Goes to phones? | Goes outside? |
|---|---|---|---|
| Personal memory, chats, names, contacts | N30 master; laptop synced read copy | Never | Never (Opus helm only for cfg's own chat, as today) |
| Task card (scrubbed, with slots) | N30 -> laptop | Only step-sized pieces | Only if cfg picked an outside model |
| Job state (plan, steps, results, checks) | laptop DB `jobs`, `job_parts` + `D:\Geeg\jobs\<id>\` | No | No |
| Step context (inputs + earlier outputs it depends on) | packet built per step | Yes, through `privacy.gate` | Only with cfg's pick |
| Work memory (proven fixes, patterns, lessons) | phones + laptop combined pool | Proven items for that family and kind | No |

- **Nothing lost between steps:** every step result, check and vote is written to the jobs DB before the
  next step starts; files go to the job folder. A power cut resumes from the DB: steps marked running
  with an expired lease go back to the queue [Code: jobs table; recover.py pattern].
- **Small context per step:** a step gets only its inputs, the outputs of its deps (cut to
  `limits.ctx_tokens`, longest first trimmed), and up to 3 proven work-memory items. Shared context goes
  by fingerprint (`ctxjobs.py`), so a phone that already has it is not sent it again [Code].
- **No leaks:** every packet passes `privacy.gate` right before it leaves; a hit refuses the step and the
  job records `privacy` (never "edited and sent") [Code]. Personal slots are re-filled only on the N30
  (or in the laptop's merge when the slot is needed for wording, never in a step).

---

## 8. Layer 7: verification (owner: laptop app; code first)

Checks run cheapest first and stop at the first fail:

| # | Check | Who | Catches |
|---|---|---|---|
| V0 | hard checks | code (`hard_check`, `cheap_check`) | empty, refusal, repeats, cut off, offers instead of answers |
| V1 | format | code | wrong JSON, wrong type, too long (red flag: over 1.5x max_tokens is dropped, not counted) [Source: MAKER] |
| V2 | self-check by computing | code tools | math re-done in Python, dates with `datetime`, units, sums, sort order; code run against tests in the sandbox (:8779) |
| V3 | votes | scheduler | first answer to lead by 2 wins; no leader after max copies goes up one tier |
| V4 | checker model | another device, other family where one is free (0.8B checker, or L1) | answers that do not do what the step asks (`CHECK_PROMPT`) |
| V5 | final acceptance | laptop (cheap checks + ladder judge from another device) | the merged answer misses a deliverable or contradicts a step |

**Conflict rule** (when results disagree):
1. A result code can verify beats any model's opinion.
2. Votes beat a single answer; a lead of 2 beats a split vote.
3. A checker's fail beats a pass from the same family.
4. Still split: the higher tier (L1, then Opus as a steer only) picks between the answers, with both
   shown; it may not write a new answer.
5. Still split: the merge keeps both and says "not sure" with the two options. It never picks silently.

In tests, Claude grading stays the judge of the final answer (grading thread); in live use, V5 is the
last check.

---

## 9. Layer 8: merge (owner: laptop model, through the gate)

- **Input:** the plan's merge block, and per step: id, title, verified answer, votes (for/against),
  checker verdict, and whether code verified it. Never raw unverified answers.
- **Code assembles code.** For coding jobs the files are put together by code from verified steps; the
  sandbox runs all tests; the model writes only the short explanation [Source: Agentless keeps
  localize, repair, validate as fixed stages].
- **Short merges** (cfg 12:17Z): one call of at most 400 tokens. A longer answer is merged in pieces
  (one section per call, in plan order, 60 s rests), then joined by code [Source: Skeleton-of-Thought,
  outline then expand].
- **Score:** merge score = mean over steps of (1.0 code-verified, 0.8 vote lead with checker pass, 0.6
  checker pass only, 0.3 unverified) x coverage (deliverables present / named). Below 0.6 the result is
  marked "unsure".
- **Explain:** one plain line for cfg: "Split into 4 parts on 3 phones; 3 checked by running the code,
  1 by two phones agreeing; 41 s."
- **Fallback to solo:** if the merge fails V5, the score is under 0.5, or the budget is spent, the
  laptop answers solo (or the baseline answer already computed is used) and the job records the split
  as a loss for that kind.

---

## 10. Layer 9: model adapters (owner: laptop app)

One interface; plugging in a model is a line in `adapters.json`.
```python
class ModelAdapter(Protocol):
    id: str                       # "P3", "L1", "helm", "C1", "deepseek"
    family: str                   # qwen, gemma, claude, deepseek ... (for "other family" checks)
    cost: str                     # free_local | plan_capped | paid
    leaves_home: bool             # True for helm, cloud and paid
    def caps(self) -> dict        # ctx, json_schema, grammar, max_tokens, thinking
    def health(self) -> dict      # online, busy, heat, battery, free RAM
    def render(self, template: str, vars: dict, system: str) -> dict   # wraps for this family
    def complete(self, req: dict, timeout_s: float) -> dict
        # -> {"text", "finish", "tokens_in", "tokens_out", "seconds", "simulated": bool}
```
| Adapter | Wraps | Notes |
|---|---|---|
| `phone_llama` | llama-server on a phone (USB 127.0.0.1:18091 to 18098, Wi-Fi backup) or the agent packet route | JSON schema via `response_format`; no mlock; one step at a time |
| `laptop_gate` | the laptop app's L1 gate | 400 tokens, 25 s cut, 60 s rest; returns `simulated: true` while `l1.off` |
| `helm` | `claude -p` on cfg's plan (helm.py) | plan and steer only; capped; tokens in their own column |
| `relay` | OpenAI-compatible cloud models (relay.py C1 to C8) | held until cfg turns one on; no personal text |
| `paid` | DeepSeek and others | only when cfg picks it for that task; refuses personal text |
| `n30` | the N30's own model | intake and delivery only; never a step worker for others |
| `code` | codetools, sandbox, Python | the "model" for code-able steps; free, exact |

```json
{"adapters": [
  {"id": "P1", "type": "phone_llama", "url": "http://127.0.0.1:18091", "family": "qwen", "cost": "free_local"},
  {"id": "L1", "type": "laptop_gate", "url": "http://127.0.0.1:8770", "family": "qwen", "cost": "free_local"},
  {"id": "helm", "type": "helm", "family": "claude", "cost": "plan_capped", "roles": ["plan", "steer"]},
  {"id": "C1", "type": "relay", "port": 18201, "family": "llama", "cost": "free_cloud", "state": "held"}]}
```

---

## 11. Layer 10: logging and learning (owners: laptop app; swarm and manager after each batch)

- **Per job:** `D:\Geeg\jobs\<id>\job.jsonl`, one line per event (card, plan, plan check, step start,
  result, check, vote, retry, reroute, merge, deliver) with device, model, tokens and seconds.
- **Tokens:** every adapter call goes to `tokenlog` with its source (N30, L1, P1 to P8, helm, cloud,
  paid); Opus tokens stay in their own column [Code: tokenlog.py, swarmtokens.py].
- **Discord:** one short line per step per device to that device's channel through the existing outbox
  (no step text, no personal words: "P3 draft s3 pass 28 s"), and one job line to the swarm channel
  [discord-hub]. Phone logs keep going to `C:\Geeg\workers\<ID>\phone.log`.
- **Learning in real use:** each verified step updates `learn_quality` and `learn_speed`; 1 job in 10 is
  also run solo on the laptop (`BASELINE_RATE`) so split vs solo is known per kind [Code: learner].
- **Learning per batch (the four-arm loop):** each level 4 and 5 case runs in arms A (phone alone), B
  (laptop alone), C (Opus plan + swarm + laptop merge), D (laptop plan + swarm + laptop merge). Kept per
  kind: split is promoted after 3 batches at least 10 points over A and 5 over B; Opus plans a kind only
  where C beats D by 5 points (D8).
- **Failures become tests and rules:** each failed C or D case gets a tag `plan`, `step`, `vote`,
  `check`, `merge`, `route`, `time` or `privacy`, goes to `failures.jsonl`, and becomes a regression case
  (Batch Flow step 25). Plan failures improve the plan template; step failures raise that kind's size
  floor or mark it code-able; every rule change is logged in `docs/MIND_CHANGES.md`.

---

## 12. Layer 11: failure modes and handling

| Failure | Detected by | Handling | Recorded as |
|---|---|---|---|
| Phone offline or off adb | lease expiry, `/health` fails | free lease, device `held`, step to another device, then up a tier | `route` |
| Step timeout | `timeout_s` | one retry on another device, then up a tier; straggler copy if a slot is free | `time` |
| Bad format | V1 | red-flag drop; does not count as a vote; retry with the same template | `step` |
| Model out of memory / server stopped by the memory guard | `/health`, guard log | device `held` for 10 min; step moves; repeated OOM for a kind lowers that pair's ctx limit | `route` |
| Phone too hot / battery too hot | guard readings | no new steps until it cools; running step finishes or times out | `route` |
| Low or dead battery (P8) | charge readings | skipped while low; P8 only while charging | `route` |
| Power cut (laptop) | DB on boot | resume: phones back one at a time, expired leases re-queued, finished steps kept | `time` |
| Heavy lock held (GPU work) | waves.Gate | no new phone wave; steps wait; budget may move the job to solo | `time` |
| Wrong answer | V2 to V5 | vote, checker, conflict rule; then up a tier; merge says "not sure" if still split | `step` / `check` |
| Plan invalid | plan check | one replan, then a tier up, then solo laptop | `plan` |
| Merge drops a right step | V5 coverage | merge again in pieces; else solo laptop | `merge` |
| Personal text in a packet | privacy.gate | step refused, job goes solo on the laptop (or N30) | `privacy` |
| Opus usage cap reached | helm error | plan falls back to L1 (P1 tier); log | `plan` |
| Laptop model off (`l1.off`) | flag | Haiku stand-in for laptop steps, result marked simulated | (marked) |
| Laptop unreachable from the N30 | hand-off fails | N30 light answer now, full job queued | `route` |
| Budget spent | scheduler | stop new steps, merge what is verified, mark "partial" or go solo | `time` |

---

## 13. Research: how comparable systems split, schedule and merge

| System | How it splits / schedules / merges | Taken for Geeg |
|---|---|---|
| Minions (Stanford, MIT licence) | Frontier model writes small jobs over chunks; local models run them in parallel; frontier model aggregates; reported 97.9% of the frontier score at 5.7x lower cost | The three-stage shape and a round limit; but Geeg's merge is local by cfg's choice |
| MAKER, "Solving a Million-Step LLM Task with Zero Errors" | Split to single steps; several cheap models vote; first to lead by k wins; red-flag risky answers | Votes with a lead of 2 and red flags (V1, V3) |
| LLMCompiler (Berkeley, ICML 2024) | Planner emits a DAG of function calls; a task-fetching unit dispatches calls as soon as their deps finish; executor runs in parallel; reported up to 3.7x faster than ReAct | plan.v1 as a DAG and the ready-queue scheduler |
| HuggingGPT (NeurIPS 2023) | Four stages: task planning, model selection by description, task execution, response generation | Code picks the model from the registry, not the planner |
| Mixture-of-Agents (Together, Apache-2.0) | Layers of proposers; an aggregator reads all answers | The merge reads every verified answer with its votes |
| Magentic-One (AutoGen, MIT) | Orchestrator keeps a task ledger and progress ledger, replans when stuck | One replan at most, from the job ledger |
| MetaGPT (ICLR 2024) | Roles follow fixed procedures with structured outputs between them | The fixed subtask contract and templates |
| Agentless (2024) | Fixed stages for code: localize, repair, validate with tests; no free-roaming agent | Coding walk: tests decide, code assembles code |
| Skeleton-of-Thought (ICLR 2024) | Write an outline, then expand points in parallel | Long merges in pieces, in plan order |
| RouteLLM (ICLR 2025), FrugalGPT | Learned routers and cascades send easy queries to cheap models, hard ones up | Intake score + learned pass rates; ladder climbs only on a failed check |
| MapReduce (OSDI 2004) | Backup copies of slow tasks near the end cut job time | Straggler copies when a slot is free |
| LangGraph map-reduce (`Send`) | Fan out a dynamic number of branches, reduce into shared state | Same pattern, but in stdlib Python on the jobs DB (no new dependency) |
| exo | Splits one model's layers across devices | Ruled out: measured slower over USB (9B 1.8 tok/s on two phones) |

No project found runs this flow on Android phones from a Windows laptop under a power cap, so the build
stays in Geeg's own code and borrows designs only (all MIT or Apache, or papers).

---

## 14. Three walkthroughs (every step: owner, input, output, fallback)

### 14.1 Level-5 coding task
"Write Python code for a small tool that reads a folder of .srt subtitle files, then shifts all timings by
N seconds, keeps the originals, and has tests." (made-up, nothing personal)

| Layer | Owner | Input | Output | Fallback |
|---|---|---|---|---|
| Intake | N30 | the request | score 8: CODE_OR_BUILD +3, 4 deliverables +3, order "then" +1, past solo coding 3/5 +1 = level 5, width 3, route SPLIT (cfg asked or test arm) | laptop unreachable: N30 says it is queued |
| Planner | L1 (P1 tier), or Opus if coding is a C>D kind | task card | plan.v1, 5 steps: s1 spec of functions (L, draft), s2 `parse_srt` (M code), s3 `shift_times` (M code), s4 `write_srt` + folder walk (M code), s5 tests with 6 cases (L code); merge style code | plan check fails twice: SOLO_LAPTOP |
| Plan check | code | plan | ok: deps s2-s4 on s1, s5 on s1; all 4 deliverables covered; est 4 min fits 5 | replan once |
| Contract | code | plan | 5 subtask.v1 with signatures, `exec:tests` checks for s2-s4 | - |
| Registry | code | kind draft/code, size M/L | candidates: P7 (4B), P1, P3, P5 (2B); L1 for s1 | no M phone free: L1 takes it |
| Scheduler | code | ready queue | wave 1: s1 on L1 (gate); wave 2 (20 s apart): s2 P7, s3 P3, s5 P5; wave 3: s4 P1 (one of P1/P2/P4) | phone drops: step moves; straggler copy |
| Verify | code + sandbox | code from each step | s5's tests run against s2-s4 in the sandbox; s3 fails 1 test -> retry on another phone with the failing test text; passes | second fail: s3 up to L1 |
| Merge | code + L1 | verified files | files assembled by code; full tests green; L1 writes a 3-line explanation (under 400 tokens) | tests red after merge: SOLO_LAPTOP writes the tool |
| Deliver | N30 | result + files | "Done: srt_shift.py and 6 passing tests, on the laptop in the job folder"; files shown | - |
| Log/learn | laptop | job.jsonl | pass rates for code on P3, P7; s3's fix saved to work memory as a `fix` item | - |

### 14.2 Research question
"Compare a heat pump and a gas furnace for a 1,500 sq ft house in a cold climate: upfront cost, running
cost, lifespan, upkeep."

| Layer | Owner | Input | Output | Fallback |
|---|---|---|---|---|
| Intake | N30 | request | LONG_RESEARCH +2, 4 deliverables +3, "compare" HARD +2 = 7, level 4, width 4 -> SPLIT if promoted, else SOLO_LAPTOP | - |
| Planner | template (P0: 2 options x 4 angles) or L1 | card | 4 steps "for both options, give X with a range and a source", format JSON `{heat_pump: {low, high, unit}, furnace: {...}, source}`, plus s5 calc (code-able: 15-year total cost) | - |
| Plan check | code | plan | s5 marked code_able; units declared | replan |
| Contract | code | plan | JSON schema steps, votes start 2, lead 2 | - |
| Registry/Scheduler | code | 4 extract steps x 2 votes = 8 copies | waves of 3 with 20 s gaps; web pages fetched once by the laptop and passed by fingerprint (phones read, not browse) | page fetch fails: step answers from model knowledge, flagged "no source" |
| Verify | code + phones | JSON answers | V1 schema; V2 ranges sane (low <= high, units match); V3 two phones agree within 20%; disagreement adds a third copy | no leader: L1 decides between them, both shown |
| Merge | L1 (2 pieces: table, then advice) | verified ranges + s5's computed totals | short table + 3-sentence verdict, "ranges, not quotes" | score < 0.5: SOLO_LAPTOP answer |
| Deliver | N30 | answer | spoken first sentence, table on screen | - |
| Log/learn | laptop | votes, agreement | which kinds agree often enough to drop to 1 copy | - |

### 14.3 Multi-step personal assistant task
"Plan my Saturday: dentist at 10, groceries, the gym, and the post office closes at noon. Text Sam when
I'm free." (Sam and the dentist are personal; the plan is a constraint puzzle.)

| Layer | Owner | Input | Output | Fallback |
|---|---|---|---|---|
| Intake | N30 | request | BIG_THINKING-ish +3, 4 deliverables +3, order words +1, action +1 = 8, level 5; `needs_yes: [send text]`; personal: "Sam", "dentist", calendar | - |
| Privacy cut | N30 | request + calendar | card: "errand A fixed 10:00-11:00 (P_1), errand B 45 min, errand C 60 min, errand D closes 12:00 takes 15 min, travel 10 min between"; Sam and the text stay on the N30 | - |
| Planner | template (scheduling shape) | card | s1 order the errands (code-able: try all orders, check deadlines), s2 one-line plan wording (S draft) | - |
| Plan check | code | plan | s1 code-able; no slot values in steps (privacy.screen) | - |
| Scheduler | code | s1, s2 | s1 in code (no phone); s2 on one small phone (1 slot) | no phone: L1 or the N30 itself words it |
| Verify | code | order | V2 re-checks every deadline with `datetime` | no order fits: says which errand can't fit |
| Merge | laptop or N30 | verified order + wording | "Post office 9:15, dentist 10, groceries 11:10, gym 12:05" with slots | - |
| Deliver | N30 | merged plan | slots filled (dentist, Sam); asks "Want me to text Sam that you're free at 1?" | cfg says no: nothing sent |
| Action | N30 | cfg's yes | the text goes out (RiskyAction confirm) | no yes: nothing sent |
| Log/learn | laptop | job | scheduling marked code-able for good; no personal words in any log | - |

Each table has an owner, input, output and fallback for every layer; where no fallback is listed, the
step is code with no failure path beyond the general rule (retry, tier up, solo, "not sure").

---

## 15. Implementation plan

### 15.1 Where it goes
The split runs inside the laptop app (PR 6 line, `laptop/swarm/`), on top of the existing `Jobs`
class. The swarm line's `waves.py`, `charge.py` and `privacy.py` are imported, not copied (they are
already shared in `laptop/swarm/`). The N30 gets one small Kotlin piece for the intake score.

New files (stdlib only, like the rest of the laptop app):
| File | Purpose |
|---|---|
| `laptop/swarm/split/intake.py` | score, level, width, route; the task card; slot scrub |
| `laptop/swarm/split/plan.py` | plan.v1 schema, plan check, template plans (P0), replan |
| `laptop/swarm/split/contract.py` | subtask.v1 dataclass, validation, prompt render |
| `laptop/swarm/split/registry.py` | device x model records from workers.json, /props, learner, guard |
| `laptop/swarm/split/scheduler.py` | DAG ready queue, scoring, leases, votes, stragglers, through waves.Gate |
| `laptop/swarm/split/verify.py` | V0 to V5, red flags, vote counting, conflict rule |
| `laptop/swarm/split/merge.py` | code assembly, piecewise merge, score, explain line, solo fallback |
| `laptop/swarm/split/adapters.py` + `adapters.json` | the adapter interface and the 7 adapter types |
| `laptop/swarm/split/splitlog.py` | job.jsonl, tokenlog and Discord outbox lines |
| `laptop/swarm/prompts/split/*.txt` | versioned templates (plan.trap.v1, code.function.v1, extract.json.v1, ...) |
| `laptop/swarm/test_split_*.py` | one test file per module |
| `app/src/main/java/app/geeg/assist/SplitIntake.kt` (+ test) | the same score on the N30, card builder, slot map |

Changed files:
| File | Change |
|---|---|
| `laptop_app.py` | `Jobs.add(..., plan_brain, merge_brain)` (Opus plan, L1 merge apart); a `/split` endpoint that takes task.v1 |
| `learner.py` | kinds `code`, `calc`; vote and red-flag counts; `promoted(kind)` from arms |
| `evalrun.py`, `evalbrain.py` | arms B, C, D; per-arm fields; Opus tokens in their own column; tags |
| `agent_hub.py` | packets carry subtask.v1 fields (format, limits, timeout) |
| `TaskPlacement.kt` | route SPLIT next to PHONE/LAPTOP |

### 15.2 Build order (small, testable steps)
Each step is one commit with its tests green; no step needs a phone until step 9.

| # | Build | Tests (unit, no devices) |
|---|---|---|
| 1 | `contract.py`: subtask.v1 + render | bad schema refused; template vars filled; no model name in output |
| 2 | `plan.py`: plan.v1 + plan check | cycle refused; uncovered deliverable refused; personal slot refused; answer-in-plan refused; code-able marked |
| 3 | `intake.py` (+ Kotlin mirror) | the 3 walkthrough requests score 8, 7, 8; slots replace names; same score in Python and Kotlin on 20 shared cases |
| 4 | `adapters.py` with fakes | each adapter returns the same result shape; `laptop_gate` marks simulated when l1.off; paid refuses without cfg's pick |
| 5 | `registry.py` | new model hash -> probation; 5 results -> active; hot/low battery excluded |
| 6 | `verify.py` | lead-by-2 stops; long answer dropped not counted; math re-check catches 1.10 bat-and-ball wrong answer; conflict rule order |
| 7 | `scheduler.py` with a fake clock and fake gate | never more than 3 active; 20 s gaps; one of P1/P2/P4; lease expiry re-queues; straggler copy; budget stop |
| 8 | `merge.py` + `splitlog.py` | code assembled by code; merge under 400 tokens; score under 0.5 -> solo; no step text in Discord lines |
| 9 | wire into `Jobs` and `/split`; dry run with fake phones, then 1 real phone in a quiet window | a job end to end with fakes; resume after a simulated power cut; privacy gate hit stops a step |
| 10 | eval arms B, C, D in evalrun/evalbrain | per-arm summary; Opus tokens apart; tags written |
| 11 | first four-arm batch on level 4-5 cases (inside the Batch Flow) | report in the batch layout |
| 12 | promotion and learning: `promoted(kind)`, failures to cases | promotion only after 3 batches; failures.jsonl gets the new tags |

### 15.3 How it fits the Batch Flow and the four-arm loop
- Before (steps 2, 4): the swarm thread adds level 4-5 split cases to the bank; calibration packs run
  only inside a bake-off slot.
- During (steps 13 to 17): the split arms run under the same waves, charge and lock rules; tokens are
  counted per source with Opus apart.
- After (steps 19, 20, 22, 25, 27): grading as usual; diagnosis adds the split tags; the swarm report
  gets a "Split" line per arm; failures become cases; the manager tunes thresholds in the process doc.
- The four arms keep the research's promotion rule (D8) and the "Opus only where C beats D by 5" rule.

---

## 16. Assumptions made (no follow-up questions were asked)
1. The laptop app is the conductor; the N30 only does intake and delivery, because the N30 is the
   memory master and has the slowest spare compute.
2. Current power rules hold (3 phones, 20 s, one high-draw phone, charge cap). If cfg lifts them, only
   `waves.Gate` settings change.
3. Phones keep their bake-off picks; no swap is assumed.
4. While `l1.off`, all L1 work is the Haiku stand-in and every result is marked simulated, so no split
   result from that period counts toward promotion.
5. Opus stays plan-and-steer only, about 1 call per split case (2 with a replan).
6. Web pages are fetched by the laptop, not the phones, so the privacy gate and caching stay in one place.

## 17. Questions and decisions for cfg
**Models**
- Checker family: the "other family" check needs a non-Qwen model on at least one phone. Options: keep
  all Qwen and accept same-family checks (pick, no swap); put a small Gemma on one 6 GB phone (needs
  your yes); use L1 as the only other checker.
- Laptop merge length: merges in 400-token pieces make long answers slow. Options: keep 400 with pieces
  (pick); allow 800 for merges only; Opus merges for level 5 (goes against your 3:53 AM rule).

**Tests**
- Split cases: add 20 level 4-5 cases built for width (several independent parts) to the bank, since
  today's level 4-5 cases are short trap questions. Options: add 20 (pick); reuse current cases only.
- Count simulated runs: options: never count stand-in results toward promotion (pick); count them at
  half weight.

**Builds**
- Owner: the split modules go on the laptop line with the laptop thread as owner and the swarm thread
  for arms (pick); or a new split thread after the bake-offs.
- Start time: build steps 1 to 8 (no devices) after the bake-offs end (pick); or start now in the cloud
  since they touch no device.

**Safety**
- Personal tasks: the N30 cuts personal words into slots before anything leaves. Options: slots on the
  N30 only (pick); also let the laptop fill slots in merges (it already holds a synced copy).
- Outside models: options: paid and cloud models only when you pick them per task (pick); allow free
  cloud models for non-personal steps automatically.

**Workflow and architecture**
- When split is used for real requests: evidence is that a split never speeds small jobs and 3 phones
  write less than the laptop 9B. Options: only after a kind is promoted by the arms, or when you say
  "use the swarm" (pick); always for level 5; never outside tests.
- Votes: options: 2 copies with a 3rd on disagreement (pick); always 3 copies (uses a whole wave).

---

## Sources
- Minions: github.com/HazyResearch/minions (MIT); Narayan et al., ICML 2025, proceedings.mlr.press/v267/narayan25a.html
- MAKER: Meyerson et al., arxiv.org/abs/2511.09030
- LLMCompiler: Kim et al., "An LLM Compiler for Parallel Function Calling", arxiv.org/abs/2312.04511
- HuggingGPT: Shen et al., arxiv.org/abs/2303.17580 (NeurIPS 2023)
- Mixture-of-Agents: Wang et al., arxiv.org/abs/2406.04692; github.com/togethercomputer/MoA (Apache-2.0)
- Magentic-One: github.com/microsoft/autogen (MIT)
- MetaGPT: Hong et al., arxiv.org/abs/2308.00352
- Agentless: Xia et al., arxiv.org/abs/2407.01489
- Skeleton-of-Thought: Ning et al., arxiv.org/abs/2307.15337 (ICLR 2024)
- RouteLLM: Ong et al., arxiv.org/abs/2406.18665 (ICLR 2025)
- FrugalGPT: Chen et al., arxiv.org/abs/2305.05176
- MapReduce: Dean and Ghemawat, OSDI 2004 (backup tasks for stragglers)
- LangGraph map-reduce with Send: docs.langchain.com/oss/python/langgraph/graph-api-send-command
- exo: github.com/exo-explore/exo
- Earlier Geeg research: /mnt/project-files/geeg/research/SWARM_SPLIT_RESEARCH.md,
  ROUTING_LADDER_RESEARCH.md
