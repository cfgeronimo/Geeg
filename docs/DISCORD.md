# Geeg on Discord: how it works (for the PogoBox side and other threads)

cfg's Discord server is the hub for PogoBox and Geeg (cfg, 2026-12-16). Geeg's part is `laptop/swarm/discord_bridge.py`,
a small standard-library process on the laptop next to the laptop app. Tests: `laptop/swarm/test_discord_bridge.py`.

## Who owns what
- Geeg posts with **its own bot** (application "Geeg") under **its own category, 🤖 GEEG**. `setup` only adds that
  category and its channels; it never edits or deletes any other channel, so the PogoBox bot's layout is untouched.
- The PogoBox bot needs no change. Nothing in Geeg calls it, and Geeg does not use its token.
- The bridge only talks **out** (to discord.com and to the laptop app on 127.0.0.1:8770). No port is opened at home.

## Channels (layout 2, cfg 12:32Z: the category is Geeg's own "server"; forums with one thread per device, doc and report; docs as cards)
Names in Discord: 👋・start-here, 📣・updates, 📊・status, 🖥️・laptop-console, 🧭・steer, 📱・devices (forum), 📚・docs (forum), 🧪・batch-reports (forum), 🛠️・dev-log.
`map` prints the whole server read-only; `organize [layout.json]` makes categories and moves channels into them, never deleting (C:\Geeg\discord_layout.json: {"category": ["channel", ...]}).

| Channel | What it gets | How often |
|---|---|---|
| 📊・status | 2 pinned cards edited in place: laptop health (from `C:\Geeg\crash_trace.csv`) and the device board (`GET /devices`) | 15 s |
| #laptop-console | new lines of `C:\Geeg\crash_events.log`, coloured (```ansi) | 10 s |
| #device-n30 | `GET /hub/log?source=n30` once each request has ended: route, kind, worker, seconds, ok. Text hidden unless `show_n30_text` | 10 s |
| #device-l1, #device-p1..p8 | `GET /devices/<id>/log` (task state changes) and `GET /devices/<id>/feed` (test farm, eval, bake lines) | 10 s |
| #batch-reports | `report-*.md` dropped in the outbox, as cards (one field per bold section) | 10 s |
| #updates | `update-*.md` from the outbox: the full release notes of a Geeg update, posted once it is complete and pushed (cfg 21:47Z) | 10 s |
| #geeg-dev | `dev-*.md` from the outbox; GitHub's own webhook can also post here | 10 s |
| #geeg-docs | `docs/discord/*.md`, edited in place on `discord_bridge.py docs` | on demand |
| #steer | cfg's commands, read with `GET /channels/<id>/messages?after=` | 3 s |

## The outbox: how any thread posts to Discord
Write a Markdown file into `C:\Geeg\discord\outbox\` on the laptop:
- `report-<anything>.md` → #batch-reports as a card. Use cfg's bold sections: `**Ran**`, `**Results**`, `**Phones**`,
  `**Problems**`, `**Changes I'd make**`, `**Decisions for next batch**`, `**Tokens**`. A first line `# Batch 3` becomes the title.
- `update-<version>.md` → #updates (full release notes, after the rollout is complete and pushed).
- `dev-<anything>.md` → #geeg-dev.  Anything else → #geeg-docs.
Only full batch reports go to Discord (cfg, Dec 16 19:46Z): a `report-*.md` needs a **Verdict** line, with any requests
listed inside it. A lone request, yes/no item or question (named `request-`, `ask-`, `question-`, `decision-`, `approve-`,
`yes-`, `no-`, `item-`, `q-`…, or a non-report file that asks for cfg's yes) is not posted: it moves to `outbox\held\`,
and the question is asked in chat instead. Posted files move to `outbox\sent\`. Every file is cleaned (keys, tokens, emails, phone numbers, home paths, LAN addresses).

## Steering
Only Discord user ids in `owner_ids` are obeyed. Commands (see `docs/discord/03-steering.md`): plain text → `POST /handoff`
(source `discord`, live like the N30's own requests); `ask <dev>` → `POST /devices/<dev>/steer` (new task);
`steer <dev>` → the same route with the running task's id (a mid-answer note); `stop`, `hold`, `free`, `status`, `confirm`.
- Tier C words (call, text, email, send, delete, pay, buy, install, …) ask for `confirm <code>`; the code lapses after 60 s.
  A hand-off Geeg itself holds for approval asks the same way, and `confirm` calls `POST /tasks/<n>/approve`.
- Test loop: `loop play|pause|stop|status` and `yes <id>` / `no <id>` each write one file,
  `C:\Geeg\split\inbox\<time_ns>-<cmd>.json` = `{"cmd": ..., "id": optional, "by": "discord"}` (written whole: tmp, then rename).
  The loop reads that folder and posts its reports through the outbox.
- Personal text never reaches a worker phone (the app's own `screen.looks_personal` rule answers 403).
- The N30 is never steered from Discord.

## Privacy
`clean()` runs on every posted line: it hides anything `screen.looks_personal` flags, then keys and tokens (Bearer, Discord,
GitHub, OpenAI, Slack, Google, Groq, long hex, `token=` / `password:` pairs), webhook URLs, emails, phone numbers,
`C:\Users\<name>` and LAN addresses; it cuts lines, and no message can ping anyone (`allowed_mentions: {"parse": []}`).
The category is private to cfg and the bot by default (`"private": true`).

## Files on the laptop
`C:\Geeg\discord.json` (bot token, server id, owner ids; never printed or posted), `C:\Geeg\discord_state.json`
(channel ids, panel message ids, how far each log was posted). Delete the state file to start the logs from "now" again.
