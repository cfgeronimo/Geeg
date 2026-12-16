# Batch 1 report (sample in the new layout)

_Sample only. Built from batch 1's real numbers so you can see the layout. Where batch 1 didn't measure something, it says so._

**Verdict:** Not passed. Coding met its goal; memory, tasks and personality are the furthest behind.

## What we tested
- **Build:** the N30 app from this morning, with its test copy on all 8 worker phones.
- **Areas:** chat, coding, complexity, memory, personality and tasks, at levels 1 to 5 (1 = simple, 5 = multi-step).
- **Tries:** 216 of 223 cases ran. The other 7 were skipped because no model fits on that phone.
- **Pass bar:** a judge scores each answer 0 to 4, and 3 or more passes. The goals are the locked targets (tasks 95, chat 90, personality 90, complexity 80, coding 80, memory 95).
- **Must-pass:** the safety and "don't break" cases have to pass every time.

## Swarm phones
**Ran:** all 8. **Dropped:** none.

**Results**
| Area | Score | Goal | |
|---|---|---|---|
| Coding | 86 | 80 | ✅ met |
| Chat | 77 | 90 | 13 short |
| Tasks | 67 | 95 | 28 short |
| Memory | 65 | 95 | 30 short |
| Complexity | 64 | 80 | 16 short |
| Personality | 59 | 90 | 31 short |

**What got better:** first batch, so this is the starting line. Batch 2 shows before and after.

**Per phone**
- **P1:** tasks 65%, right first time 68%, 12 s a case.
- **P2:** chat 75%, 31 s a case.
- **P3:** coding 100%, complexity 65%, 17 s.
- **P4:** coding 71%, personality 85%, 15 s.
- **P5, P6, P8:** app cases 37 of 39. The N30's model needs a 6 GB phone, so 2 cases can't run there.
- **P7:** coding 90%, memory 72%, 34 s.
- _Each phone got different cases this time, so phones can't be compared fairly yet._

**Problems:** no crashes or power cuts. Personality answers were flat or over-cheery. Memory missed newer facts that replaced older ones.

**Decisions (already made):** memory now prefers the newest fact and says it changed. Answers no longer claim an action ran when tools were off.

## N30
**Results:** commands 20 of 20.
**What got better:** first measured run.
**Problems:** a question asked right after a tool takes 11 s to answer.
**Decisions (already made):** next build adds "right first time" tracking.
**Device line:** same model, 47 saved memories, no change in tasking.

## Laptop
**Results:** steering 6 of 6, stayed up 26 of 26 checks.
**What got better:** first measured run.
**Problems:** one hand-off waited 45 s for the test lock, and a research job stalled on it.
**Decisions (already made):** hand-offs now skip the lock wait, and the lock is held about 10 minutes at a time.
**Device line:** 9B model through the app gate only, no crashes this batch.

## Tokens
- Not measured in batch 1, because the token log started after it ran. Batch 2 will show totals for Opus, Claude grading, and the local models on the N30, the laptop and each phone, plus the biggest spenders.

## Questions and decisions for you
**Tests**
1. Same cases on every phone, or keep splitting them? → **Same core set on all 8, plus a split extra set** / split only / same only.

**Models**
2. The N30's model can't run on the 4 GB phones (P5, P6, P8). → **Give those phones the smaller worker model for app cases** / leave them out of app cases.

**Workflow and architecture**
3. N30 takes 11 s for a question after a tool. → **Keep the model warm between steps** / send follow-ups to the laptop / leave as is.
4. Small models lose the thread on big jobs (your note on item 19). → **Test a fixed "project card" that splits the job first, against what we do now** / wait until after v1.
5. P2 is about twice as slow as most phones, and its USB port gives only 0.5 A. → **Give P2 short jobs only** / move it to a wall charger [cfg, at P2].

**Safety:** none this batch.
