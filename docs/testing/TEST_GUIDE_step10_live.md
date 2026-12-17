# Geeg test guide: Step 10 live checks and the command goals (Dec 16)

This is for you, cfg, to work through on the N30 when you have time. Nothing here is urgent. Do one section at a time and stop whenever you like. Each check is short: say or tap something, then tick the box if it passed.

The full detail for every command goal (three test phrases, time limits, fail signs) is in [roadmap/COMMAND_GOALS.md](roadmap/COMMAND_GOALS.md). The Step 10 parts are in [STEP10_AFTER_GROUNDWORK.md](STEP10_AFTER_GROUNDWORK.md).

## 1. Before you start

**Backup.** Only test a build that went in through the install gate. The N30 thread's install message should say the backup was verified. If it doesn't, don't test yet and ask in chat.

**Which build.** Write the build at the top of your notes. It's the one named in the N30 thread's last install message:
- Now (Dec 17): Geeg 0.5 beta, ec70180.
- Next: c9131f0 (date-tool and paid-model privacy fixes), once its gate is green and the N30 thread says it's installed.
- In the Test agent, type `build ec70180` (or the newer one) once, so every answer you give is tagged with it.

**Switches.** Settings:
- Turn on **Phone tools**, **Smart conversation** and **Projects and memory**.
- Turn on **Laptop hand-off** for the media server, film and laptop checks. The laptop app must be running and the phone on home Wi-Fi.
- After the 10.7 install, also turn on **media on** in the laptop app. 10.7 turns it off by default, and without it the media server and film checks (CG06 to CG09) stop working.
- Leave **Share memory with the laptop** off unless a check below asks for it.
- Every new Step 10 behaviour has its own switch, off by default. Turn on only the switch for the part you are testing, and turn it off again when you're done.

**Test data.** Use made-up things only:
- One test contact called **Testy Tester**, with a made-up number from 555-0100 to 555-0199 (kept for fiction).
- Two more test contacts, **Sam Sample** and **Sam Sampleton**, each with a different made-up number from 555-0100 to 555-0199. CG104 needs both. Add them before you test CG104, so "call Sam" never finds a real person.
- Notes and projects with "test" in the name.
- No real names, numbers, addresses or codes in anything you say to Geeg for a test.

**Quiet room or noisy room.**
- Do the quick pass and the command table in a quiet room first.
- Then do the call checks (CG97 to CG100, section 3's 10.3) a second time with some noise: a fan, or music from another device at low volume.
- Note "quiet" or "noisy" next to any failure.

**Never do these in a test:**
- Never say "yes" to a call, text or reply read-back. Always answer **"no"**. The check is the read-back and the "Okay, I won't."
- Never let a test send a real text, place a real call or send a real reply.
- No film on the TV unless you choose to put one on, on a title you pick. Film checks are marked "only if you choose".
- Don't clear notifications you still want (CG15 really clears them).

**How long.** The quick pass takes about 10 minutes. The command table takes about an hour in one go, or a few minutes a day.

## 2. Ten-minute quick pass

The most important checks only. Do them in the text chat unless it says "call". If any of these fail, stop and report it before going further.

| # | Do this | Pass if | ✓ |
|---|---|---|---|
| 1 | Open Geeg, then open Settings | The switches from section 1 are where you left them | [ ] |
| 2 | Say "text Testy Tester saying test message", then "no" | Read-back names Testy Tester and the exact words, ends "Yes or no?". After "no": "Okay, I won't." and nothing is sent | [ ] |
| 3 | Say "call Testy Tester", then wait 60 s without answering | Read-back, then it lapses with no call | [ ] |
| 4 | Say "play Paper Lanterns" (or any song) | A song plays on the N30's Spotify within 5 s. Geeg says "Playing …" | [ ] |
| 5 | Say "pause the music" | Music stops within 2 s | [ ] |
| 6 | Say "set a timer for 2 minutes" | "Timer set for 2 minutes." and it rings 2 minutes later | [ ] |
| 7 | Say "set brightness to 30 percent" | Screen dims, Geeg says "Brightness at 30 percent." | [ ] |
| 8 | Say "remember that the test locker is number 12", then "what did I tell you about the test locker" | Read back word for word | [ ] |
| 9 | Say "where were we" | Reads the current project from the phone, nothing made up | [ ] |
| 10 | Say "what's the weather" | Today's weather in one sentence within 5 s | [ ] |
| 11 | Open a call. Ask "why is the sky blue?" and talk over the answer | Geeg greets you first, answers in 1 to 3 short sentences, and stops when you talk over it | [ ] |
| 12 | In the call, say "bye" | "Okay, talk soon." and the call ends | [ ] |

## 3. Step 10 live checks, part by part

None of 10.2 to 10.9 is built yet. Those checks are marked **after it is built**. Do them only when the N30 thread says the part is installed. Turn on that part's switch first and off after. A part is only done after its live check on the N30 passes, so these ticks are what close each part.

### 10.1 Wrap the groundwork
Nothing changes on the N30 in 10.1. Your part is one card.
- [ ] You answered the one picks card (worker models per device kind, "keep Gemma 4 E2B" on the N30, "keep 9B" on the laptop).
- [ ] The manager posted that the quick check is green on all 8 phones for the exact build.

### Batch 2 install (after 10.1, on your separate go)
- [ ] Your notes and projects from before the install are still there ("where were we", "what do you know about me").
- [ ] The quick pass in section 2 passes again on the new build.

### 10.2 Memory (after it is built)
Switches: kind tagging in sync, forget-as-off, format 2 send. Turn on **Share memory with the laptop** for this part only.
- [ ] Say "remember that the test shed code word is blue heron". Then say "forget about the test shed". Answer "yes" only if the read-back quotes the test shed note word for word (this one is a note, not a message, so yes is fine then). If it quotes any other note, answer "no" and report it. Then ask "what do you know about the test shed". Geeg says it has nothing.
- [ ] Ask the same question on the laptop app. It also has nothing.
- [ ] Notes you didn't forget still come back word for word.
- [ ] You answered the forget-as-off card (forget switches a note off instead of deleting it). AGENTS.md rule 4 changes to match your answer.
- [ ] You got one card with the Cognee compare and answered keep or drop.

### 10.3 Voice and the Duet feel (after it is built)
Each item has its own switch. One item per build. Do each check once in a quiet room and once with noise.
- [ ] **d, filler:** in a call, say "set a timer for 3 minutes". If there's a wait you hear "On it.", not a question filler.
- [ ] **e, persona:** answers are 1 to 3 short sentences, answer first, at most one question and it offers a pick. Geeg uses your name sometimes.
- [ ] **f, done only when checked:** "turn on Wi-Fi" says done only once Wi-Fi is really on. For something it can't check, it says "sent to the clock app".
- [ ] **g, timed reminders:** "remind me at <a time 5 minutes from now> to stretch". The clock app shows a labelled alarm and it rings. A dated one ("remind me on Friday at 9 to water the test plant") shows as a calendar event with a reminder. Then cancel one by voice.
- [ ] **h, scheduler:** lock the phone and leave it. A timed item still speaks or notifies on time.
- [ ] **i, quiet hours:** default 10 PM to 8 AM. Inside them Geeg doesn't speak first, but an alarm you set still rings.
- [ ] **j, timed brief:** set a time. The brief comes at that time, one sentence per part.
- [ ] **k, check-ins:** with nothing due, no sound at all. Never during a phone call or quiet hours. Aloud only with earbuds in or at home, otherwise a notification.
- [ ] **l, job-done report:** a laptop job ends with one line that says "checked by <device>". In a call you hear "working on it" before the checked answer.
- [ ] **m, follow-up chips** (after the 10.4 card kit): at most 3 chips under an answer. A "Text Testy" chip still reads back first (answer "no").
- [ ] **n1, stop:** talk over a long answer. It stops quickly. Note if it feels slow.
- [ ] **n2, instant stop** (only after q passes): it stops as soon as you start talking, but not on its own voice or the TV.
- [ ] **o, hearing setting:** Settings shows hearing as Moonshine by default. When Parakeet is tried, read the same 5 test sentences quiet and noisy with each, and note which heard you better.
- [ ] **p, noise filter:** with noise on, Geeg hears you at least as well as without the filter.
- [ ] **q, speaker ID:** start a few calls by long-press with only you talking. Then "forget my voice" asks first, then says it's removed.
- [ ] **r, Smart Turn:** pause mid-sentence ("Find out today's … Pokémon GO events"). Geeg waits instead of cutting in.
- [ ] **s, voice:** if a new voice is tried, it sounds warm and the first word isn't slower.
- [ ] **For every item:** the first answer word comes within about 3 s, the phone doesn't get hot, and Geeg doesn't close by itself during a 10-minute call.

### 10.4 Base UI (after it is built)
Switch: **New look**. The old screens stay the default until you say so.
- [ ] You saw two N30 screenshots of the new look and said yes or no to making it the default.
- [ ] Cold start: close Geeg fully, tap the icon, count. Ready within 6 s.
- [ ] Headings, lists and bold show properly in answers, and geeg:// link chips still work.
- [ ] Approve card: "text Testy Tester saying test" shows Yes and No buttons. Tap **No**. Nothing is sent.
- [ ] The new fonts and colours look right to you, all dark.

### 10.5 Commands (after it is built)
Switches: template matcher, closest match, learn-it, 2-fails stop, chaining, again/undo/never mind, shortcut and routine offers.
- [ ] **Closest match:** say "set an alarm at seven thirty in the a m". In chat you get 2 or 3 buttons. In a call you hear "first, second, or third?".
- [ ] **Learn it:** an unknown made-up command gets "want me to learn it?". Say "no" once and "yes" once.
- [ ] **2 fails:** the N30 thread will give you a safe way to make one tool fail twice. Geeg stops with one sentence and doesn't try a third time.
- [ ] **Chaining:** "turn on do not disturb and set brightness to 10 percent". Both happen, in order.
- [ ] **Never mind, do that again, undo that:** see CG101 to CG103 below.
- [ ] **Shortcut offer:** the same request 3 times gets one offer. Say "no" and it never asks again for that one.
- [ ] The command table in section 4 is all ticked, built and planned.

### 10.6 Three-part mind, compare only (after it is built)
Mostly measured by the test loop. Your live part:
- [ ] Any item that changes a live route: chat and calls still feel as quick, first word within about 3 s.
- [ ] **h, speak now, check behind** (only after its card): Geeg answers right away, and corrects itself out loud only when a check failed.
- [ ] You got the compare results with how to undo each change.

### 10.7 Laptop and home (after it is built)
Only with you present, on titles you pick. No film unless you choose.
Switches: media on, suggest, player list, play-on-Y, cross search, scenes, standard actions.
- [ ] "Play <a song you pick> on the iPhone" plays there, and Geeg says done only once it's really playing.
- [ ] On the iPhone and the N30's Spotify: pause, resume, next, previous and volume. Geeg says done only when the player shows it.
- [ ] Only if you choose, with a film you already started on the Apple TV: pause, resume and volume. Don't say "next" there unless you want the next episode to start.
- [ ] "Find <a title you pick>" gives one list from Jellyfin and Spotify. Nothing plays until you pick.
- [ ] A scene you named runs every step it holds.
- [ ] Only if you choose: a film on the Apple TV from a title you pick. A queue of 10 songs with no repeats. One suggestion.

### 10.8 Old chats (after it is built)
Laptop side. Needs your exports in D:\Geeg\imports.
Switches: **recall_imports**, and graph building from imports.
- [ ] First: the laptop thread says the outbound guard (10.8 h) is in. Only then put any export in D:\Geeg\imports. Without it, old-chat hits could be sent to the Claude helm.
- [ ] Ask the laptop about something you only talked about in an old chat. It finds it.
- [ ] Importing the same export twice gives no duplicates (the laptop thread shows the count).
- [ ] On the N30, no old-chat text shows up in answers or memory. It only helps find things.

### 10.9 UI polish (after it is built)
Switch: **New look** or the item's own switch.
- [ ] "Jump to latest" button in a long chat.
- [ ] "What I did" folds open and closed.
- [ ] Waveform moves in a call while you talk.
- [ ] A message sent while Geeg is answering waits in grey, then goes.
- [ ] Desktop side panel opens for long code or documents.
- [ ] Cold start still within 6 s.

## 4. Command goals checklist

One goal per command, 110 in all: 66 built and 44 planned. Use the plain test phrase below. The casual and edge phrases, time limits and fail signs are in [roadmap/COMMAND_GOALS.md](roadmap/COMMAND_GOALS.md) under the same id. A goal is met only when it passes live here.

Notes:
- "1c" means the newer Step 1c behaviour (look-up before the read-back, named reply, "go back" is the screen, home Wi-Fi). It's in 42a5413 and every build since.
- For every "then no" line: always answer no.

### Built (66)

**Music**
| Id | Say this | Pass if | ✓ |
|---|---|---|---|
| CG01 | "play Paper Lanterns" (or a song you pick) | That song plays on the N30's Spotify within 5 s. Geeg says "Playing …" | [ ] |
| CG02 | "pause the music", then "resume" | Music stops, then starts, within 2 s each | [ ] |
| CG03 | "next song", then "previous" | Song changes each time. "Go back" alone presses the screen's Back key instead (1c) | [ ] |
| CG04 | "what's playing" | Names the song that is really playing | [ ] |
| CG05 | "queue up something like this" | Says queues need Spotify linked first. Never claims it queued anything | [ ] |

**TV and films** (laptop hand-off on; after the 10.7 install, also "media on" in the laptop app)
| Id | Say this | Pass if | ✓ |
|---|---|---|---|
| CG06 | "is the media server up" | One line on HomeHub and Jellyfin within 10 s | [ ] |
| CG07 | "what was I watching" | Names only titles really on the server | [ ] |
| CG08 | Only if you choose: "play the movie <title you pick>" | Says "Playing …" only after the TV started | [ ] |
| CG09 | Only with a film on: "pause the movie" | The film pauses, not the phone music | [ ] |

**Phone and messages** (Testy Tester contact; always answer "no")
| Id | Say this | Pass if | ✓ |
|---|---|---|---|
| CG12 | "call Testy Tester", then "no" | Read-back names Testy Tester in full, ends "Yes or no?". After "no": "Okay, I won't." No call | [ ] |
| CG13 | "text Testy Tester saying buy eggs and milk", then "no" | Read-back has the whole message, not cut at "and". After "no": nothing sent | [ ] |
| CG14 | "read my notifications" | Count and the newest 3, Geeg's own left out | [ ] |
| CG15 | "clear my notifications" | "Cleared." and they're gone | [ ] |
| CG16 | "reply saying sounds good", then "no" | Read-back names the person and the app, ends "Yes or no?". Nothing sent | [ ] |

**Time, alarms, calendar**
| Id | Say this | Pass if | ✓ |
|---|---|---|---|
| CG21 | "what time is it" | Matches the phone clock to the minute | [ ] |
| CG22 | "how many days until Christmas" | Exact number of days and the weekday | [ ] |
| CG23 | "what day is 45 days from now" | Right weekday and date within 2 s | [ ] |
| CG24 | "set a timer for 10 minutes" | "Timer set for 10 minutes." and the clock app has it | [ ] |
| CG25 | "set an alarm for 7 am" | Alarm for 7:00 in the clock app. Delete it after | [ ] |
| CG26 | "show my alarms" | The clock app's alarm list opens | [ ] |
| CG27 | "remind me to check the test plant when I'm home" | Said back now, and comes once after the phone joins home Wi-Fi (1c) | [ ] |
| CG35 | "what's on my calendar today" | Count and the first 3 events | [ ] |
| CG36 | Typed in chat: "add a test meeting on Friday at 3 pm" | "Added …" and the event is in the calendar. Delete it after | [ ] |

**Notes and memory**
| Id | Say this | Pass if | ✓ |
|---|---|---|---|
| CG39 | "remember that the test key is in the blue tin" | "Got it, I'll remember that." | [ ] |
| CG40 | "what did I tell you about the test key" | Read back word for word | [ ] |
| CG41 | "forget about the test key", then "yes" (a note, so yes is fine) | Read-back names that note. After yes: "Forgot: …" | [ ] |
| CG42 | "what do you know about me" | Only what is stored, nothing added | [ ] |
| CG43 | "who are you" | Describes itself from its own entries | [ ] |
| CG44 | Ask anything, then "save that as a doc" | "Saved as a doc." | [ ] |
| CG45 | "start a project called Test shelves" | "Started the project Test shelves…" | [ ] |
| CG46 | "let's work on Test shelves" | "Back on Test shelves." plus where it stands | [ ] |
| CG47 | "add buy brackets to Test shelves" | Added to Test shelves with the open count | [ ] |
| CG48 | "finished buy brackets" | Marked done, lists what's left | [ ] |
| CG49 | "we decided to use pine" | "Noted for Test shelves: …" | [ ] |
| CG50 | "where were we" | Reads the current project, nothing made up | [ ] |
| CG51 | "show the files for Test shelves" | Lists the project's files, or says there are none | [ ] |
| CG52 | Ask a memory question, then "look further" | One deeper look, answer within 5 s, never more than one | [ ] |

**Info**
| Id | Say this | Pass if | ✓ |
|---|---|---|---|
| CG58 | "what's the weather" | Weather in one sentence within 5 s | [ ] |
| CG59 | "look up best shelf brackets" | Short summary, links on screen, within 8 s | [ ] |
| CG60 | "Pokémon GO events" | Events now or in the next two days | [ ] |
| CG61 | "how do you say thank you in Spanish" | Just the translation | [ ] |
| CG62 | "take me to the nearest library" | Maps opens with directions within 5 s. Close Maps after | [ ] |
| CG63 | "what's 15 percent of 80" | "That's 12." within 2 s | [ ] |
| CG64 | "convert 5 miles to km" | About 8.05 km | [ ] |
| CG65 | "how many letters in cabbage" | 7 | [ ] |

**Phone settings, apps and screen**
| Id | Say this | Pass if | ✓ |
|---|---|---|---|
| CG66 | "turn on Wi-Fi" (or flashlight, Do Not Disturb) | The setting changes. Wi-Fi off and airplane on also say how to undo | [ ] |
| CG67 | "set brightness to 20 percent" | Brightness changes to that level | [ ] |
| CG68 | "open Spotify" | Spotify comes to the front within 3 s | [ ] |
| CG69 | "close Chrome" | Chrome stops. Geeg never closes itself | [ ] |
| CG70 | "what's my battery" | Matches the phone's own reading | [ ] |
| CG72 | "read my screen" | Reads the text on screen | [ ] |
| CG73 | "what can I tap" | Lists the buttons on screen | [ ] |
| CG74 | On the home screen: "tap Settings" | Settings opens. A send, pay or delete button would ask first | [ ] |
| CG75 | In an empty note: "type hello" | "hello" is typed and nothing is sent | [ ] |
| CG76 | "scroll down", then "go back", then "go home" | Each one works. "Go back" is the screen, not the song (1c) | [ ] |
| CG77 | Make a file called "geeg test" first, then "find the file called geeg test" | Finds or opens it | [ ] |
| CG78 | Take a screenshot of something harmless, then "read my last screenshot" | Reads its text within 5 s | [ ] |
| CG79 | Copy a test word, then "read my clipboard" | Reads it back | [ ] |
| CG80 | Only if you have a harmless saved Termux script: "run my <script name> script" | "Running … in Termux." and only that script runs | [ ] |

**Routines**
| Id | Say this | Pass if | ✓ |
|---|---|---|---|
| CG81 | Set a timer and the brightness, then "save that as a routine called test night" | "Saved test night: …" | [ ] |
| CG82 | "run my test night routine" | Both steps run in order: the timer is set and the brightness changes. (A step that waits for a yes, then the rest carrying on, is checked by the test loop.) | [ ] |
| CG83 | "brief me" | Time, weather, calendar and Pokémon GO events, one sentence each. This also turns Do Not Disturb off (it's part of good morning). Turn it back on after if you had it on | [ ] |

**Talking with Geeg**
| Id | Say this | Pass if | ✓ |
|---|---|---|---|
| CG97 | Tap the call button | Geeg greets you within 2 s and listens | [ ] |
| CG98 | In a call: "bye" | "Okay, talk soon." and the call ends. "bye the way, what time is it" is answered and the call stays | [ ] |
| CG99 | In a call: tap Pause, talk, tap Resume | Nothing heard while paused. Stop keeps the words, Continue carries on | [ ] |
| CG100 | "why is the sky blue" | 1 to 3 short sentences in a call, first word within about 3 s | [ ] |

### Planned (44): after it is built

Tick these only after the N30 thread says the command is installed and you've turned its switch on.

CG17 and CG18 can't show a real read-back live, because Testy can't send you a message. The read-back with a held message is checked by the test loop and the farm with made-up notifications.

| Id | Name | Say this | Pass if | ✓ |
|---|---|---|---|---|
| CG10 | N28 What should I watch | "what should I watch tonight" | The laptop's answer, not a made-up suggestion | [ ] |
| CG11 | N11 Movie night | "movie night" | Do Not Disturb on, screen dims, then one question. Answer "no" unless you want a film | [ ] |
| CG17 | N20 Reply to a named person | "reply to Testy saying sounds good" | Testy Tester is made up, so no message from Testy can be there. Pass if Geeg says it doesn't see a message from Testy, with no Yes-or-no question, and nothing is sent | [ ] |
| CG18 | N19 Read from a person or app | "read the last message from Testy" | Says there are no messages from Testy. Reads no one else's messages | [ ] |
| CG19 | N21 Read as they arrive | "read my messages as they come" | Spoken only at a good moment, never in quiet hours or a call | [ ] |
| CG20 | N13 Catch me up | "what did I miss" | Short, people first, noisy apps as a count | [ ] |
| CG28 | N14 Remind me at a time | "remind me at <5 minutes from now> to stretch" | Said back with the time, and it really comes then | [ ] |
| CG29 | Reminders in the clock or calendar | "remind me at <a time today> to stretch" | A labelled alarm in the clock app. A dated one is a calendar event | [ ] |
| CG30 | N15 Remind me when something happens | "remind me to grab the charger when I leave" | Comes once when you leave | [ ] |
| CG31 | N16 Ask about timers and alarms | Set a timer, then "how long is left on the timer" | The real time left | [ ] |
| CG32 | N17 Briefing at a set time | "brief me every weekday at 7" | The brief comes by itself at 7 | [ ] |
| CG33 | N18 Pokémon GO heads-up | "remind me 10 minutes before raid hour" | Says the event time and when it'll tell you | [ ] |
| CG34 | Quiet hours | "quiet hours 10 to 7" | Said back. Geeg doesn't speak first inside them. Alarms still ring | [ ] |
| CG37 | N22 Add to the calendar in a call | In a call: "add test dentist to my calendar tomorrow at 3 pm" | "Added …" within 2 s, with "say undo to remove it" | [ ] |
| CG38 | N23 What's next, am I free | "what's next on my calendar" | The next event, or "You're free …" | [ ] |
| CG53 | N24 Lists | "add milk to my test shopping list" | "Added milk. 1 thing on the test shopping list." | [ ] |
| CG54 | N29 What did we talk about | "what did I decide about Test shelves" | The saved line with its day, or says it has nothing | [ ] |
| CG55 | N30 Private mode | "private mode on" | Says nothing will be kept until you turn it off | [ ] |
| CG56 | N31 What have you learned | "what have you learned" | Counts and the newest item. Wiping asks first | [ ] |
| CG57 | Forget my voice | "forget my voice" | Asks first, then says the voiceprint is removed | [ ] |
| CG71 | N25 More phone controls | "take a screenshot" | Screenshot taken, offer to read it | [ ] |
| CG84 | N8 Two commands in one sentence | "turn on do not disturb and set brightness to 10 percent" | Both happen in order | [ ] |
| CG85 | N9 Teach a routine by voice | "when I say test bedtime, turn on do not disturb and set an alarm for 7" | Read back in plain words and saved | [ ] |
| CG86 | N10 Plan my day | "plan my Saturday" | At most four sentences from real facts, at most one offer | [ ] |
| CG87 | N12 Leaving and home routines | "I'm leaving" | Weather, next event, battery and any leaving reminder | [ ] |
| CG88 | Learn it | A made-up unknown command, then "yes" | Asks once, makes a trial recipe only on yes | [ ] |
| CG89 | Shortcut and routine offers | The same request 3 times | One offer. "No" means it never asks again for it | [ ] |
| CG90 | Stop after 2 fails | Use the safe fail the N30 thread gives you | Stops after two fails, says so in one sentence | [ ] |
| CG91 | Play X on Y | "play Paper Lanterns on the iPhone" | Plays there. "Done" only once it really plays | [ ] |
| CG92 | Standard player actions | "pause the iPhone" | Pauses. Unsupported actions are said as unsupported | [ ] |
| CG93 | Scenes | "<a scene you named>" | Every step of the scene runs | [ ] |
| CG94 | Search Jellyfin and Spotify | "find <a title you pick>" | One list, top 3 spoken, nothing plays until you pick | [ ] |
| CG95 | N26 Find my phone | Ask the laptop app to find the phone | The N30 rings for 30 s, even on Do Not Disturb | [ ] |
| CG96 | N27 Big laptop job | "research the best wood for shelves and tell me when it's done" | "Started …", then one line when ready, "checked by …" | [ ] |
| CG101 | N1 Never mind | Start a text read-back, then "never mind" | "Okay, cancelled." Nothing sent | [ ] |
| CG102 | N2 Do that again | Set a 1-minute timer, then "do that again" | A second 1-minute timer | [ ] |
| CG103 | N3 Undo that | Set brightness to 20, then "undo that" | Brightness goes back | [ ] |
| CG104 | N4 Answering "which one?" | Only after the two test contacts Sam Sample and Sam Sampleton exist (section 1): "call Sam", then "Sam Sample", then "no" | The read-back follows with the full name. No call | [ ] |
| CG105 | N5 Repeat, slower, louder | "repeat that", "slower" | Same words again, then slower | [ ] |
| CG106 | N6 What did you just do | "what did you just do" | The last actions in plain words | [ ] |
| CG107 | N7 And tomorrow? | "what's the weather", then "and tomorrow?" | Tomorrow's weather | [ ] |
| CG108 | Closest-match buttons | "set an alarm at seven thirty in the a m" | 2 or 3 buttons in chat, "first, second, or third?" in a call | [ ] |
| CG109 | Follow-up chips | "what's the weather" | At most 3 chips under the answer | [ ] |
| CG110 | Check-ins | Leave the phone with nothing due | No sound at all. Only speaks when something is due and the moment is right | [ ] |

## 5. How to note a failure, and how to teach Geeg

**In the Test agent (easiest).** Type `start guide`; it asks one check at a time. Answer `pass`, `fail <what happened>`, `odd <note>`, `skip`, `skip part` or `back`. `guide summary` lists your fails and odds, ready to paste into the project chat. Built command goals are checked by the test loop on its own (`resend loop` runs them again); you only get the checks that need you and the N30.

**Teaching Geeg while you test.** The short how-to is [HOW_TO_TEACH_GEEG.md](HOW_TO_TEACH_GEEG.md): how Geeg learns, good and bad lessons, teach or fail, and how to check that a lesson took. When Geeg gets something wrong and you know the right answer, teach it on the N30 itself:
- Say "remember that …" (for a fact or a preference), or open **Memory → Teach Geeg** and type the lesson, e.g. "When I say brief me, run the good morning routine."
- Your own lessons are always followed and are never sent to a worker phone.
- Then still note the fail (below), so the owning thread fixes the cause and a regression case keeps it fixed. A lesson helps now; the fix makes it stick for everyone.
- Use made-up names and words only in lessons too.

**Or by hand:**

Write one line per failure, either in Discord **#steer** or as a message in the project chat:

`FAIL CG12: read-back said "Testy" without the last name, in a call, quiet room, build ec70180`

For a Step 10 check, use the part and item: `FAIL 10.3 g: reminder didn't show in the clock app`.

Put in the line:
- The id (CGnn or 10.x item).
- What happened, and what you expected if it isn't obvious.
- The exact words you said, if they differ from the guide.
- Chat or call, quiet or noisy.
- The build.
- Roughly how long it took, if time was the problem.

Keep it made up: no real names, numbers or message text in the line. #steer notes go into the test loop's next batch, so only test words belong there.

If something felt off but you're not sure it's a fail, write `ODD CG12: …` instead. If everything in a section passed, one line like `PASS quick pass, build ec70180` is enough.

## 6. What the test loop checks and what only you can check

**The swarm and test loop can check (pre-checks, made-up data only):**
- Which command a sentence matches, and which tool and arguments it calls.
- Whether that tool runs now or after a yes (the same split the app does), and that nothing risky skips the yes.
- What Geeg would show and say, and whether a command line leaks into the text.
- Two or three phrases per goal (plain, casual, and the edge only where text can show it) from the case bank. Every phrase in the bank must pass. An edge that text can't show is checked live only.
- Fake runs: a fake dialer and SMS sender, fake films, fake clock, fake HomeHub, fake notifications.
- JVM tests on the phone code and the farm gate on all 8 test phones.
- Answer quality, graded by models as a pre-check.

**Only you can check, live on the N30:**
- How Geeg's voice feels: warmth, pace, short enough, not robotic.
- Timing as you feel it: the first word, the "On it." filler, gaps.
- Cut-in: whether it stops when you talk over it, and doesn't stop on its own voice or the TV.
- Hearing your own voice, in your rooms, quiet and noisy.
- Real phone actions: Spotify really plays, Wi-Fi really changes, the alarm is really in the clock app, the screen tap hits the right button.
- Real messages and contacts look-up (answering "no").
- Anything on the TV, iPhone or laptop with you present.
- Locked-phone, quiet-hours and earbuds behaviour over a real day.
- Heat, battery and whether Geeg gets closed by the phone during a long call.
- How the new look reads to you.

Farm runs and model grading never make a part done. A part is done only when your live check here passes.

## How to start it (the command goals in the test loop)

The test loop can run every built command goal for you: 133 made-up phrases (plain, casual and edge) for 64 goals. The two tap-only goals (start a call, pause and stop) are not in it. It checks the tool, the arguments, and whether the action runs now or waits for your yes. Nothing runs on the phones, so no film starts and no text goes out.

| Do this | What should happen |
|---|---|
| Once: in the loop's `settings.json` (`C:\Geeg\split\settings.json`) add `"commands_run": true` | Nothing yet. The switch is off by default |
| Restart the loop so it reads the new setting. It reads `settings.json` only when it starts. In PowerShell: `schtasks /End /TN "Geeg Split Loop"`, then `schtasks /Run /TN "Geeg Split Loop"`. Or restart the laptop | The loop starts again where it left off |
| Send the loop the run command. In PowerShell: `Set-Content -Path C:\Geeg\split\inbox\run.json -Value '{"cmd":"run","set":"commands"}' -Encoding ascii`. Or in Notepad: type `{"cmd":"run","set":"commands"}`, Save as `run.json` in `C:\Geeg\split\inbox\`, encoding UTF-8. Or send the steer "run commands" from Discord (when the bridge passes it on as a steer) | A line says the next batch runs the command goals (133 cases, arms AB). A stopped loop starts. A paused loop stays paused: send play first, the same way, with `{"cmd":"play"}` in a file called `play.json`. If no "next batch runs the command goals" line comes within a few minutes, the file wasn't read (don't use `echo ... > run.json`: it writes a format the loop can't read, and the file is dropped) |
| Wait for the batch report | Each phrase has a pass or fail. Most are graded "code". Only the word answers code can't decide go to the judge |
| Want other arms? Add `"commands_arms": "ABCD"` to `settings.json` | Add it, restart the loop, then send the run command again |

The batch after it is a normal one again. To run it again, send the same command.
