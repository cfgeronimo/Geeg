# Routing ladder research: when a job moves up, and how to split it for speed

cfg asked by voice on Dec 15 at about 10:20 PM: how will Geeg know that a job should be moved up
and counted as larger, and what can be done to break down a large task, or even a small one, at
the code or cache level, so that several devices put something out sooner?

This file holds the findings. The parts worth building are folded into the finish plan
(`GEEG_FINISH_PLAN.md`, step 3, item 10, sub-items g to j). This was research and writing only.
Nothing was downloaded, installed or run on the laptop or the phones.

How each fact is marked:

- **Measured**: the project's own test results.
- **Code**: read from the repo, not run (laptop branch at 379a9ae, swarm branch at 51ddb44).
- **Manual**: the llama.cpp server manual at tag b13304, the build the worker phones run, read today.
- **Paper**: a study, with how much of it was read.
- **Mine**: my own arithmetic or judgement from the lines above it.
- **Known**: from memory, not re-read today.

## The short answer

1. **Moving up.** The safest signs need no model at all: the prompt had to be cut to fit, the
   answer can't finish inside the time budget, the model server reports that the answer hit a
   limit, or a cheap check fails. A second opinion comes after those. A small model's own
   confidence, whether it says it or it is read from its token probabilities, is the weakest sign
   and should decide nothing until it has been tested on Geeg's own log.
2. **"Large" is a number of seconds and tokens, and it is separate from "hard".** A job is large
   for a level when that level can't read it, write it and have it checked inside the budget. It
   is a large job when even the best single local model can't.
3. **Today's time rule guesses that every answer is 300 tokens long.** At the measured speeds
   that guess keeps every phone out of chat answers. Using each kind's usual answer length fixes
   it.
4. **Splitting never makes a small job faster, and it makes a large one only a little faster.**
   The five phones allowed to work at once write about 35 tokens a second between them. The laptop
   model alone writes about 38. So the most a split can gain is a bit under 2 times, on jobs of a
   few thousand tokens, and only if the laptop model keeps writing its own share and the pieces
   are joined by code instead of being rewritten by a model.
5. **For small jobs the time goes into reading and waiting, so that is where to save it.** Keep
   each phone on one kind of work so its fixed prompt text stays cached, warm that text before it
   is needed, keep answers short, keep models loaded, start the next level before the small one
   has failed, and let the stages overlap.
6. **Ruled out by measurement or arithmetic:** one model spread over several devices, a phone
   drafting tokens for the laptop model, a second small model drafting on the same phone, and
   fanning out anything the laptop model finishes in under about 40 seconds.

One choice was cfg's to make, and they made it: which device goes first while they wait (section 8).

## 1. Already built or planned (not repeated here)

- **Plan, step 3, item 10, a to f:** difficulty and start level, check before it counts, escalate
  on failure, hard jobs go to the swarm when they split, a time budget, and a log line per climb.
- **Code, `ladder.py`:** levels are phone, laptop model, Claude. A request starts at the lowest
  level whose pass rate for its kind is 85% or better over at least 8 tries. With no record yet it
  starts by difficulty (0 to 1 on a phone, 2 on the laptop model, 3 at the top). Difficulty comes
  from word lists and the word count. Cheap checks run first (empty, a refusal, an offer instead
  of an answer, a stop in mid-sentence, a missing exact tool result, copied items that are not in
  the source). Then another model gives a short pass or fail. A fail gets one more try on another
  device, then one level up. The budget is 60 s in chat and 20 s in a call, and a level is skipped
  when its predicted time no longer fits.
- **Code, `chat.py`:** a phone is tried only when its predicted time is at most half the budget.
  A phone's answer is judged by the laptop model, or by Claude. The laptop model's answer is
  judged by Claude, or, when Claude is away, by a worker of another model family. A request that
  needs cfg's memory or files never goes to a phone, and hand-offs from the N30 go laptop model,
  then Claude.
- **Code, `learner.py`:** predicted seconds are the prompt's tokens divided by the device's
  measured reading speed, plus the answer cap divided by its measured writing speed, times 1.5
  when the device is warm. Pass rates are kept per kind and model, and also per prompt length
  (up to 500 tokens, up to 2,000, longer). One swarm job in ten is also done by the laptop model
  alone and the strongest model says, blind, which answer is better. After 20 comparisons a kind
  the swarm keeps losing goes straight to the laptop model.
- **Code, `hub.py` and `triage.py`:** a job is split only when triage says it has separate parts,
  the product is an answer or a document, and at least two phones are free and cool.
- **Earlier brief** (`LAPTOP_TASK_LOGIC_BRIEF.md`): simple router measured against the best single
  model, decide first whether a task needs splitting, small teams weighted by measured accuracy,
  hard signals before a model's stated confidence.

## 2. The hardware in numbers

| Device | Model | Reads (tokens/s) | Writes (tokens/s) | Window (tokens) |
|---|---|---|---|---|
| N30 | Gemma 4 E2B Q4_0 | 50.5 | 7.6 | set in the app |
| P1 to P4 (OnePlus 5T, 5) | Qwen3.5 2B Q8_0 | 19 to 20 | 5.6 to 5.8 | 4,096 |
| P5, P6 (Moto G 5G 2024) | Qwen3.5 2B Q4_K_M | 31 to 32 | 8.9 | 2,048 |
| P7 (Pixel 4) | Qwen3.5 4B Q4_K_M | 21 | 5.7 | 2,048 |
| P8 (Pixel 4a) | Qwen3.5 2B Q8_0 | 32 | 5.4 | 4,096 |
| Laptop model (6 GB graphics card) | Qwen3.5 9B Q4_K_M | not in the repo | 37.7 | set on the laptop |

All **Measured** (`results/tuning.md`, the laptop thread's bench, the N30 thread's eval). A 0.8B
checker model read about 80 and wrote about 14 tokens a second on a Moto in the first bench. No
phone serves it today.

Other measured facts:

- All eight phones together write 51.6 tokens a second. The swarm lets five work at once to hold
  the heat down (**Code**, `MAX_BUSY = 5`), and the fastest five write 35.0.
- One model spread over devices loses. The 9B wrote 1.51 tokens a second on one phone, 1.79 on two
  phones over USB, 0.95 over Wi-Fi and 1.41 on four phones. The 27B wrote 2.34 on the laptop alone
  and 0.54 with four phones added (`results/split-model.md`).
- A three-part comparison question took 99 s through the swarm, with some made-up facts. The
  laptop model alone took 9 s and was right.
- The N30 answers in about 3 s when warm with the laptop away. Its first answer after the app
  starts takes about 60 s.
- The OnePlus phones and the Pixel 4a sit at 94 to 96 °C under load and slow down. The Motos stay
  near 60 °C.

What these numbers mean (**Mine**):

- **Phones are slow readers.** Every 100 prompt tokens that are not already cached cost a worker
  phone 3 to 5 seconds before it writes a word.
- **Once an answer has started, even a phone keeps ahead of a voice.** People hear about 2.5 to 3
  words a second and read about 4 to 5 (**Known**). A phone writes 4 to 7 words a second. What
  cfg feels is the wait before the first word. A checked answer can't start until all of it is
  written and checked, so checking is what turns a slow writer into a long wait.
- **A 100-word answer** (about 135 tokens, with 300 new prompt tokens to read) takes about 39 s
  on a OnePlus, 25 s on a Moto, 24 s on the N30, and about 4 s plus a short read on the laptop
  model.
- **Checking that answer** means reading about 185 new tokens and writing about 25. That is about
  14 s on a OnePlus, 9 s on a Moto, and a few seconds on the laptop model, which reads far faster
  than any phone. So the checker should be the fastest reader that is free.

## 3. When a job should move up

### 3.1 The signs, most trusted first

| # | Sign | Known | Cost | Today |
|---|---|---|---|---|
| 1 | It doesn't fit: the prompt had to be cut to fit the level's window | before | none | The hub cuts and shows "Shortened the context to fit". It is not used to route (**Code**) |
| 2 | It can't finish in time: predicted seconds are over the budget | before | none | Built, with a fixed 300-token answer guess (section 3.3) |
| 3 | The record: pass rate for this kind at this level | before | none | Built. The ladder does not use the per-length rates the learner keeps (**Code**) |
| 4 | Difficulty words and length | before | none | Built |
| 5 | The server's own flags: the answer stopped at its token limit, or the window overflowed | at the end | none | Built for swarm parts (an answer that used its whole token cap is redone). Direct answers on the ladder only get a text test for a stop in mid-sentence (**Code**). **Manual:** `stop_type: limit`, `truncated: true` |
| 6 | Pace: tokens a second far under the device's normal speed | during | none | Swarm parts have a deadline and move when it passes. Pace itself is not read (**Code**). **Manual:** `timings`, and `timings_per_token` while streaming |
| 7 | The text loops (the same line three times) | at the end | none | Not built (**Mine**) |
| 8 | Cheap checks | at the end | none | Built |
| 9 | Two small answers disagree | at the end | a second phone's time | Built for swarm parts, not for direct answers |
| 10 | A model judge on another device | at the end | the judge's reading time | Built |
| 11 | How sure the judge was, read from the token probability of its "pass" or "fail" | at the end | nothing extra | Not built. To measure (**Mine**; **Manual:** `n_probs`) |
| 12 | Average token probability of the whole answer | at the end | nothing extra | Not built. Weak in the studies below |
| 13 | The model saying how sure it is | at the end | a few tokens | Don't use (earlier brief) |

Signs 1 to 8 cost nothing and can't be fooled by a confident wrong answer, so they come first.
A fail on sign 1, 5, 6 or 7 needs no judge: the job moves at once.

### 3.2 What the studies say about confidence

- **Token probabilities are weak for small models.** One study ran seven pairs of small models
  (360M to 1B) with larger partners (up to 3.8B). Mean token entropy was close to zero in "32 out
  of 35" combinations, so it could not tell right from wrong. (**Paper**, arXiv 2609.20824, full
  text.) A second study, on a maths set with a 1B and a 12B model, scored each sign on
  spotting a wrong small-model answer: 0.647 for token probabilities and 0.871 for agreement
  between sampled answers, where 0.5 is chance and 1 is perfect (AUROC). On the harder question,
  whether moving up would fix the answer, the best sign reached only 0.749.
  (**Paper**, arXiv 2610.07354, about 40% read word for word.) A third found that adding up token
  uncertainty "suffers from the length bias problem", and that rules learned from results "can
  significantly outperform such simple aggregation strategies". (**Paper**, arXiv 2404.10136,
  abstract only.)
- **Agreement is the better sign.** Asking several small models and escalating when their answers
  differ in meaning "requires no model internals" and could "match or surpass target-model quality
  at 40% of the cost and reduce latency by up to 60%". It lost on one trivia set (0.750 against
  0.807), where the small models were wrong together. (**Paper**, arXiv 2509.21837, about a third
  read word for word; its ensembles had three models.) Another paper builds a whole cascade on
  agreement at each level. (**Paper**, arXiv 2407.02348, abstract only.)
- **Agreement costs extra answers, and that only pays when the higher level is scarce.** The maths
  study gives the break-even: with 10 sampled answers the larger model must cost more than 11.1
  times the small one, "even at a 10% escalation rate". The same sum is: samples divided by
  (1 minus the share escalated). (**Paper**, 2610.07354; the general formula is **Mine**.)
  Applied here: in seconds the laptop model is cheaper than a phone, so agreement never saves time
  against it. It saves Claude usage, it works when the laptop model is busy, hot or off, and two
  idle phones can answer at the same time at no extra wait.
- **Wrong together is the risk.** Two copies of the same 2B model tend to make the same mistake.
  All eight worker phones run Qwen models, like the laptop model. (**Code**.) So agreement between
  two worker phones is a weaker check than it looks, and facts still have to match a fetched
  source.
- **A plain difficulty rule can do as well as the clever signals.** On made-up arithmetic a rule
  that looked only at the question "matched semantic entropy's performance almost exactly". On the
  real maths set the same kind of rule was near chance (0.522 and 0.649). So the word lists in
  `ladder.py` are a fair start that must be scored against real results. (**Paper**, 2610.07354.)
- **Measure the ceiling first.** The same study reports that even a perfect router left only
  "+0.088 of accuracy headroom" on the real maths set, and +0.021 on the made-up one. Before any
  signal is tuned, the benchmark should record, for each task, whether each level passes. The gap between "always the
  laptop model" and "always the lowest level that passes" is all a better signal can win.

### 3.3 The 300-token guess (found while reading the code)

`chat.py` lets a phone try only when its predicted time is at most half the budget, and the
prediction assumes an answer of up to 300 tokens. At the measured speeds that is 34 s on the
fastest phones and 53 s on the OnePlus phones, against a limit of 30 s. So by my reading no chat
answer starts on a phone today, and in a call (limit 10 s) none ever could. The hub log will
confirm it. (**Code** plus **Mine**.)

The fix is to guess from the record. The server reports how many tokens each answer took. The
learner can keep the middle and the 80th-percentile length per kind and use that. A plain fact is
about 60 tokens, which is 7 s on a Moto and 11 s on a OnePlus.

### 3.4 What "large" means

**Mine**, from the speeds above. Two numbers describe a job: new prompt tokens to read, and the
usual answer length for its kind.

- **Predicted seconds at a level** = new prompt tokens divided by reading speed, plus the usual
  answer length divided by writing speed, plus the check, plus room for one move up.
- **Large for a level:** predicted seconds are over the budget, or the prompt and the answer need
  more than about three quarters of the level's window. That level is skipped.
- **A large job:** the best single local model is predicted to need longer than the budget, or the
  input is bigger than its window, or the job has three or more parts that don't depend on each
  other. Only large jobs are considered for splitting.

With today's speeds: a worker phone fits a checked answer of about 50 words into a 60 s chat
budget with room to move up once. In a 20 s call nothing fits between the N30 and the laptop
model, so a call should skip the worker phones.

### 3.5 Start the next level before the small one fails

Waiting for a full fail and then starting over is the slowest path. Large services cut their slow
tail by sending the same request to a second machine once the first is late, and using whichever
answers first. (**Known**: "The Tail at Scale", Dean and Barroso, 2013.) Here: when a level has
used its expected time, or its pace says it can't finish, start the next level and let both run.
The first checked answer wins and the other is cancelled. The cost is heat and nothing else.

### 3.6 Practice runs keep proving the phones without a wait

**Mine.** The learner already runs one swarm job in ten on the laptop model as well, to compare.
The same idea works the other way: when the laptop model answers cfg, an idle phone answers the
same request out of sight, and the judge scores it. The phone's record for that kind grows, nobody
waits, and when the laptop model is busy or off the phones have already earned their kinds.

## 4. Splitting for speed

### 4.1 The ceiling

**Mine**, from the measured speeds. The laptop model writes 37.7 tokens a second. The five phones
allowed to work at once write 35.0 together, at 2B quality. So:

- Phones alone can't beat the laptop model at writing, however a job is cut.
- The laptop model and five phones together write about 73 tokens a second, which is 1.9 times the
  laptop model alone. That is the ceiling.
- Planning, reading each part's prompt, checking and joining come out of that. Before the checks
  are counted, a 1,200-token report gains about 1.3 times and a 4,000-token job about 1.7 times.
  A job of a few hundred tokens loses.

### 4.2 The rule

Split only when all of these hold:

1. The laptop model alone is predicted to need more than about 40 s. Below that, planning and
   reading cost more than the split saves.
2. The parts don't need each other's results.
3. The brain keeps writing its own share. It never sits idle waiting for phones.
4. Each phone's part is sized to that phone: about 70 to 140 tokens for a 20 s round, 300 to 500
   for a 60 s round.
5. The parts are within what a 2B model has earned for that kind.

The one-in-ten comparison with the laptop model alone should record seconds as well as which
answer is better. Today it records only the better answer (**Code**). A kind should keep going to
the swarm only when it is at least as good and not slower.

### 4.3 Join by code

A model that rewrites the parts into one answer spends as long as writing the whole answer
itself, so the gain is gone. The skeleton method avoids this: the model first writes a short
outline, each point is expanded on its own in parallel, and the expansions are put together.
(**Paper**, arXiv 2307.15337, abstract only: "considerable speed-ups across 12 LLMs". That the
pieces are simply joined, and that it suits lists and sections better than step-by-step reasoning,
is **Known**.) Here: the plan names the headings, the parts fill them, code stitches them in
order, and the brain writes only a short opening.

### 4.4 The laptop model's own parallel slots, before the phones

**Manual:** llama-server can run several requests at once on one model (`-np`, with continuous
batching on by default) and reuses a shared prefix between them. A graphics card usually has
room to spare while it writes one answer (**Known**), so four outline points expanded at once on
the laptop model may finish sooner than one after another, at 9B quality and with no phone to read
anything. How much the 6 GB card gains
is unknown: it runs at 5.4 GB with the 9B loaded, and each slot needs room for its own text. This
is the first thing to measure (section 7).

### 4.5 Code-level splitting

Contract first. The brain writes the file list, the function signatures and the tests. Each
function body is then a small separate part, and the tests are the checker, which is a cheap
check. A failed function is redone on its own. The gain on these devices is mostly quality and
cheap checking, because the laptop model writes a 200-token function in 5 s and a phone needs 35 s
or more. Parts go to the laptop model's slots first and to phones as overflow. Tool calls that
don't depend on each other should run at the same time: a planner that did this was "up to 3.7x"
faster than running them one by one. (**Paper**, arXiv 2312.04511, abstract only.)

### 4.6 Small jobs: overlap the stages, don't split the answer

A small job can't be cut into parallel answers, as the 99 s against 9 s test showed. What can
overlap:

- The model warms up while cfg is still speaking (wake word or call start).
- The fixed part of the prompt is already cached (section 5).
- Two tools run at once ("weather and my next event").
- The voice starts on the first sentence while the rest is written.
- For a kind the level has earned, the answer is spoken at once and the check runs behind it. A
  correction is spoken only if the check fails. This changes what cfg hears, so it is a proposal.
- A question answered before is served from the answer cache.

## 5. Cache-level speed-ups

**Manual** unless marked. A phone reads 20 to 32 tokens a second, so not re-reading is the
cheapest speed there is.

1. **Fixed text first, and it already is.** `cache_prompt` is on by default and only "the unseen
   suffix" is read again. The reuse stops at the first token that differs. For job parts the
   fixed text (role, rules, playbook cut, how it will be checked) is the same for every part of
   one kind and comes before the task (**Code**, `prompts.py` and `laptop_app.py`). It is about
   150 tokens, which is 5 to 8 s on a phone each time it is read again (**Mine**). It is read
   again whenever a phone changes kind, because each kind's text starts with a different role
   line. The N30 thread found the same lesson in its own app, where moving the changing text
   after the fixed text took the first word from about 50 s to 3 s.
2. **Log it.** Each answer reports `tokens_cached` and `tokens_evaluated`. Writing both to the hub
   log shows at once where a prompt keeps being re-read.
3. **Warm before use.** A request with `n_predict: 0` reads the prompt into the cache and writes
   nothing. While the brain writes the plan, the phones that will get parts can already read
   their fixed text.
4. **Same work to the same phone.** This is where the saving is. A phone that just did a
   research part still has the research text cached, and one that just judged still has the
   judge's text. Sending each phone the kind it did last saves those 5 to 8 s per part. The
   picker can give a small bonus for it (**Mine**).
5. **Keep warm prefixes across restarts.** `--slot-save-path` with
   `POST /slots/{id}?action=save` and `restore` writes a slot's cache to a file and reads it back.
   The manual's own example saves 1,745 tokens as a 14 MB file in 50 ms. Each phone can keep one
   file per kind of work.
6. **Cap the phone's memory cache.** The server also keeps old prompts in memory, up to 8,192 MiB
   by default (`--cache-ram`, with `--cache-idle-slots` on). The worker start script sets neither
   (**Code**). On phones with 4 to 8 GB that default is worth setting to a few hundred MiB, given
   the Pixel 4a froze once from low memory.
7. **Cap answers by kind.** Phones write 5 to 9 tokens a second, so every 50 spare tokens cost 6
   to 9 s. A word limit, a schema and a token cap per kind are the cheapest speed on the writing
   side. `t_max_predict_ms` can stop a runaway answer at a line break.
8. **Repeat-aware drafting, to try.** `--spec-type ngram-simple` and its relatives guess the next
   tokens from text already in the prompt and need no second model. They can help rewrites, edits
   to code and summaries that quote the source. Unmeasured here.

## 6. What does not speed things up here

| Idea | Why not |
|---|---|
| One model spread over several devices | **Measured:** slower in every case but one tiny gain, and the 27B fell from 2.34 to 0.54. The llama.cpp RPC page itself calls the feature fragile and insecure (checked earlier) |
| A phone drafting tokens for the laptop model | A draft only helps when it is much faster than the model it drafts for. The phones write 5 to 14 tokens a second and the laptop model 38, so the draft is the slow one, before any network trip. A study of drafting between an edge device and a server found "throughput falls as the network RTT grows", and its speed-ups are against a slower split setup, not against the big model alone (**Paper**, arXiv 2611.18963, partly read) |
| A 0.8B model drafting for the 2B on the same phone | The 0.8B is only 1.6 times faster. By the standard speed-up formula the gain is 1.0 to 1.2 times at best (**Known** formula, **Mine** arithmetic), and both models would share one phone's memory |
| A draft model beside the 9B on the laptop | It could help only if a small model of the same family ran several times faster than the 9B on the same card, and the card runs at 5.4 of 6 GB with the 9B alone. Worth one test only if both fit |
| Fanning out a job the laptop model finishes in under about 40 s | **Measured:** 99 s against 9 s |
| A model rewriting the parts into one answer | It writes the whole answer again |
| Copying a cache file between phones | Only phones with the same model file could share one, and each phone can build its own fixed files once. One test at most |
| Trusting a small model's confidence | Section 3.2 |

## 7. To measure before relying on any of this

Each is a short test for the laptop or swarm thread. None needs a download.

1. **Laptop model slots:** total tokens a second with 1, 2 and 4 requests at once, and the memory
   used. Keep the best setting only if it beats one slot by 1.3 times or more.
2. **Cache reuse:** `tokens_cached` when one phone gets the same kind twice in a row, and after a
   change of kind. Target: at least 80% of the fixed text reused when the kind is the same.
3. **Warm-up:** time to first word on a phone with and without an `n_predict: 0` call sent during
   planning.
4. **Slot files:** save and restore times on a OnePlus and a Moto, and whether the server on the
   phones was started with a save path.
5. **Time guess:** predicted against real seconds on the 30 benchmark tasks. Target: within 30%
   on 24 of 30.
6. **Signals:** log `stop_type`, `truncated`, the pace and a short summary of `n_probs` for a week.
   Then score each one against the judge's verdicts (AUROC). Keep a signal only if it beats the
   word-list difficulty rule.
7. **Agreement:** on the benchmark's short factual tasks, how often two phones that agree are both
   wrong.
8. **Repeat-aware drafting:** tokens a second on five rewrite tasks with and without
   `--spec-type ngram-simple`.
9. **Split against single:** seconds and quality on the benchmark's research and writing tasks,
   with the rule in section 4.2.

## 8. One choice for cfg

The plan says smallest first, and aims for at least half of the tasks to be solved below the
laptop model. The speeds say that while cfg is waiting, the laptop model is the quickest by far:
a checked 100-word answer takes about 5 to 20 s from the laptop model and about 30 to 55 s when a
phone goes first (**Mine**, estimated from the measured speeds, not timed).

- **Fastest first while cfg waits** (recommended): the laptop model answers when it's free. The
  phones take over when it's busy, hot or off, and do checks, parts of large jobs, overnight work
  and practice runs. "Half below the laptop model" then counts jobs nobody is waiting on.
- **Phones first when quick enough:** a phone goes first only when it should finish, checked,
  within about 15 s. That is short answers only.
- **Smallest first always:** as the plan says now. More is done on phones and answers take longer.

**cfg picked "Fastest first" on a card on Dec 15 at 10:45 PM.** The plan records it in step 3,
item 10, k to m: fastest first while cfg is waiting, smallest first when nobody is, and practice
runs on idle phones. How the "half below the laptop model" bar is counted now is the plan owner's
call, because the card did not ask about it.

## Sources

Project's own results and code:

- `laptop/swarm/results/tuning.md`, `first-bench.md`, `split-model.md` (laptop branch, 379a9ae).
- `laptop/swarm/ladder.py`, `chat.py`, `learner.py`, `prompts.py`, `hub.py`, `triage.py`,
  `laptop_app.py`, `worker/geeg-worker.sh` (379a9ae); `coordinator.py` (swarm branch, 51ddb44).
- Laptop model speed and the 99 s against 9 s test: the laptop thread's build notes.

Manual:

- llama.cpp server README at tag b13304: https://github.com/ggml-org/llama.cpp/blob/b13304/tools/server/README.md

Papers:

| Paper | How much was read |
|---|---|
| Do small language models know what they don't know? arXiv 2609.20824 | Full text |
| Evaluating Escalation Signals for LLM Routing, arXiv 2610.07354 | About 40% word for word, the rest as a summary |
| Language Model Cascades: Token-level uncertainty and beyond, arXiv 2404.10136 | Abstract |
| Semantic Agreement Enables Efficient Open-Ended LLM Cascades, arXiv 2509.21837 | About a third word for word |
| Agreement-Based Cascading for Efficient Inference, arXiv 2407.02348 | Abstract |
| Skeleton-of-Thought, arXiv 2307.15337 | Abstract |
| An LLM Compiler for Parallel Function Calling, arXiv 2312.04511 | Abstract |
| SpecRelay, arXiv 2611.18963 | About a third word for word |

From memory, not re-read today: "The Tail at Scale" (Dean and Barroso, 2013) for sending a late
request to a second machine; the speed-up formula for draft-model decoding (Leviathan and others,
arXiv 2211.17192); listening and reading speeds.

Not checked: the laptop model's reading speed and its launcher settings (they are on the laptop),
whether any chat answer has started on a phone (the hub log will show), and every number in
section 4.1, which is arithmetic from measured speeds and not a timed run.
