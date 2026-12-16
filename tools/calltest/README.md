# Recorded call questions (test-only)

cfg, Dec 16: "Recorded questions path but use increasingly more complex questions and record
development purposes." The app side is `app/src/main/java/app/geeg/call/CallTest.kt`.

- `ladder.jsonl`: made-up questions, level 1 (one fact or sum) to level 5 (several steps). Add
  harder levels batch by batch; never put anything about cfg in here. An empty "expect" means the
  answer is judged by reading it (Claude), not by words.
- A batch: make each line's WAV with Piper on the laptop (16 kHz, mono, 16-bit), write `run.json`
  (`{"batch": "<name>", "cases": [{"id", "level", "wav", "expect", "wait_s"}]}`), push the WAVs and
  run.json to `/data/local/tmp`, move them with su into `/data/data/app.geeg/files/calltest/`, chown
  to Geeg's uid and restorecon. Then start a call (long-press power or the app's call button). The
  call plays the questions into its hearing instead of the microphone, answers each one out loud,
  and hangs up after the last answer.
- run.json is used by one call only and ignored if older than 15 minutes, so normal calls never
  use it. Pull `files/calltest/results.jsonl` afterwards (one line per case: heard, answer,
  first_sound_ms, total_ms, pass, timed_out) and keep a copy per batch in
  `D:\Geeg\calltest\<batch>\`, so the reports can show progress per level.
- Not in a call that is already running, never while cfg is on a call, and the WAVs are deleted
  from the phone after the run.

## Noise levels (bank area "tasks", tag "speech")
`noise.jsonl` repeats level 1–2 questions with "noise": "noisy" (street or kitchen noise mixed at
about 10 dB SNR) and "talk" (a second, made-up voice underneath at about 6 dB). The laptop script
mixes the noise into the Piper WAV before pushing; the noise files are free sounds or Piper speech,
never recordings of real people. Ids are calls-nNN-<noise> so they never clash with the bank.
