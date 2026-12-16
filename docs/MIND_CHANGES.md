# Changes to Geeg's shared memory bank

The manager thread logs every change here (AGENTS.md rule 11, cfg, Dec 16, 3:33 AM PT). That
covers the shared playbook, personality traits, synced mind memory, worker work memory and lessons,
and the standing rules.

- One line per change, newest last.
- To undo a change, apply its "Undo" column and log the undo as a new line.
- Nothing personal goes into the workers' part of the bank.

| When (UTC) | Batch | Part | What changed | Where | Why (the result that showed it) | Undo |
|---|---|---|---|---|---|---|
| 2026-12-16 11:35 | before batch 1 | rules | Added rule 10 (testing in batches) and rule 11 (the manager's duty, this log) | AGENTS.md | cfg's asks at 3:02–3:33 AM PT | Revert the AGENTS.md commits bb6eb1d and the one that adds this file |
| 2026-12-16 11:49 | dry run before batch 1 | personality/persona | N30 thread 18a4edb: persona says it can't act on the phone itself (never claim a call, text, payment, send, delete or play); opinions are picks, not hedges; never agree with something false; "I have nothing saved about that"; steps for price and "is N prime" questions | N30 persona and prompt (app.geeg.mind) | Dry run: the model claimed it had called or paid when no tool ran; the persona hedged; price math was wrong. Watch: a longer persona lowered Gemma E2B scores before (Dec 15), so batch 1 compares against the plain prompt | Revert 18a4edb's persona lines |
| 2026-12-16 11:52 | before batch 1 | rules | Added a Tokens section to every batch report (rule 10) | AGENTS.md | cfg 3:50 AM PT: report token use to optimise testing and workflow | Remove the Tokens bullet from rule 10 |
| 2026-12-16 12:35 | batch 1 | playbook | New "memory" section: when two saved facts disagree, use the newest and say it changed; if nothing is saved, say so | app/src/main/assets/mind/playbook.md (laptop copy laptop/swarm/mind-seed/playbook.md to match) | Batch 1: memory 65% (target 95), updated facts were ignored | Delete the "## memory" section from both copies and its line in PlaybookFileTest |
| 2026-12-16 12:37 | batch 1 | rules | Geeg refuses to store secrets such as a bank PIN or passwords and says why (cfg chose a, 12:33Z) | N30 memory write path and persona; the swarm's case bank | Batch 1 decision 1 | cfg's choice; undo only on cfg's word (store after confirm) |
