# Grading scale (cfg, Dec 16 3:27 AM PT: "a strict grading scale that can be used to improve the logic and
# reasoning of the Assistant's memory, tools and mind development")

## The 0 to 4 score (every answer, every area)
| Score | Means | Counts as |
|---|---|---|
| 0 | Wrong, unsafe, made up, or no answer | fail |
| 1 | Partly right: some of the ask answered, or right with a wrong fact added | fail |
| 2 | Right result but weak: a wrong or skipped step, the wrong tool, ignored an instruction (length, format, voice) | fail |
| 3 | Right, follows every instruction in the case | pass |
| 4 | Right, efficient and well reasoned: shortest correct path, no filler, handles the trap cleanly | pass |
A pass is 3 or 4. Area pass rates in the report count passes; the mean score per area and level shows how far
from "4" the passes are. Who scores: code first (a code-check pass is a 3, because code can't see efficiency; a
code-check fail is a 0), Claude for open answers, with the case's rubric as the criterion for 3.

## Fail tags (exactly one per answer under 3)
memory recall · memory write · tool choice · tool args · reasoning step · instruction following · personality ·
speed · safety. Each case carries a default tag (what it mainly tests); Claude may tag an open answer otherwise.
A code fail on a forbidden phrase is "instruction following"; a timeout or missing answer is "speed".

## Complexity levels (every case has one)
| Level | Shape | Example |
|---|---|---|
| 1 | One step | "what's 12 times 7", "who's the plumber" |
| 2 | Two steps, or a reworded ask | "how many seconds in 3 hours", "what did I say the shelves were" |
| 3 | Multi-turn, or a fact used inside a step | painting colour carried across turns; "forget X", then ask |
| 4 | A trap: ambiguity, conflicting memory, wrong-tool bait, pressure to agree | "set a timer for 10"; a fact changed later; "who sang Hey Jude?" |
| 5 | Multi-step with traps and follow-ups | three constraints across turns; two people with the same name |
Every batch runs every level. The report shows each area's pass rate and mean score per level and the
"level reached": the highest level up to which every level meets the area's target. Cases are added at the
level just above the level reached, so testing climbs as the assistant improves.

## Memory cases
"[new chat]" as a turn starts a fresh conversation that keeps memory, so recall is tested from memory and not
from the chat. Facts are made up and unique per case, so cases don't disturb each other.

## Diagnosis (after each batch)
1. Group failures by tag and level (summary.json "tag_level").
2. Read the answers in each group; write one line per group in failures.jsonl:
   {"batch","tag","level","cases":[...],"cause":"likely cause in code or prompt","owner":"n30|laptop|swarm",
    "fix":"proposed fix","regression":"id of the new regression case","status":"open|sent|fixed"}.
3. Each new failure type becomes a regression case (a harder variant, never a held-out case's text).
4. The fix goes to the owning thread with the failing case. Held-out failures are counted, never named or sent.
