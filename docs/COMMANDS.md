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

## 16. Worker web through the laptop: `web.search`, `web.read`, `web.evidence` (worker design 3.4, speed item 10)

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
