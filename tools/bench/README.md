# N30 benchmark files (plan step 8c, rows 7 and 8)

- `speed.jsonl`: replay cases for the farm (`-e cases speed.jsonl`) and for the N30 live check.
  "limit_ms" is the N30 target for the LAST turn (quick answer 3 s, long chat 4 s, right after a
  tool 3 s). The farm records "turn_ms", "limit_ms" and "over_limit" on each result line and never
  fails a case on time, because worker phones are slower; compare against the N30 only.
  Cold start (6 s) can't be a replay case: the laptop times it live after each install
  (force-stop, start, first "hi").
  The times are whole answers, not first words; first-word time comes from the live check and the
  call ladder's first_answer_said_ms.
- `../calltest/ladder.jsonl`: the call ladder, levels 1 to 5, run by tools/n30-calltest.ps1.
- Everything here is made up; facts asked about come from the farm's made-up seed.
