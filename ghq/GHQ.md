# GHQ: design and every pick

GHQ is a standalone app, a counterpart to Geeg, in its own folder (`ghq/`). It is a building
seen from above where each AI agent lives and works: one agent per worker phone, each driven by
that phone's own model. The owner watches, gives tasks, grades work, and arranges the building.
Geeg's own files are not touched by GHQ and GHQ does not depend on any Geeg crate.

Built from the frozen spec (consolidated spec plus the memory-and-reflection addition), in stage
order. Every hole the spec left is filled with a **pick**, marked as such below, with the reason.
Every pick is a value in a file or one small function, so it is cheap to change.

Section numbers match the `GHQ.md, section N` notes in the code.

## 1. What runs where

- `ghq run` on the laptop serves the console at `http://127.0.0.1:8790/` and runs every office.
- Each phone agent talks to its phone's `llama-server` over USB through adb's port forward,
  `http://127.0.0.1:1809N` for phone PN. **Pick:** these ports, because the existing swarm already
  forwards phones over USB; change `model.endpoint` in the agent's file to use any other address.
- Everything else (walking, routines, coins, hunger, stats, memory, logs) runs in the app and costs
  zero model tokens. Model calls happen only for real work and for the agent's own choices (its
  day plan and its reflections, section 15).

## 2. The agent manifest

One JSON file per agent in `catalog/` (`ghq init` writes them; an existing file is never
overwritten). It holds the id, name, purpose, specialties, placement (phone slot or laptop), the
model binding, the tools it may use and which need the owner's yes, workspace limits, sandbox,
task limits, art style and persona. `ghq check` lists every problem in every file at once.

## 3. The model plug

One trait, `ModelPort`, with these adapters: `openai_compatible` (llama-server on a phone, or any
local server), `anthropic` (cloud; the key is read from the env var named in `auth_env`, never
logged or written to a file), `gateway`, and `scripted` (a stand-in for tests and the demo).
Models that cannot call tools natively use a two-line text protocol (`CALL tool {json}` /
`RESULT tool: ...`). Swapping a model is one form on the character page, or one edit to the file;
it takes effect between tasks and is written back to the file. There is no automatic fallback to
another model.

## 4. Tools

`fs.list`, `fs.read`, `fs.search`, `fs.write`, `fs.edit`, `shell.run`, `artifact.save`,
`todo.set`, `handoff`, `done`. **Pick:** writing files, saving results and handing work on are
pre-approved; `shell.run` always asks the owner (an approval card in the console; no answer in
15 minutes means no). Only agents whose specialty is coding, testing or data get `shell.run`.

## 5. The office workspace

Each agent's office is a folder: `inbox/` (task inputs), `work/`, `out/` (results) and a private
`.room/` (screen log, checkpoints). Paths are confined: `..`, absolute paths, `.room` and symlinks
are refused, and a quota applies. This folder is what "open the office computer" shows.

## 6. Sandbox and the VM

Commands run in a process sandbox: scrubbed environment, wall-clock timeout, output cap, the whole
process group killed at the end, and no console window on Windows. **Pick:** a light process per
office, not a VM per office, because eight VMs would not fit in 16 GB beside the models. The
`container` and `vm` kinds exist in the manifest and report plainly what is missing (Docker or
Podman; Hyper-V or VirtualBox) until the owner approves an install (section 19).

## 7. The screen

Every movement of data is one line in the office's append-only screen log, with its purpose, bytes
and tokens. A line without a purpose is refused by the code. The character page and each station
show these lines live.

## 8. An office at work

One task at a time: brief, model turn, tool, result, repeat, until `done` or a limit. Old tool
results are shortened to fit the model's context; turns and tokens are capped per agent; a
checkpoint is saved each turn. A plain text answer with no tool call counts as the result.

## 9. The agents as shipped

**Pick (spec 1, "one per device (8)"):** eight agents, one per worker phone:

| Agent | Phone | Specialties | Context |
|---|---|---|---|
| Forge | P1 | coding | 4096 |
| Study | P2 | reasoning | 4096 |
| Lab | P3 | testing, coding | 4096 |
| Archive | P4 | reading | 4096 |
| Garden | P5 | quick | 2048 |
| Dock | P6 | data | 2048 |
| Observatory | P7 | math, reasoning | 4096 |
| Studio | P8 | review, coding | 4096 |

Each has its own persona (bio, traits, likes, lines), art style and room colors; all are editable
in the character page's settings, which write the agent's file.

The laptop's **Workshop** (planning, review, hard coding) is opt-in: copy
`catalog/alt/workshop-laptop-9b.json` (the laptop's own 9B on port 8093, a server GHQ does not
start) or `catalog/alt/workshop-cloud.json` (a cloud model; key from an env var) into `catalog/`.
Personal tasks only ever go to the laptop, so with no Workshop GHQ refuses them. Worker phones take
`work` tasks only.

## 10. HQ: tasks in and out

Tasks come from anywhere through one door, `POST /api/tasks` (the console's New task form, Geeg,
or a script): the sender does not matter. Routing: a named agent, else an agent with the asked
specialty, else the least busy agent that may see the task. Repeated task ids are refused. Phones
start under the power rule: at most 3 at once, 20 s apart, and only one of P1, P2 and P4. Agents
can hand work to each other (at most two hand-offs deep, same sensitivity).

Geeg sends a task with:

```
POST http://127.0.0.1:8790/api/tasks
{"goal": "...", "sensitivity": "work", "source": "geeg", "specialty": "coding"}
```

If `GHQ_TOKEN` is set, POSTs need `Authorization: Bearer <token>`.

## 11. The building

A tile grid: offices along the north, shared places in the middle (gym, library, break room,
cafeteria, courtyard), personal rooms along the south, corridors between. Agents walk tile by tile
with pathfinding in the app (no jumping), at a speed set by their body stat. On a task the agent
walks to its office, then to the station that matches what its model is doing right now:

| Station | Shows |
|---|---|
| desk | the model thinking |
| computer | writing and editing files, saving results |
| bookshelf | reading, listing and searching files |
| terminal | running commands |
| whiteboard | the step list |
| inbox tray | a task or inputs arriving |
| outbox | finishing, handing work on |
| door bell | waiting for the owner's yes |

Clicking a station shows its real recent work. Every other object (bed, armchair, treadmill,
shelves, tables, plants...) is tied to a routine action that costs nothing. The full list of
actions, with trigger, data, reason, display and cost, is `ACTIONS.md` (written by
`ghq actions`).

**Picks:** a building day is 1 real hour (`--hour-ms`); each agent's day is offset by 3 hours so
they are not all in the same place; at least 2 agents stay on duty at their desks; flexible hours
follow the agent's likes or its own plan (section 15). Each office's stations are in a seeded
arrangement of its own. The owner can move, add and take out furniture (Customize); stations
cannot be taken out. Changes are kept in `data/building.json`.

## 12. Characters, life and the economy

All numbers are in one settings file, `catalog/life.json`, written the first time.

- **Character page:** mood (with its reason in words), what it is doing, where, its task, model and
  health, stats bars, level and experience, skills by specialty, streak, tokens used, its tasks
  with grade buttons, the office computer, the live screen, its plan and reflections, what it
  remembers, its story, persona settings and the model plug.
- **Mood** comes from data the app already has (no model call): waiting for the owner, tired,
  hungry, focused, frustrated (failures in a row), proud (successes in a row), curious, relaxed.
- **Tired** is a status only. It shows after real heavy work (60 model turns in an hour, or low
  energy). There are no rest shifts; work still gets done.
- **Pay (pick):** coins only for tasks the agent was asked to do, and only when the task ends with
  its check passed. A pay table by kind of work (planning and coding 14, review and testing 12,
  reasoning and math 10, reading and data 8, quick 5, anything else 10); done in 3 turns or fewer
  pays 1.5x, more than 10 turns pays 0.6x. 15% goes to the building fund. The owner's optional
  1 to 5 star grade moves pay a quarter per star from 3.
- **Hunger and food (pick):** hunger rises with time and work; when hungry the agent walks to the
  cafeteria and buys a meal with its own coins. A meal costs at least 3 coins, and a richer agent
  spends more on it: 8% of its coins when that is more (a better meal, same hunger). This is the
  economy's brake, as in real life: spending grows with savings, so savings settle at a level set
  by the agent's work. There is no safety net: an agent that cannot pay goes hungry, and past
  hunger 90 it starves and loses energy every hour. (`staff_meal_fills` can turn on a free meal.)
- **Body and mind:** the gym trains body only. **Pick:** the library trains mind, by reading and
  study.
- **Building:** furniture costs 25 coins from the fund; places cost 120 to 300 (section 20).
- **Ledger:** every coin that moves is totalled by kind in `data/life.json` (`flows`): `pay`,
  `fund_tax`, `grade`, `meal`, `fund_spend`. A new way to earn or spend is one more kind.
- **Balance check (`ghq economy`):** eight agents, 120 building days, the real rules, zero
  tokens. Coins out for every coin in stay near 1 at every workload; savings settle in proportion
  to the work instead of running away; with no work, agents end broke and starving.

| Tasks per agent per day | Coins in per day | Coins out per day | Out per coin in | Mean coins, day 80 | Mean coins, day 120 | Poorest | Richest | Hungry hours | Starving hours | Fund |
|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 0.0 | 0.0 | 0.00 | 1 | 1 | 1 | 1 | 100% | 100% | 0 |
| 1 | 8.4 | 7.9 | 0.95 | 27 | 44 | 29 | 58 | 15% | 2% | 1297 |
| 3 | 22.8 | 23.3 | 1.02 | 125 | 107 | 76 | 142 | 13% | 0% | 3831 |
| 6 | 45.0 | 45.1 | 1.00 | 209 | 204 | 163 | 241 | 14% | 0% | 7610 |
| 12 | 90.3 | 89.6 | 0.99 | 350 | 376 | 329 | 431 | 14% | 0% | 15460 |


## 13. The wires and phone health

Every 30 s GHQ checks each phone's model server (`/health`, then `/v1/models`): a few bytes, no
tokens. Cloud models are not called; GHQ only checks that the key's variable is set.

## 14. Console and API

`console/index.html` is built into the program. One large overhead view of everyone at once
(fitted to the window), a minimap that expands to a big map, the roster, approval cards,
New task, Customize, and a drawer for an agent, a station or a place. It polls `GET /api/state`
twice a second; agents glide between polls, so the view is real time without a model call.

Endpoints: `GET /`, `/api/state`, `/api/layout`, `/api/actions`, `/api/agents/<id>`,
`/api/agents/<id>/file?path=`, `/api/tasks`, `/api/tasks/<id>`; `POST /api/tasks`,
`/api/tasks/<id>/grade`, `/api/approvals/<id>`, `/api/agents/<id>/plug`, `/persona`, `/visit`,
`/api/layout/move`, `/add`, `/remove`, `GET /api/places`, `POST /api/places/build`.

## 15. Memory, reflection and the day plan

- **Remember (pick):** the agent's memory is its record: the app writes a line for every task,
  payment, meal, grade, model change, plan and reflection. Each kind has a fixed importance from
  1 to 10 (a failure 7, a level-up 8, a meal 1). Zero tokens.
- **Recall (pick):** the memories that matter most now score recency (halves every 12 building
  hours) + importance + shared words with the question. Shared words, not embeddings, so no
  embedding model has to run on a phone.
- **Plan the day:** once a building day, at the agent's 6 o'clock and only if it has no work, the
  agent's own model gets its persona and its 6 most important memories and answers with a plan line
  and up to 4 places. One small call (48 tokens out at most). Its route for the day follows the
  answer; anything off the menu is ignored. This is how "it's up to them" is answered: free time is
  the agent's own choice; asked-for work always comes first.
- **Reflect:** when the importance piled up since the last reflection reaches 40, at most twice a
  building day, the agent's model reads its top memories and keeps up to two insights about
  itself. One small call (60 tokens out at most). Insights are memories too, so they shape later
  plans.
- **Pick:** only agents on free local models think (`free_time_choice: "local"`); set `"all"` to
  include a cloud Workshop, or `"off"` to keep everyone on the scripted routine.

## 16. Picks at a glance

| Hole | Pick | Why | Where to change |
|---|---|---|---|
| Number of agents | 8, one per phone; laptop opt-in | spec: one per device (8) | `catalog/` |
| Phone address | USB adb forward, 127.0.0.1:1809N | the swarm already uses USB | agent file |
| VM per office | light process sandbox; VM when approved | 16 GB laptop, 8 models | agent file `sandbox` |
| Approvals | shell asks; files and hand-offs pre-approved | commands can do harm, files stay in the office | agent file `tools` |
| Day length | 1 real hour | lively enough to watch, slow enough to follow | `--hour-ms` |
| On duty | at least 2 at desks | tasks start fast | `building.rs` |
| Pay table | 5 to 14 by kind, x1.5 quick, x0.6 slow | harder and faster work earns more | `life.json` |
| Fund share | 15% | a park every week or so at a normal workload | `life.json` |
| Spending | meal = max(3, 8% of coins) | spending grows with savings, so the economy settles | `life.json` |
| Safety net | none (owner's call) | real-life standard; individuals may struggle | `life.json` |
| Place prices | 300, 150, 120 | days of fund income, not hours | `catalog/places/` |
| Mind | library | reading and study | `life.json` |
| Memory | app-written, fixed importance | zero tokens | `memory.rs` |
| Reflection | at importance 40, max 2 a day | rare, small | `life.json` |
| Thinking models | local only | free | `life.json` |
| Art | one top-down look, per-room palette and decor | looks of a home at no model cost | agent file `style` |

## 17. Ideas borrowed (ideas only, no code or art)

Licenses were checked on the projects' own repository files.

- **Generative Agents / Smallville** (joonspk-research/generative_agents, Apache-2.0): memory
  stream with importance, recall by recency + importance + relevance, reflection on a threshold,
  plans made from memories.
- **AI Town** (a16z-infra/ai-town, MIT): memories written by the app after events; model calls
  rate-limited.
- **pixel-agents** (MIT): an agent's look follows its real activity (typing, reading, waiting) read
  from its own events.
- **agents-in-the-office** (MIT, Tauri/Rust): tool to office-object mapping; walking to the object;
  a permission moment shown in the room.
- **Claude Town** (yazinsai/town, MIT): a space per agent; at-a-glance state.
- **Pixel HQ** (W4-NERF/pixel-hq, MIT): stale/unreachable status for remote hosts, XP and levels.
- **EVE Online's monthly economic reports** (published by its maker): count every faucet and
  sink by kind and watch the balance; here, the ledger and `ghq economy`.
- **AgentsRoom** (agentsroom.dev; closed source, so its product page only): per-agent model, a
  backlog of tasks, a split view of the work.
- **"Agent Town"** as described was not found; the repo of that name is a Smallville demo, covered
  above. **"Hermes Pixel Office"** appears only in blog posts; no repository was found, so nothing
  was taken from it.

## 18. What is real and what is a stand-in

- **Tested:** 62 automated tests (office, tools, sandbox, routing, power rule, approvals,
  hand-offs, model swap, building, walking, routines, layout changes, pay, fund, meals, hunger
  with no safety net, gym and library, memory, plans, reflections, places, the economy
  simulation, action coverage) and the demo run in the browser.
- **Stand-ins only:** every model call so far was a scripted stand-in. No real phone and no laptop
  model has been connected yet; the phone ports are taken from the swarm's USB setup and need a
  first `ghq check` on the laptop.

## 19. What needs installing (each waits for the owner's named yes)

- Nothing to run GHQ itself beyond building it with the repo's Rust toolchain.
- A VM per office would need **Hyper-V** (built into Windows Pro) or **VirtualBox** (Oracle), or
  for containers **Docker Desktop** or **Podman**. None is installed or downloaded by GHQ.
- A Workshop on the laptop's 9B needs a llama-server on port 8093; GHQ does not start it.

## 20. Places as data

A place is a file in `catalog/places/`: name, size, floor and accent colors, price, and objects,
each with the action an agent does there and a symbol to draw. `ghq init` writes three:
an amusement park (carousel, big wheel, coaster, ring toss, snack stand, benches), an arcade and a
rooftop garden. A new file is a new place, with no code change. The console's **Build** button
lists them with prices; building one takes its price from the fund and opens it on a south
avenue, reached by a passage down the east side. Built places are kept in `data/places.json`.
Agents put them in their day plans by name and walk there in their free time.
