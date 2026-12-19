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
- **Ledger:** every coin that moves is totalled by kind in `data/life.json` (`flows`). Coins are
  **made** by `pay`, `fund_tax`, positive `grade` and `resale`; **spent** (gone) by `meal`,
  `shop`, `fund_spend`, `holiday_feast`, `upkeep` and negative `grade`; and **moved** between
  purses by `hire`, `gift`, `ticket`, `bet_cut`, `bet_win` and `holiday_bonus`. A new way to earn
  or spend is one more kind. The console's **Economy** panel shows the whole ledger.
- **Balance check (`ghq economy`):** eight agents, 120 building days, the real rules, zero
  tokens, with every 1.0 flow in it: holidays, a sports event every other day, daily shopping,
  tickets on a third of days, birthdays with presents, a fifth of tasks done as hired parts, rush
  days, and decor sold back when an agent cannot eat. Coins out for every coin in stay near 1 at every workload; savings settle in proportion
  to the work instead of running away; with no work, agents end broke and starving.

| Tasks per agent per day | Coins in per day | Coins out per day | Out per coin in | Mean coins, day 80 | Mean coins, day 120 | Poorest | Richest | Hungry hours | Starving hours | Fund |
|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 0.0 | 0.0 | 0.00 | 1 | 1 | 0 | 2 | 100% | 100% | 0 |
| 1 | 8.7 | 8.2 | 0.94 | 11 | 17 | 3 | 49 | 26% | 12% | 606 |
| 3 | 21.8 | 21.7 | 0.99 | 96 | 87 | 23 | 139 | 13% | 0% | 1382 |
| 6 | 44.7 | 44.6 | 1.00 | 171 | 156 | 120 | 187 | 13% | 0% | 2228 |
| 12 | 91.9 | 90.9 | 0.99 | 323 | 307 | 242 | 361 | 14% | 0% | 4199 |

The fund settles too: it takes its share of pay, tickets and the betting cut, and pays
holidays, builds and a daily upkeep of 3% of what it holds (section 21), so it levels off near
a month of its income instead of piling up.

**With the money pieces (clean list rule 8, re-run after section 23's bank, rent and games).**
`ghq economy` now prints a second table: the same 8 agents and 120 days, plus weekly rent of 30
to the fund, the bank (savings at 0.1% a day, loans at 0.5% a day, credit-scaled loan cap 80),
the hidden 3-coin food stipend, the loopholes at their caps, surprise bills (3.5% a day, 5–20
coins), breakdowns (fixed by an agent for 6 coins from the fund, or a 15-coin contractor), the
Saturday lottery, Friday poker, and a market on a seeded random walk with no drift. Real agents
choose their own money moves; the run uses a fixed habit instead (keep two weeks' rent in hand,
repay loans first, save a fifth of the rest until savings hold four weeks' rent).

| Tasks per agent per day | Coins in per day | Coins out per day | Out per coin in | Mean coins, day 80 | Mean coins, day 120 | Poorest | Richest | Savings | Loans | Couch days | Furniture sold | Stipend per day | Hungry hours | Fund |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 3.5 | 3.6 | 1.02 | 4 | 0 | 0 | 0 | 0 | 77 | 95% | 0 | 2.83 | 83% | 123 |
| 1 | 10.2 | 9.9 | 0.98 | 14 | 15 | 0 | 31 | 0 | 69 | 64% | 1 | 1.06 | 31% | 938 |
| 3 | 22.8 | 21.6 | 0.95 | 63 | 62 | 18 | 135 | 86 | 0 | 0% | 0 | 0.00 | 14% | 2371 |
| 6 | 47.6 | 46.0 | 0.97 | 142 | 160 | 117 | 219 | 132 | 0 | 0% | 0 | 0.00 | 13% | 3391 |
| 12 | 89.3 | 88.2 | 0.99 | 280 | 294 | 230 | 331 | 133 | 0 | 0% | 0 | 0.00 | 13% | 4912 |

What it shows: the whole economy stays balanced (out per coin in 0.95–1.02) at every workload.
At three or more tasks a day nobody misses rent or borrows, and savings stop at the rainy-day
pot. At one task a day single agents struggle: most end on the couch with a loan, which is the
going-broke path working as meant. With no work the stipend keeps them fed a little and they are
never deleted. Two tuning picks came out of the run: savings stop at four weeks' rent (without
that, savings grew without end at high workloads and out per coin in fell to 0.68), and an agent
on the couch pays no new rent for the room it is not in, only the back rent (without that, low
workloads spiralled into debt with no way out).

## 13. The wires and phone health

Every 30 s GHQ checks each phone's model server with `GET /v1/models`, sending the same key a
real call sends: a few bytes, no tokens. A server that refuses the key shows as `bad_key` (red),
so a phone that is up but refuses every call cannot look healthy (llama-server's `/health` asks
for no key, which is why it is no longer used alone). `ghq check --call` also makes one real,
tiny call per phone, one phone at a time (8 tokens at most), and prints the reply and its time.

**Keys (pick):** a phone's key is read when GHQ calls, from an environment variable
(`model.auth_env`) or from a JSON file already on the laptop (`model.auth_file`: `path` and a
JSON `pointer`, such as the swarm's own token file). GHQ never copies a key into its settings,
data, screen or logs. Cloud models are not called by the check; it only sees that the key is
there.

## 14. Console and API

`console/index.html` is built into the program. One large overhead view of everyone at once
(fitted to the window), a minimap that expands to a big map, the roster, approval cards,
New task, Customize, and a drawer for an agent, a station or a place. It polls `GET /api/state`
twice a second; agents glide between polls, so the view is real time without a model call.

Endpoints: `GET /`, `/api/state`, `/api/layout`, `/api/actions`, `/api/agents/<id>`,
`/api/agents/<id>/file?path=`, `/api/tasks`, `/api/tasks/<id>`; `POST /api/tasks`,
`/api/tasks/<id>/grade`, `/api/approvals/<id>`, `/api/agents/<id>/plug`, `/persona`, `/visit`,
`/api/layout/move`, `/add`, `/remove`, `GET /api/places`, `POST /api/places/build`,
`GET /api/economy`, `POST /api/sports`. The top bar shows the date, season, holiday and what is
happening; a power outage dims the map.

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
| Hiring | hirer pays 60% of the part's pay | cheaper than doing it, still worth doing | `life.json` `market` |
| Decor shop | 12 to 60 coins, only above 60 coins, at most a quarter of savings | a treat, not a trap | `life.json` `market` |
| Resale | half price, only when it cannot eat | a way out of hunger that costs | `life.json` `market` |
| Bets | play coins only, 5% of coins up to 15, only above 40; 10% cut | small fun, never real money | `life.json` `market` |
| Sports results | typed in the console or posted to `/api/sports` | no free, license-clean live feed found | `data/sports.json` |
| Upkeep | 3% of the fund a day | the fund levels off like a real building's costs | `life.json` `market` |
| Events | 7 kinds, seeded daily rolls, some by season | surprises, same story on a replay | `life.json` `world` |
| Calendar | real dates from the first day; US federal holidays | the owner's own calendar | `life.json` `world` |
| Opinions | time together x fixed chemistry, work and presents | friendships grow from what happens | `life.json` `world` |
| Beliefs | one invented belief and ritual each | character, not modeled on any real religion | agent file `persona` |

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
- **Generative Agents** again for relationships: agents' views of each other grow from what they
  share.
- **Colony-sim storytellers** (the general idea of a director that throws events): seeded random
  events by chance and season. No game's names, events or art were used; every event here is
  plain office life.
- **Pari-mutuel betting** (a public, centuries-old way of pooling bets): winners share the pool by
  stake, less a cut.
- **AgentsRoom** (agentsroom.dev; closed source, so its product page only): per-agent model, a
  backlog of tasks, a split view of the work.
- **"Agent Town"** as described was not found; the repo of that name is a Smallville demo, covered
  above. **"Hermes Pixel Office"** appears only in blog posts; no repository was found, so nothing
  was taken from it.

## 18. What is real and what is a stand-in

- **Tested:** 83 automated tests (office, tools, sandbox, routing, power rule, approvals,
  hand-offs, model swap, building, walking, routines, layout changes, pay, fund, meals, hunger
  with no safety net, gym and library, memory, plans, reflections, places, the economy
  simulation, action coverage, hiring, the shop and resale, tickets, play-coin bets, presents,
  holidays, upkeep, the calendar and US holidays, the storyteller, opinions, birthdays, beliefs)
  and the demo run in the browser.
- **Sports betting is a stub by design:** GHQ reads no scores feed. No free live feed with a
  clear license for this use was found, so events and results come from the owner (console) or
  any script that posts to `/api/sports`. Play coins only; no real money anywhere.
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

## 21. GHQ 1.0: the world, the market and the people

All numbers are in `catalog/life.json`, under `market` and `world`. Zero tokens: no model call
anywhere in this section.

- **Hiring each other:** when a task is a part of a job another agent holds (a hand-off), the
  holder hires the one doing it and pays 60% of that part's pay from its own coins, as far as they
  go. The part pays no outside wage, so hiring moves coins and makes none. Good work together
  raises both opinions (+4), failure lowers them (-5).
- **Decor shop:** plant 12, lamp 15, rug 20, painting 30, record player 45, aquarium 60. Once a
  building day at noon an agent with more than 60 coins may buy the dearest piece it does not own
  that costs at most a quarter of its coins; it appears in its own room. On a market day it is a
  quarter off. An agent that cannot pay for a meal sells its newest piece back at half price, and
  the piece leaves the room.
- **Tickets:** a built place's ticket goes to the fund on the way in (park 5, arcade 3, garden
  2, set in each place file). An agent that cannot pay is turned away and its plan is cleared.
- **Play-coin sports bets:** for an open event in `data/sports.json`, an agent with more than
  40 coins stakes 5% of them (at most 15) on the option its own seed picks. When a result is in,
  winners share the pool by stake, less a 10% cut to the fund; if nobody won, the pool goes to
  the fund. **Play coins only, never real money.** Events and results are typed in the console's
  Economy panel or posted to `POST /api/sports` (`{"id","title","options":[..],"result":null|n}`).
- **Storyteller:** once a building day a seeded roll (so a replay tells the same story) may
  start: a power outage (3 hours: the map dims and the gym's machines stop, so no body training),
  a rush job (6 hours: pay x1.5), a heat wave (summer: hungrier), a cold snap (winter: rest does
  less), a rainy day (spring and autumn: whoever would go to the courtyard stays in the library), a market day (shop a quarter
  off) or an open mic (everyone idle goes to the break room).
- **Calendar:** the first day is the date GHQ first runs (or `world.start_date`), one building day
  per calendar day after. Seasons by month. US federal holidays on their dates (New Year's Day,
  Martin Luther King Jr. Day, Washington's Birthday, Memorial Day, Juneteenth, Independence Day,
  Labor Day, Columbus Day, Veterans Day, Thanksgiving Day, Christmas Day): everyone idle gathers in
  the cafeteria, and the fund pays each agent a feast and a 4-coin bonus, as far as it holds.
- **Birthdays:** each agent has a fixed birthday from its name. A party in the break room; its
  friends give 3-coin presents (+3 opinion).
- **Friendships and rivalries:** every building hour, two agents in the same place move their
  opinions of each other by their fixed chemistry (-1 to 1, per pair), plus a little if it is a
  place they both like. At 20 they are friends, at -15 rivals; the change goes in both records
  and shows on the character page.
- **Beliefs and rituals:** each agent has one invented belief and a small daily ritual at its
  hour and place, done in free time (work first). None is modeled on a real religion:
  forge's "morning stoke" at the gym at 7, study's "asking hour" in the library at 20, lab's
  "breaking a cup" in the break room at 15, archive's "day's line" in its room at 21, garden's
  "watering" in the courtyard at 9, dock's "counting in" in the cafeteria at 12, observatory's
  "star check" in the courtyard at 22, studio's "two looks" in the library at 18.
- **Upkeep:** the building's running costs take 3% of the fund each day. Without it the fund
  piled up and the whole economy ran at 0.7 to 0.8 coins out per coin in; with it, 0.94 to 1.00.
- **Order when idle:** an owner's "go here" first, then duty, then an event, then the ritual at
  its hour, then the agent's own free-time choice.

## 22. Minds after 1.0: real answers, people, talks

From the 12-change list (research pass on sim agents and small local models). Token figures are
per call; every number is in `catalog/life.json`.

1. **Phone keys:** each agent reads its own phone's key file when it calls (`model.auth_file`);
   the key is never copied into GHQ.
2. **Does it answer:** every model is asked one real question (reply OK, 8 tokens out at most) at
   start, after a model change, and every 5 minutes after a failed call. The roster shows
   *answers / no answer* apart from the server dot (*reachable*). ~10 tokens.
3. **Counts per model** on the character page: calls, failures, retries, empty replies, usable
   plans, place names not on the menu, insights kept and dropped, talk lines, tokens. Zero tokens.
4. **Failure:** a passing outage (no answer, or a 5xx) is tried once more after 2 s; then the
   agent keeps its routine for the day and its record says why, in the failure's own words.
5. **Memories about people:** the app writes one when two agents spend their first hour of the
   day together, work together (hiring), give a present, or become friends or rivals. Zero tokens.
6. **Cards:** for each other agent, friend / rival / neutral from the opinion score, the last
   three things about them, and the last line they said. ~40 tokens when used in a talk.
7. **A full record** (300 lines) first folds repeats into one line with a count, then drops the
   line with the lowest importance plus recency. A reflection is never dropped.
8. **Who I am now:** the two newest insights and today's plan, added to every small call. ~30
   tokens in.
9. **Reflection with evidence:** memories go in numbered; the model answers `3, 5: insight`; an
   insight that cites a number not on the list, or none, is dropped and counted.
10. **One older memory** (more than a building day old, not already shown, picked by day and
    agent) goes into the day plan. ~20 tokens in.
11. **Talks:** from mid-hour, two idle agents on their own models in the same room may talk: two
    lines each, one call per line, 24 tokens out at most, each from its persona, who-I-am line,
    card and the talk so far. At most one new talk a building hour and 3 a day per agent; a talk
    stops if either gets work. Both keep an outcome line; cards and opinions follow a zero-token
    score (warm words minus cold words, repeats count down). Every talk is logged with the model
    that said each line, in `data/talks.json`, and the owner can rate it with a thumb in the
    **Talks** panel. The fixed lines stay as the fallback.
12. **Tool-call shape:** `ghq toolshape` sends the same 10 prompts both ways (native fields and
    the written `CALL` form) to each phone, one phone at a time, 64 tokens out at most each;
    `--apply` keeps the way that is right more often in that agent's settings (a tie keeps the
    current way).


## 23. The clean list (54 items)

The owner's clean list (Dec 19) built in seven stages. "Proven" means a test or the demo ran it.
"Unproven on phones" means the piece is built and works with stand-ins, but needs all 8 agents
making real phone calls before it counts. "Owner's step" means an account, key or switch only
the owner can do. Agents are never told about the safety net, the loopholes or the week-behind
clock: no prompt mentions them.

**Rules (1–10).** Menus: at most 6 numbered options, prompts cut to 300 words, a one-line answer
of a number and why, parsed by number then by words (`choice.rs`; proven). Geeg first: before
any phone call GHQ checks the owner's pause file and the phone's `/slots`; a busy phone skips the
call and the agent keeps its routine, tasks wait up to 30 minutes (proven with stand-ins;
unproven on phones). Choice points every 3 of the agent's own waking hours (proven; the reasons
are unproven on phones). Model switch per agent in its page, with the old and new model side by
side from the choices each made (pick: a side-by-side table rather than re-asking old prompts,
so no extra phone calls). Talks keep their reserved calls. Closed world: only GHQ's feed, TV
captions, own accounts. Every dial is the owner's, in the **Manager** panel (`data/dials.json`).
Economy re-run: section 12. Clocks: 1 building day is 60 real minutes; real data is recorded
every 15 minutes to `data/feed/` and the market reads it 7 days late (`feed_delay_days`).
Budget: 40 calls per agent a day by default, set from a 30-second speed test (tokens a second x
8, 16 to 60); when short, cut in this order: board games, canvas and hobbies, captions, posts,
money (default hold), then other choices and talks; journal, tasks and checks are never cut.

**Look (11–21).** The console is isometric, flat semi-realistic shapes in three tones, drawn in
depth order (people walk behind counters). Detail and frame rate follow the laptop: auto picks
low (20 frames a second, smaller floor, no glows) on 4 cores or less, else high (30); the owner
can force either; nothing is drawn while the page is hidden. Characters are six layers (skin,
body, outfit, face, hair, accessory) with colours, edited in **Looks** and kept in
`data/looks.json`. The owner walks the building as "cfg · manager" with the arrow keys or WASD
(M finds him); he changes nothing by walking. Agents wear letters A to H. Stations: terminal
coding, computer writing, bookshelf research, whiteboard design, the new data desk data. The
palette is Geeg's own (warm dark, clay accent). Every office and room starts the same; a bought
piece is placed by the agent's own pick of five spots (pick: staying put is the default). More
life: steam, fish, plants, TV glow, arcade, ripples, a "!" over broken things. `ghq window`
opens the console in its own Edge app window; the desktop shortcut is not changed (it waits for
the owner's yes). Art drop-ins: `art/` (see `art/README.md`), tinted in the app; placeholders
only show sizes.

**Space (22–24).** One agent per seat; others queue two tiles back and say what they wait for.
Furniture is solid: paths go round it (checked first: in 1.0 agents walked through furniture;
fixed and tested). Agents face what they use; counters are used from the front.

**Daily life (25–33).** Journal at the agent's own 22:00. Canvas (16x16 paintings), board games
(four in a row and 5x5 chess, moves picked from a legal-move menu), hobbies. Skills fade after 3
unused days. Distractions tempt at choice points. TV: one video a day per TV from YouTube, more
than 8 days old, safe search strict, no sports (17) or news (25); agents read captions only; the
owner can play it in the TV's page (owner's step: the YouTube key file, `feed.youtube_key` in
`life.json`). Lobby board posts, rumors (true 60%; only the owner sees which). Sunday vote, the
leader's house rule (quiet library stops chatter and talks there). Deals and scams. Tasks done in
the world count towards jobs and skills.

**Pressures (34–39).** Weekly rent on each agent's own day, to the fund. Breakdowns (an agent
fixes it for 6 coins from the fund, or a contractor after a day for 15). Bad sleep (fewer than 6
of 7 night hours asleep makes it groggy, 25% slower). Surprises: sick days, bills. Promotions
every 12 good tasks (pay +10% a level). Going broke: coins, savings, a loan, then furniture sold
newest first; still short, it sleeps on the common room couch and pays only back rent; never
deleted.

**Money (40–48).** One market a week behind: stocks and crypto (Alpaca, owner's key file),
games with lines (ESPN, recorded), weather bets (Open-Meteo), fantasy picks; a made-up news line
for each move. Poker on Fridays, a lottery on Saturdays, investing in each other with dividends.
Bank: savings, loans, credit score. Tax to the fund on gains and winnings. Hidden safety net:
a 3-coin food stipend when an agent cannot buy a meal, caps on bets and loans. Coins and what is
due are in every money menu. Hidden loopholes (coffee glitch, fountain coins, lucky seven, early
rent), each with a switch and weekly cap; the owner sees every find. The market shows "closed"
until a week of real data is recorded; the demo uses a made-up one.

**Watching (49).** One event log (`data/events.jsonl`) seen as **Feed**, **Dashboard** (each
agent's day by kind, and calls used of its budget), **Board**, **Clips** and **Replay** (checked
first: before this the console had no unified feed). Clips are flagged by score, cooldown and a
daily cap, play in the console, and save as WebM for posting by hand.

**Social and clips (50–52).** Instagram, TikTok and YouTube accounts per agent, labeled AI,
plumbing only: posts are queued and handled one at a time by one shared browser that sleeps
until needed; nothing goes out while the owner's switch for that account is off, and posts are
written to `data/social-export/` for hand posting (TikTok always). No automated likes or
follows. The agent chooses to clip and post and writes its own words; a quiet rules check can
block a post (links, handles, real money, the owner) but never rewrites it. Owner's steps: the
24 accounts and their switches.

**Geeg bridge (53–54).** GHQ's side only: `/embed` shows the building alone, read-only, and
GHQ's read answers may be read by a page on this machine (`127.0.0.1` or `localhost`), so Geeg's
laptop app can show GHQ as a live window. Geeg's own files are not touched. Item 54 (Geeg should
feel like a video game) guided the look and the manager walk.

**Not picked:** lived-in traces, day/night light, city windows, newspaper, token cost panel,
needs-you flag, profile kits.
