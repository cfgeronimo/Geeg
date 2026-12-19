# What each agent can do

Written by `ghq actions` from `src/actions.rs`. Every action has a trigger, the data it
moves and why, where it shows, and what it costs in model tokens.

## Work

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| Take a task | A task arrives from the console, Geeg or any sender (POST /api/tasks) | The goal and sender into the office's queue; nothing to the model yet | The office must know what to do and who asked | Inbox tray glows; the agent heads to its office; screen: task received | 0 |
| Wait for a power turn | A phone office starts a task while the power rule is full | Nothing | At most 3 phones work at once, 20 s apart, one of P1/P2/P4 | Screen: waiting for this phone's turn; the agent waits at its door bell | 0 |
| Receive input files | The task carries files or data | Each file into inbox/; only names and sizes go to the model | The model reads a file only if it needs it, so unread files cost nothing | Screen: input placed; inbox tray | 0 until read |
| Get briefed | First turn of a task | The office's purpose, rules and tool list, once, to the model | The model needs its job and tools; nothing about looks or the building is sent | Screen: context built, with the size of each part | About 300–700 tokens, once per turn (cached on Claude) |
| Think | Each turn | The conversation so far to the model; its next step back | Only the model decides the next step | Agent at its desk; screen: model call and reply with tokens | The turn's tokens |
| Keep the context lean | The conversation nears the model's window, or a tool result is long | Older tool results are shortened in what is sent; the full text stays in the log | Re-sending stale results every turn wastes tokens | Screen: trimmed, with bytes saved | Saves tokens |
| Save progress | After every turn | The task, conversation and counts into .room/checkpoint.json | Work can be read back after a restart | Screen: checkpoint | 0 |
| Finish | The model calls done, or answers with no tool call | The summary and artifact list back to the sender (GET /api/tasks/<id>) | The sender gets exactly one outcome | Agent at the outbox; screen: task finished; record grows | 0 |
| Fail and say why | The model's server fails, a limit is hit, or the task is refused | The reason back to the sender; no other model is tried | A missing or failing model must fail clearly, not be swapped behind the owner's back | Screen: error; mood may turn frustrated | 0 |

## Stations

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| Look around a folder | The model calls fs.list | Names and sizes in one folder of the office, to the model | To find what to read without reading it | Bookshelf | A few tokens per entry |
| Read a file | The model calls fs.read | The file, or the lines asked for, up to the office's read limit | The model needs the content; the limit keeps one read from flooding the context | Bookshelf; open it to see which files were read | The text read |
| Search files | The model calls fs.search | Matching lines only, at most 40 | Cheaper than reading whole files | Bookshelf | The matches |
| Write a file | The model calls fs.write | The file into the office's folder, within its quota | Work products live in the office | Computer; open it to see the files | The text written |
| Edit a file | The model calls fs.edit | Only the old and new text, not the whole file | A small change costs a small message | Computer | The changed text |
| Run a command | The model calls shell.run | The command line to the sandbox; output (cut to the limit) back | To build, test and check work | Terminal; open it to see commands and output | The output kept |
| Hand back a result file | The model calls artifact.save | A copy into out/ with its SHA-256 | The sender gets named, checkable files | Outbox | A few tokens |
| Keep a step list | The model calls todo.set | Up to 12 short steps, kept by the office | The owner sees the plan; the model keeps its place | Whiteboard; character page | The list |
| Ask the owner | A side-effect tool that is not pre-approved | The tool and its arguments to the approval queue; yes or no back | Side effects need the owner's yes; no answer in 15 minutes is a no | Door bell; the approval card on the console | 0 |

## Together

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| Hand work to another agent | The model calls handoff | A new task with copies of the named files to the agent or kind of work named, sent when this task ends | Each agent does what its office is built for; personal tasks never reach a phone; at most two hand-offs in a row | Outbox, then the other agent's inbox tray; both screens | The receiver's own turns |
| Chat in a shared place | Two idle agents in the same shared place | A scripted line, drawn as a speech bubble | Life in the building; nothing leaves the program | Speech bubble on the map | 0 (no model) |

## Building

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| Walk to the office | A task is queued or running | Nothing; the path is worked out by the program | The owner sees who is working, and where | The agent walks tile by tile along the corridors | 0 |
| Go to the right station | What the model is doing changes (thinking, reading, writing, running, waiting) | Nothing | The station shows the real activity at that moment | Desk, bookshelf, computer, terminal, door bell, outbox | 0 |
| Follow the routine | No task, on the building clock | Nothing | Idle agents live in the building: gym, library, meals, rest in their own room | The agent at the routine object | 0 |
| Stay on duty | Fewer than two agents are working or on duty | Nothing | Some agents are always at their desks, ready | The agent at its desk, idle | 0 |

## Agent

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| Change model | The owner plugs another model (POST /api/agents/<id>/plug) | The new binding into the manifest file; it takes effect between tasks | Any model can be plugged in without touching anything else | Screen: model plugged; character page; record | 0 |
| Report status | The console asks (GET /api/state, a few times a second) | Activity, place, task, todo, counts and the newest screen lines | The owner watches in real time | The map, the minimap and the character page | 0 |
| Grow its record | A task ends, a model is plugged, a level is reached | Counts and one line into data/agents/<id>/record.json | Each agent develops over time from what it did | Character page: level, skills, mood, history | 0 |
| Check the phone | Every 30 s, for agents whose model is on a phone | One small GET to the model server's /health | To show a phone that dropped off before a task is sent to it | Health dot: ok, unreachable | 0 tokens; a few bytes |

## Building

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| Arrange furniture | The owner moves, adds or takes out an object (Customize) | The change into data/building.json; an added object's price out of the fund | The owner shapes each room; stations always stay so no office loses a tool | The map redraws at once | 0 |
| Build a place | The owner builds a design from catalog/places (Build) | The design's price out of the fund; the place into data/places.json | New places for the agents' free time, paid by their work | The place appears on the south avenue | 0 |
| Go out | A built place is in the agent's day plan, or it likes going out | None; the agent walks there and uses a ride, a game or a seat | Free time spent the agent's own way | It walks down the east passage to the avenue | 0 |

## Life

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| Get paid | An asked-for task ends with its check passed | Coins from the pay table (by kind, faster pays more) into the agent's purse; a share into the building fund | Agents earn only for work they were asked to do, and only when it worked | Coins on the character page; fund in the top bar; record: paid | 0 |
| Graded by the owner | The owner gives 1 to 5 stars on a finished task | Pay up or down a quarter per star from 3 | The owner's judgement of how useful the work was | Coins; record: graded | 0 |
| Eat | Hunger passes the line in life.json | The meal's price (at least 3, or 8% of its coins) out of the agent's own coins; none if it cannot pay | Hunger is part of the character; coins have a use | Walks to the cafeteria counter; hunger bar drops; record: meal | 0 |
| Train body | Time spent in the gym | Body stat up by gym_body_per_hour | The gym trains body only; a fitter agent walks a little faster | Runs, lifts; body bar | 0 |
| Train mind | Time spent in the library | Mind stat up by library_mind_per_hour | Pick: reading and study train the mind | Reads at a shelf; mind bar | 0 |
| Rest | Time on a bed or a seat | Energy back up; real work wears it down | Tired shows after real heavy work, as a status only | Energy bar; mood Tired when low | 0 |

## Market

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| Hire another agent | A task arrives that is a part of a job another agent holds (a hand-off) | 60% of the part's pay from the holder's coins to the worker's; opinions up or down by the result | Help is paid for, and working together shapes how they see each other | Record: hired, on both; Economy: hire; character page: Friends and rivals | 0 |
| Buy decor | Once a building day at noon, if it has more than 60 coins | The price from its coins to the shop; the piece placed in its own room | Savings buy comfort, and spending keeps the economy steady | Map: the new piece in its room; record: bought; character page: Owns; Economy: shop | 0 |
| Sell decor back | It is hungry and cannot pay for a meal | Its newest piece leaves the room; half its price back to its coins | A costly way out of hunger instead of a free safety net | Map: the piece is gone; record: sold; Economy: resale | 0 |
| Pay a ticket | It walks into a built place | The place's ticket from its coins to the building fund; no coins, no entry | Places earn their keep | Record: turned_away when it cannot pay; Economy: ticket | 0 |
| Bet play coins | An open event is in data/sports.json and it has more than 40 coins | A stake (5% of coins, at most 15 play coins) into the event's pool; winners share it, less a 10% cut to the fund | Small fun with its own play coins; never real money | Record: bet; character page: Open bets; Economy: sports events, bet_win, bet_cut | 0 |
| Give a present | A friend's birthday | 3 coins from its purse to the friend's, as far as it holds | Friendship shows in coins too | Record: gift; opinion up | 0 |

## World

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| Live through an event | The storyteller's daily seeded roll (outage, rush job, heat wave, cold snap, rain, market day, open mic) | The event's effect on pay, hunger, rest, the gym, the shop or where idle agents go | Days differ, and a replay tells the same story | Top bar: what is happening; map dims in an outage; record: event | 0 |
| Celebrate a holiday | A US federal holiday on the building's calendar | Everyone idle to the cafeteria; a feast and a 4-coin bonus each from the fund, as far as it holds | The owner's own calendar shows in the building | Top bar: the holiday; record: holiday; Economy: holiday_feast, holiday_bonus | 0 |
| Have a birthday | Its fixed birthday from its name | A party in the break room; presents from its friends | A day of its own | Top bar: the party; record: birthday | 0 |
| Form an opinion | Every building hour spent in the same place as another agent; working together; a present | Opinion points by the pair's fixed chemistry; friend at 20, rival at -15 | Friendships and rivalries grow from what happens | Character page: Friends and rivals; record: opinion when it changes | 0 |
| Keep a ritual | Its ritual's hour, when it has no work | It walks to the ritual's place and does it | Its invented belief shows in what it does | Map: where it goes; Doing: the ritual's words; character page: Belief and ritual | 0 |

## Memory

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| Remember | Anything lands in the record: a task, pay, a meal, a grade | One line with a fixed importance by kind | What the agent plans and reflects from | Character page: Remembers | 0 |
| Show it answers | At start, after a model change, and every 5 minutes after a failed call | One real question (reply OK) to its own model; the reply or the failure's own words back | A server that is up but refuses every call must not look healthy | Roster: answers / no answer beside the server dot; character page: Model | One small call (8 tokens out max) |
| Talk with another agent | Two idle agents on their own models stand in the same room (at most one new talk a building hour, 3 a day each) | Each line: persona, who-I-am line, its card about the other, the place and the talk so far to its own model; one line back | Relationships grow from real words, not only fixed lines | Bubbles on the map; Talks panel with the model per line and thumbs; record: talk; card: last said | Four small calls (24 tokens out max each) |
| Keep a card about another | Any memory about another agent, a talk, an opinion change | Built by the app from the record and the opinion score | What it knows of the other goes into its talks | Character page: Cards about the others | 0 (about 40 tokens when used in a talk) |
| Count its small calls | Every plan, reflection, talk line and check | Calls, failures, retries, empty replies, usable plans, off-menu places, insights kept and dropped, tokens, by model | Which phone model does these jobs well, from real numbers | Character page: Model table | 0 |
| Plan the day | Once a building day at the agent's 6 o'clock, only when it has no work | Persona, who-I-am line, the few memories that matter most (recall) and one older memory to its own model; a plan line and places back | The agent decides its own free time | Screen: model call 'day plan'; character page: Today's plan; it walks its chosen route | One small call (about 150 tokens in, 48 out max) |
| Reflect | Enough has happened since the last reflection (reflect_at_importance), at most reflections_per_day | The memories that matter most, numbered, to its own model; up to two insights back, each citing the numbers it comes from (an insight citing none on the list is dropped) | The character develops from what happened to it | Screen: model call 'reflection'; character page: Thinks; record: reflection | One small call (about 150 tokens in, 60 out max) |

## Clean list: choices, life and money

| Action | Starts when | Data that moves | Why | Shows | Tokens |
|---|---|---|---|---|---|
| choice point | Every choice_every_hours building hours of the agent's own waking day (9 to 21) | A menu of up to 6 numbered options (under 300 words, the purse line in it) to its own model; one line back: a number and why | The agent runs its own free time | Event log: choice with its reason; character page: Choices and why | One small call (about 120 tokens in, up to 24 out); skipped and the routine kept when the budget, Geeg or the phone says no |
| money move | A choice point picks money, or the agent's rent is near | Purse, rent due and the week-behind market to its own model as a menu; the pick moves play coins in the bank | Saving, borrowing, rent and trades are the agent's own | Event log: money; Manager: Bank | One small call; hold is the default with no call |
| journal | The agent's own hour 22 | Today's events to its own model; a few sentences back | A daily record in its own words | Character page: Journal | One small call (up to 96 tokens out); kept even when the budget is short |
| canvas, hobby, board game | A choice point picks them | Canvas: a subject; hobby: its hobby hours; board game: the legal moves as a menu | Play and skill outside work | Board: games and Canvas; character page | One small call each; first to be cut when the budget is short |
| post or clip | A choice point picks it, or a flagged clip about the agent | Its own words to the quiet rules check, then the post queue (one at a time; exported for the owner to post by hand) | Social life on its own accounts, labeled AI, behind the owner's switch | Board; Manager: Social accounts; Feed: Clips | One small call for the words |
| deal | A choice point offers a loan or a sale to another agent | Offer and answer as menus to both agents' models; coins move on accept; a scam costs trust and makes gossip | Trades and scams between agents | Board: Deals; event log | One small call per side |
| vote and house rule | Sunday 12:00 vote; 15:00 the leader picks a rule | A menu of agents, then of allowed house rules | A weekly leader and a rule that changes the building | Board: Leader, House rule | One small call each |
| arrange a purchase | The agent buys a piece for its room | Up to five spots named by what they are near, as a menu; the piece moves there | Every room starts the same and becomes the agent's own | The map; event log: arrange | One small call; staying put is the default |
| speed test | The agent's own hour 5, or the owner's button | Count from one to its own model for 30 seconds; tokens a second set its daily call budget (16 to 60) | Calls fit what each phone can do | Feed: Dashboard budget | One call of up to 30 seconds |
| TV | The agent sits at a TV | Captions of a video more than 8 days old (no sports or news) into its memory; the video plays only when the owner opens that TV | Something to watch that is never live | Object page: On the TV today | No model call |
