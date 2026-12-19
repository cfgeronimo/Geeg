# GHQ

A building seen from above where each AI agent lives and works: one agent per worker phone, on
that phone's own model. Standalone; it leaves Geeg's files alone. Design and every pick: `GHQ.md`.
Every action an agent can take: `ACTIONS.md`.

## Run it on the laptop

From the repo root (uses the repo's Rust toolchain):

```
cd ghq
cargo build --release
target\release\ghq init      # writes catalog\ (8 agents + life.json); never overwrites
target\release\ghq check     # checks every file and pings each phone's model server once
target\release\ghq run       # console at http://127.0.0.1:8790/
```

On the laptop, start it with `target\release\ghqw.exe` instead of `ghq run`: same thing with no
console window (it takes the same options).

`ghq run --demo` runs every agent on a scripted stand-in with a small task now and then, for
watching the building without any phone.

Options: `--catalog DIR`, `--data DIR`, `--memory DIR`, `--bind ADDR`, `--hour-ms N` (real ms per building hour).
Set `GHQ_TOKEN` to require `Authorization: Bearer <token>` on every POST.

## The laptop install (one folder on D)

```
D:\Geeg\GHQ\
  app\source\   the code (this branch, only ghq\ checked out) and its build
  app\bin\      ghq.exe, ghqw.exe, ghq-args.txt (the folders below, read by ghqw)
  settings\     agents, life.json (economy, world), places  (--catalog)
  data\         offices, vitals, world, building, places built, sports.json  (--data)
  memory\       each agent's record: its memory  (--memory)
```

Start it with `app\bin\ghqw.exe` (no console window), then open http://127.0.0.1:8790/.
Geeg's own folders are not touched.

## Its own window, Geeg's live view and art

- `ghq window` opens the console in its own Edge app window. The desktop shortcut is not changed.
- `http://127.0.0.1:8790/embed` is the building alone, read-only, for Geeg's laptop app.
- Drop PNG art into `art/` (sizes in `art/README.md`); the console uses it instead of its own drawing.
- Walk the building as the manager with the arrow keys or WASD; M finds you.

## Send it work

```
POST http://127.0.0.1:8790/api/tasks
{"goal": "Write a test for the parser", "sensitivity": "work", "source": "geeg", "specialty": "testing"}
```

Name an agent with `"room": "forge"`. Worker phones only take `work` tasks.

## Change things

- An agent: its file in `catalog/` (model, persona, tools, limits, style), or the character page.
- The economy, hunger, memory, the shop, bets, events and the calendar: `catalog/life.json`.
- Sports events and results for play-coin bets: the console's Economy panel, or
  `POST /api/sports` with `{"id": "...", "title": "...", "options": ["A", "B"], "result": null}`.
- See the economy's balance at every workload: `ghq economy`.
- The building: Customize in the console (kept in `data/layout.json`).

## Test

```
cargo test
cargo clippy --all-targets
```
