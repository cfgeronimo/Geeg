# Geeg: one finished product
Plan of Dec 16, 2026 (Tue Dec 15 evening Pacific). This is the one plan every Geeg thread works from.

**In short:** first, every finished phone part goes into one N30 app (the new hearing, "Hey Geeg", the
power-button call and screen control). Second, the phone gets quick on its own when the laptop is away.
Third, the laptop app is finished, with Opus as the main brain and the 9B as the free fallback. Fourth,
all eight worker phones take jobs. Fifth, one spoken test goes phone → laptop → swarm and comes back
spoken. Last, the code becomes one line and is tagged Geeg v1.

## How to read this
Each step has the same parts:
- **Owner**: the only thread that does it.
- **Starts from**: what is true right now. Pick up from here.
- **Do**: the actions, in order. Tick them off in the owner's checklist.
- **Done when**: the checks that must pass. A step isn't done until all of them pass.
- **If it fails**: what to do instead of stopping.
- **Hands to**: which step starts next. The owner messages "Bring Geeg together", which updates the
  live status at the bottom and starts that step.

Steps 1–2 (phone), 3 (laptop) and 4 (swarm) run side by side because they touch different machines.
Step 5 needs all four. Step 6 needs step 5 and cfg's yes.

```
1 One N30 app ──► 2 Phone fast alone ──┐
3 Laptop app finished ─────────────────┼──► 5 Together test ──► 6 One code line, Geeg v1
4 Workers finished ────────────────────┘
```

## Safety first (cfg, Dec 15, 9:08 PM): applies to every step
- **N30 backup before every install.** Before any app install on the N30, the N30 thread copies
  the installed APK, the app's data (/data/data/app.geeg: memory db, conversation, projects, settings)
  and the list of model files to the laptop at D:\Geeg\backups\N30\<date-time>. It checks that the
  copy opens. There's no install without a fresh backup. A restore is tried once, on a copy, so we
  know it works.
- **Rollback point.** The build before every install is noted in the step's report.

### Safety pieces (from GEEG_NEXT_STEPS step 2): checked in the code at 35062c6
| Piece | State |
|---|---|
| One memory database (geeg_memory.db) with core memory and a sorted archive | **Built and on the N30** (app.geeg.mind) |
| Ranked memory search | **Built**: keyword ranking by overlap, category, use and recency. It uses plain keywords, not SQLite FTS. That's fine at today's size, and FTS is added when memory passes about 2,000 items. |
| Log of every tool run | **Built** (ToolLog: time, tool, ok or failed, ms; no message text) |
| Time limit on every tool | **Built** (20 s per tool) |
| Nightly reflection and lessons | **Built** |
| Diagnostics screen | **Missing**. Added as step 1b. |
| Tool calls under 8 s | **Not measured since the speed work**. Added as step 1b. |
| Memory shared by the N30 and the laptop | **Missing**. The laptop app has its own mind.db and nothing syncs it with the phone. Added as step 3, item 8. |

## Step 1: One N30 app
- **Owner:** N30 thread ("Geeg - N30 Application Development").
- **Starts from:** the N30 runs 5730edc (394 tests): chat with streaming, call, phone tools waves 1–3,
  memory and projects, laptop hand-off. PR 3 (speech-android hearing, "Hey Geeg", power-button call,
  wave 4 screen control) was never installed. It is merged with the phone app on
  `claude/project-thread-krol6x` @ 3e457d4, but has not been compiled yet.
- **Do:**
  1. Finish the step 2 timing run first, so only one job uses the phone.
  2. Merge krol6x @ 3e457d4 into `claude/project-thread-3jzinm` on the laptop.
  3. Run tests, build and lint (JAVA_HOME=C:\Android\jdk-17, arm64 only, patched speech-android copy).
     Fix real errors. Never weaken a test.
  4. Back up the N30 (see Safety first), note the current build as the rollback point, then install on
     the N30 (de55e241) under cfg's standing go-ahead. New switches start off.
  5. Live checks on the N30:
     a. Hearing test: `HearingTestActivity` with engines geeg,soniqo on the 18 clips.
     b. "Hey Geeg" wakes Geeg with the screen off and starts a call. (cfg, 10:37 PM: leave the wake word
        off; it moves to after v1, and a long press of the power button is the way in.)
     c. Long-press power opens a Geeg call.
     d. Screen control taps a safe button by its words and asks first before a risky one.
     e. With the wake word and Phone tools switches off, their permissions are not granted (D1).
     f. Regression: a call, a chat, "15 percent of 80", "play Hey Jude", and one laptop hand-off still work.
  6. Set the default hearing to the engine with fewer mistakes. On a tie, pick the faster one.
- **Done when:** all tests, build and lint pass; checks 5a–5f pass on the phone; the test count,
  install time and hearing scores are reported.
- **If it fails:** keep the merge on a side branch, leave the phone on 5730edc, and report what blocks.
  If only one part fails (for example the wake word), switch that part off by default, install the
  rest, and add the fix as its own line under step 1.
- **Hands to:** step 5, once step 2 is also done.

## Step 1b: Safety pieces finished
- **Owner:** N30 thread. It runs right after step 1, using the same backup.
- **Starts from:** the table above.
- **Do:**
  1. **Diagnostics screen** in Settings: the last 20 tool runs from ToolLog, the model and its speed,
     the laptop link (Wi-Fi, USB or down), memory item counts, the last backup time, and the
     app's storage and RAM.
  2. **Measure tool calls** ("set a timer", "15 percent of 80", "turn on Wi-Fi", "what's the weather")
     5 times each. If any is slower than 8 s, shrink the tool prompt or use the cached prefix, then
     measure again.
- **Done when:** the screen shows live values on the N30, and every measured tool call is under 8 s.
- **Hands to:** step 5.

## Step 1c: Command fixes found by replaying 195 phrases (before v1)
- **Owner:** N30 thread. Found by the research thread by reading the code, not live. Full details are
  in VOICE_COMMANDS_LOGIC.md, part 3.
- **Do (send and approval bugs first):**
  1. "Reply to Alex saying sounds good" sends "to Alex saying sounds good" to whoever wrote last. Parse
     the recipient and the message apart.
  2. For call, text, reply and forget, the read-back comes before the look-up, and a reply's target is
     only picked when the yes arrives. Look up first, read back the real target, and lock the target
     before asking.
  3. A routine drops every step after one that needs a yes. It should continue once the yes comes.
  4. "Go back" plays the previous song and never presses the screen's back button. Decide by context
     (music playing vs screen control).
  5. "When I'm home" is true on any Wi-Fi. Use the home network's name.
  6. "I'm home" and "I'm leaving" are on the cheat sheet, but no such routines exist. Add them or take
     them off the sheet.
  7. Bring docs/COMMANDS.md up to date with the code (part 6), and either call LearningLog or remove it.
- **Done when:** a test exists for each bug, and items 1–3 are checked live with a "no" at the
  confirm, so nothing is sent.

## Step 1d: Geegee, the conductor app (cfg, Dec 18: "Push the update under a different application name Geegee")
- **Owner:** the "Geegee" thread, on branch `geegee/dot-conductor` (worktree C:\Projects\Geeg-geegee),
  made from the build on the N30 (500a040). It changes nothing in the Geeg app on the phone.
- **Starts from:** Geeg already has the voice call, the phone tools, memory and the laptop hand-off, but
  it opens on the chat, is not full screen, never hands work off inside a call and cannot be asked
  what the laptop is doing.
- **Do:**
  1. The conductor's rules and the laptop jobs (`app.geeg.dot`), behind the switch "Conductor", off
     in Geeg. Written up first in docs/COMMANDS.md section 21.
  2. The conductor's screen (`app.geeg.ui.dot`): one thread, full screen, calls on the same screen,
     Activity with each job's progress and result, Allow and Deny for anything that wants a yes.
  3. A "geegee" build type: package `app.geegee`, name "Geegee", its own icon and data, the switch
     on from the first start. It installs beside `app.geeg`, never over it.
  4. On the N30: install it and copy the speech files and the phone's model into its own folders.
     It stands on its own (cfg, Dec 18): Laptop hand-off starts off, and the laptop side of the
     hand-off is the laptop thread's (cfg tells them). The link to the laptop app is saved, so
     switching hand-off on in Geegee's Settings is all it takes later.
- **Done when:** the unit tests, the build and lint pass; Geegee opens full screen on the N30, hears
  and answers on its own; `app.geeg` and its data are unchanged. With hand-off switched on later:
  "research …" starts a laptop job, "what are you working on" names it, and the result comes back
  into the thread.
- **If it fails:** uninstall `app.geegee` (its data is its own). Nothing else has to be undone.
- **Not part of it:** the 8-phone farm run and the install gate guard `app.geeg`; this step never
  installs that package. Before the conductor is switched on in Geeg itself it goes through both.
- **Hands to:** cfg, who tells the main threads the new app's name. Folding the conductor into Geeg
  is a later step for the N30 thread.

## Step 1e: Geegee does things: tools, a worker and a free brain (cfg, Dec 18: "a fully capable assistant")

- **What cfg asked:** open any app from ordinary speech; "play music" in the app he uses (not Spotify);
  find the best YouTube video and play it; "find me the best budget phone for my phone swarm" researched,
  explained, the page opened and bought only with his yes; the right model for code; a free alternative
  to GPT. Written up first in docs/COMMANDS.md section 22.
- **Built** (branch `geegee/dot-conductor`, switch `agent`, on in Geegee):
  1. App, music and YouTube from ordinary speech, by rules, with apps found by their real names where
     the phone shows them under other ones (`app.geeg.agent`).
  2. Larger jobs on the phone itself when no laptop is linked: search, read, write up with sources and
     a page to open; "open it" and "buy it" (a yes first; Geegee never pays).
  3. The cloud brain (switch `freeBrain`): model services by kind of work, keys in Geegee's menu, one
     screen that keeps anything personal on the phone. Since Dec 18 (cfg: "all the free models with
     usage limits ... connected and ready to go and I'll just swap through them. I want deepseek in
     there too and claude login"): every service that is still free to call (eight with a key, one
     without an account), DeepSeek and Claude with his own keys, one tap or one sentence to swap, a
     test and a model list per service.
- **Done when:** the unit tests, the build and lint pass; on the N30 a spoken "pull up YouTube",
  "play … ", "look up … on YouTube" and "open my email" do it; with the free brain on, "find me the
  best …" comes back with a sourced answer and "open it" opens the page.
  4. A task inside another app, step by step (`ScreenAgent`): the brain sees the screen as numbered
     lines, only in the apps cfg allows (public apps to start with), and a tap that pays or sends
     waits for his yes.
- **cfg's decisions (Dec 18, on the question card):** the free brain is on in Geegee, the no-account
  service included; which apps the brain may see is a setting, public apps to start with.
- **Still needs cfg:** a key pasted in Geegee's menu (Brain) for each service he wants: none was there
  on Dec 18, so every keyed service is built and unit-tested but has never answered on the phone.
  The no-account models do research well enough and tasks inside apps badly.
- **Cannot be done as asked:** signing in with his Claude subscription inside Geegee. Anthropic
  allows that only in its own apps and in Claude Code.
- **Built instead (cfg, Dec 18: "Yes for everything"):** his plan reaches Geegee through Claude Code
  on the laptop. A small service of Geegee's own (`laptop/geegee/claude_plan.py`, installed in
  `C:\Geeg\geegee`, started hidden at logon) asks the Claude Code that is signed in there, and
  Geegee's Brain page has it as "Claude plan": asked only when he picks it, over the cable or the
  home Wi-Fi, with the free services taking over anywhere else. Only the plan, never a key. It
  steps back at 85% of the week, or of a model's own limit, so builds keep their share. The Geeg
  Laptop app is not changed. Set up and linked with `tools\geegee-claude-link.ps1`; written up in
  docs/COMMANDS.md section 22.
- **Geegee 1.0 (cfg, Dec 18: "Let's get 1.0 done with all the changes YOU deem necessary and then
  push"):** version 1.0.0, tagged `geegee-v1.0.0`, branch pushed. What it is, what went in last and
  what it does not have yet are in docs/GEEGEE.md. Changes made for it: times said in words for alarms
  and timers (COMMANDS.md section 23), research reads the public web only, the Claude plan's link
  follows the laptop's address, the thread's header, the version in the menu, a backup of Geegee's own
  data before an install.
- **If it fails:** switch `agent` off in Geegee's Settings; everything is as in step 1d.
- **Not part of it:** paying (always cfg's own yes); the farm run.

## Step 2: Phone fast on its own
- **Owner:** N30 thread.
- **Starts from:** when the laptop is away, the phone's first word takes about 55 s in a long chat,
  because the model re-reads the whole conversation. d96eb30 (a shorter, cache-friendly window) is
  being measured.
- **Do:**
  1. With the laptop blocked for Geeg, measure time to first word for three writing requests in a row
     in a 15+ turn chat, before and after d96eb30.
  2. Check whether the changing "keep in mind" message sits before the history. If it does, move it
     just before the last user message, with a test, and measure again.
  3. Unblock the laptop and confirm a hand-off still works.
- **Done when:** the phone's first word with the laptop away is under 10 s in a long chat, and answers
  are unchanged.
- **If it fails:** report the numbers and what the prompt cache reuses per turn, then try the next
  smallest change (a shorter persona, a smaller tool prompt), one at a time.
- **Hands to:** step 5, with step 1.

## Step 3: Laptop app finished (the main hub)
**cfg's definition (Dec 15, 9:01 PM):** the laptop app is finished when it knows how to delegate and
distribute tasks properly, writes and distributes complex prompts, and produces complete answers and
products, including images and other complex work. This must work with whichever model is chosen on
the laptop. The laptop is the main hub for every task and request. (Approvals for sends, payments and
deletes are still asked on the N30.)
- **Owner:** laptop thread ("Geeg - Laptop Application Development").
- **Starts from:** e90fd67 is live. Opus runs hidden on cfg's plan and the 9B (L1) is the fallback.
  The helm is hardened. Triage and L1 start/stop are in e19eebf (being tested). There's a job pipeline
  (plan, parts, cross-check, merge) with json_schema plans. There's no image model and no prompt
  profile per model yet.
- **Do:**
  1. **Hub.** Every request goes into the laptop's one queue, whether it comes from the N30, the
     Desktop page or a worker, with one shared job log. The N30 keeps memory and approvals.
  2. **Delegation.** Triage decides one of four things: answer directly, use one tool, send to one
     worker, or split over the swarm. It decides by kind, size, what the job needs (code, image, web,
     long context) and which devices are free, hot or offline. The learner tunes it from results.
  3. **Prompt builder.** Each part gets a structured prompt: role, goal, the context it needs (and only
     that), constraints, the output format as a schema, and how it will be checked. One profile per
     model family (Claude, Qwen, Gemma, the cloud models) sets the chat template, length, thinking
     on or off, and examples.
  4. **Complete products.** The output kinds are an answer, a document (Markdown, Word or PDF), a code
     project that builds and passes its own tests, a spreadsheet, and an image. Each one goes through
     a check, then a redo, then escalation to a bigger model before it's called done.
  5. **Images.** A local image model on the 6 GB GPU (for example a stable-diffusion.cpp or ComfyUI
     build of a small fast model). **cfg said yes to the download (9:16 PM)**, as long as it is
     capable and runs well within the laptop's 6 GB GPU and 16 GB RAM.
  6. **Any model.** The model chosen in the laptop app (Opus, 9B, a cloud model) runs the plan and the
     merge, and the profiles keep its prompts right.
  7. **Benchmark.** A fixed 30-task set in laptop/swarm/results: 10 quick questions, 5 tool tasks, 5
     writing tasks, 5 code projects, 3 research jobs and 2 images. Each task has a reference "right
     route" and a scoring sheet.
  8. **Shared memory.** The N30's geeg_memory.db stays the master. The laptop keeps a read copy, synced
     over the link: new items and edits flow to the laptop, a "forget" removes the item there too, and
     the laptop's own learnings go back to the N30 as suggestions. Done when an item saved on the phone
     shows up in a laptop answer within one minute, and a forgotten item is gone from both.
  9. **Spotify and HomeHub through the laptop** (cfg, 9:16 PM). Voice commands said to Geeg on the
     N30 (in a call, through the power button or "Hey Geeg") run on the laptop's tools:
     - HomeHub status from hub.py;
     - Jellyfin search, "continue watching" and "what's new";
     - movie-play on the Apple TV (play, pause, resume, skip, volume);
     - spotify-play on the iPhone, plus "queue up" and "make a playlist" from the taste memory.

     Geeg also suggests from what these systems know, for accessibility. For example: "you stopped
     episode 4 of X, want me to resume it?", or "new album from an artist you play a lot". A
     suggestion is spoken only when it fits the moment, and cfg can turn suggestions off.

     Rules: HomeHub stays read-only, apart from play controls. Never delete a Jellyfin item. C:\Media
     is cfg's data. The Spotify account link needs cfg to sign in. Every command is written up in
     docs/COMMANDS.md first.

     Done when, by voice from the N30: "what's on the media server" answers, "play <movie>" starts on
     the Apple TV, "play <song>" plays, "queue up something like this" queues 10 with no repeats, and
     one fitting suggestion is offered and works.
  10. **Smallest first, checked, then escalate** (cfg, voice, 10:17 PM: how hard jobs are sent out, and
     how it should be).

     **How hard jobs go out today (code at PR 6):**
     - The N30 answers commands and quick questions itself, and hands writing and planning to the
       laptop.
     - On the laptop, the hub picks one of four routes. Most requests go "direct" to the brain: Opus
       when it's at the helm, else the 9B. Only small jobs on a given text go to one phone. The swarm
       is used only for multi-part research or comparisons, and only when at least 2 phones are free.
       With Opus at the helm, Auto keeps even a splittable job with Opus.
     - Inside a swarm job it already works well:
       - the plan runs on the biggest model;
       - parts go to the phone the learner picks (minimum model size per kind, scored by past results
         and speed, hot phones skipped);
       - another phone of the same size or bigger checks each part;
       - a failed part is redone elsewhere, then escalated to the biggest model, and a slow part moves
         after 150 s;
       - the merge runs on the biggest model.

     **What's missing:** single requests never try a smaller model first. Answers outside swarm jobs
     are never checked. There's no difficulty estimate. And the minimum sizes are fixed, so nothing
     moves work down to smaller models as they prove themselves.

     **How it should work:** one ladder, from N30 (E2B) to worker phone (2B/4B) to laptop 9B to Opus
     (while the plan has usage).
     - a. **Difficulty and start level.** Triage gives each request a kind and a difficulty (0–3). It
       starts at the lowest level whose recent pass rate for that kind is at least 85%, from the
       learner's records. Before there's enough data, the fixed minimum sizes decide.
     - a2. **cfg's pick (10:45 PM): fastest first while cfg waits.** See k, l and m below.
     - b. **Check before it counts.** Every non-trivial answer is checked on a different device,
       ideally a different model family. Cheap checks run first: code runs its tests, numbers go
       through the calculator, facts must match a fetched source, and formats must match their
       schema. Only then does a model judge give a pass or fail with a reason. Commands, the time and
       small talk skip the check.
     - c. **Escalate on failure.** First a redo on another device at the same level, then the next
       level up. Every pass and fail is recorded, so the start level for each kind moves down as
       small models prove themselves. That's how the most gets done locally.
     - d. **Hard jobs.** If a job splits, it goes to the swarm, whichever brain is at the helm: the
       chosen brain plans and merges, and the phones do the parts. If it doesn't split, it goes to the
       highest free local level. Opus takes it only if local fails, if cfg picks Opus, or when it's
       at the helm for chat.
     - e. **Time budget.** In a call, the N30 gives a fast honest answer or a filler. If a climb would
       take too long, Geeg says it's working on it and follows up when the checked answer is ready.
     - f. **Logged.** Each climb is one line in hub_log (level, device, checker, verdict, seconds) and
       shows on the Desktop page.
     - **Confirmed by cfg (voice, 10:48 PM): sub-items g to m, and the bar below, are written in and go
       to build.** Sources are in research/ROUTING_LADDER_RESEARCH.md.
     - **Measurements before relying on the ladder** (research section 7; none needs a download):
       - Laptop thread:
         - 1. laptop model slots (1, 2 or 4 at once; keep only if 1.3× or better);
         - 5. time guess within 30% on 24 of 30 benchmark tasks;
         - 6. signals (stop type, truncation, pace, n_probs) scored against the judge, kept only if
           they beat the word-list rule;
         - 9. split against single on the research and writing tasks.
       - Swarm thread:
         - 2. cache reuse of at least 80% when the kind is the same;
         - 3. warm-up with `n_predict: 0` during planning;
         - 4. slot-file save and restore on a OnePlus and a Moto;
         - 7. how often two phones that agree are both wrong;
         - 8. `--spec-type ngram-simple` on rewrites.
       - Order: fixes first, then 1, 2, 5, 9 (they set the ladder's numbers), then 3, 4, 6, 7, 8.
     - g. **When a job moves up, and when it counts as large** (cfg, voice, about 10:20 PM; research
       and sources in research/ROUTING_LADDER_RESEARCH.md). The signs, most trusted first:
       1. *It doesn't fit.* If the prompt had to be cut to fit a level's window (the phones hold
          2,048 or 4,096 tokens), that level is skipped.
       2. *It can't finish in time.* Predicted seconds = new prompt tokens divided by the device's
          reading speed, plus the kind's usual answer length divided by its writing speed, plus the
          check and room for one move up. Over the budget, the level is skipped. Today the guess is
          a fixed 300-token answer, which by the code and the measured speeds keeps every phone out
          of chat answers (34 s on the fastest phone against a 30 s limit; the hub log will
          confirm). The learner should keep each kind's real answer length and use that.
       3. *The server says so.* A direct answer that used its whole token cap, overflowed the
          window, loops, or runs far under the device's usual pace fails at once, with no judge.
          llama-server reports the first two (`stop_type`, `truncated`). Swarm parts already catch
          a used-up cap.
       4. *The checks say so* (item b). For short facts and numbers, two phones can also answer at
          the same time, and a difference moves the job up. All worker phones run Qwen models, so
          this catches slips, not mistakes they share.
       5. *The record says so* (item a), kept per prompt length as well as per kind. The learner
          already keeps it that way; the ladder doesn't read it yet.

       Not used: a model saying how sure it is. Token probabilities are logged first and trusted
       only if they turn out to predict fails here. They were weak for small models in two 2026
       studies.

       A job is **large for a level** when sign 1 or 2 holds there. It is a **large job** when the
       best single local model is predicted to need longer than the budget, the input is bigger
       than its window, or it has 3 or more parts that don't need each other. Only large jobs are
       considered for splitting. When a level is late, the next one starts beside it and the first
       checked answer wins.
     - h. **Splitting for speed.** Measured: the five phones allowed to work at once write about 35
       tokens a second together, and the laptop model alone about 38. A 3-part job took 99 s
       through the swarm and 9 s on the laptop model. So a split gains a bit under 2 times at
       most, and only on jobs of a few thousand tokens. This narrows item d: a job that could
       split still stays with one brain unless these hold.
       1. Split only when the laptop model alone is predicted to need more than about 40 s and the
          parts don't need each other.
       2. The brain keeps writing its own share. Each phone's part is sized to its speed (about 70
          to 140 tokens for a 20 s round).
       3. Parts are joined by code under the plan's headings. A model writes only a short opening.
       4. Try the laptop model's own parallel slots before the phones (to measure first).
       5. Code: signatures and tests first, one function per part, and the tests are the checker.
       6. Small jobs are never split. Their stages overlap instead: warm the model while cfg is
          still speaking, run tools that don't need each other at once, and speak the first
          sentence while the rest is written.
       7. The one-in-ten comparison with the laptop model alone records seconds as well as which
          answer is better, and a kind that is slower stops going to the swarm.
     - i. **Cache-level speed-ups.** A phone reads 20 to 32 tokens a second, so not re-reading is
       the cheapest speed there is.
       - Keep each phone on the kind of work it did last. Its fixed prompt text (about 150 tokens)
         then stays cached, which saves 5 to 8 s a part.
       - Log `tokens_cached` in hub_log, so a prompt that keeps being re-read shows up.
       - Warm the fixed text with an `n_predict: 0` request while the plan is being written.
       - Cap answer length per kind.
       - Set `--cache-ram` on the phones. The server's default keeps up to 8 GB of old prompts in
         memory.
     - j. **Ruled out** (measured or by arithmetic): one model spread over several devices; a phone
       drafting tokens for the laptop model; a second small model drafting on the same phone; a
       model rewriting the parts into one answer; fanning out anything the laptop model finishes
       in under about 40 s.

     **cfg's pick (Dec 15, 10:45 PM, on a card): fastest first while cfg is waiting.** The card's
     words: "The laptop model answers when it's free: about 5 to 20 s for 100 words. Phones take
     over when it's busy or off, and do checks, parts of big jobs and practice runs." So:
     - k. **While cfg is waiting** (a call or a chat), a request starts at the level that has
       earned its kind and is predicted to finish, checked, soonest. That is the laptop model when
       it's free. A phone goes first only when the laptop model is busy, hot, held or off, or when
       cfg picks a phone by name. Opus is still used only as item d says.
     - l. **Smallest first stays the rule when nobody is waiting:** queued, overnight and
       background jobs, and the parts of large jobs.
     - m. **Practice runs.** While the laptop model answers cfg, an idle phone answers the same
       request out of sight and the judge scores it. The phone's record for that kind grows
       (item a) and nobody waits. There is no practice run for a request that needs cfg's memory
       or files (phones never get those), or on a phone that is hot or low on battery.
     - The bar now counts background work and job parts only, not live answers (plan owner, 10:47 PM,
       following cfg's pick): jobs nobody is waiting on, plus practice runs. Live answers are judged
       by speed and checks.
     - The 5 to 20 s on the card, and the 30 to 55 s for a phone going first, are estimates from
       measured speeds, not timed runs. The benchmark's median time per kind will show the real
       figures.

     **Owners:**
     - laptop thread: the ladder and the checker for direct answers; items g, h, k, l and m, and
       the hub's side of i;
     - swarm thread: phones as checkers, with the cheap checks run in Termux; the phone server
       settings in i;
     - N30 thread: sends kind and difficulty with each hand-off, and shows "checked by …".

     **Done when** (on benchmark30 and the complexity ladder):
     - at least half of the background work, job parts and practice runs (not live answers) are solved
       on the phones;
     - the pass rate stays within 2 points of sending everything to the brain;
     - the checker catches at least 80% of seeded wrong answers, with no more than 10% false fails;
     - median time for each kind is reported.
     - the time guess is within 30% of the real time on at least 24 of the 30 tasks;
     - no kind keeps going to the swarm when the comparisons show it slower than the laptop model
       alone.
- **Done when:**
  - Triage picks the right route on at least 27 of the 30 tasks.
  - With Opus, at least 26 of 30 products pass their checks.
  - With the 9B alone, at least 20 of 30 pass (images excepted).
  - Every product is delivered whole, with no "here's an outline" half-answers.
  - The scores are saved, so later builds can't quietly get worse.
- **If it fails:** keep the last good build live, log which kind failed, and fix that kind first.
- **Hands to:** step 5. A first pass of step 5 can start once items 1–3 pass.

## Step 4: Workers finished (capable devices)
**cfg's definition:** workers are finished when they are optimized, have the proper models, the
experiments and research are complete, and each phone can code, reason and handle complex tasks.
- **Owner:** swarm thread ("Swarm Phone Development").
- **Starts from:** all 8 (P1–P8) are up and tuned, reached over USB (41ef8f0). Termux and the on-phone
  agent are rolling out (cfg said yes). Current picks: OnePlus 2B Q8_0, Moto 2B Q4_K_M, Pixel 4 4B
  IQ4_XS. Old phones run hot (85–100 °C).
- **Do:**
  1. **Optimize.** For each phone: threads, context, KV cache type, batch size, CPU governor and heat
     limits. Record the speed and temperature over 10 minutes, and keep the best settings in
     workers.json.
  2. **Model experiments.** For each phone class, test the candidate models from C:\Models\library
     (2B, 4B and a code-tuned small model, if there's one in the library) on the worker suite below.
     Pick by score per second while staying under the heat limit. **Show cfg the results on one card
     before any model swap.**
  3. **Capable device.** Termux with Python, git, Node and a test runner. The on-phone agent writes
     code, runs it and its tests, reads the errors and retries, all locally, and returns the files plus
     the test results.
  4. **Worker suite** (same on every phone): 5 coding tasks (write and pass the given tests in Termux),
     5 reasoning questions, and 1 multi-step task (plan, do, check).
  5. **Heat and battery guard.** Pause a phone's job at 85 °C CPU or 45 °C battery, and resume below
     70 °C or 40 °C. Set the charge limit to about 80% through root where the phone supports it, since
     they're always plugged in. Log any swollen or failing battery on the scorecard and stop that
     phone. Never run all 8 phones flat out at once in a hot room.
  6. **Work memory per phone** (cfg, 9:26 PM, part of v1). Each phone has a work-only memory: fixes,
     errors and how they were solved, code patterns, project notes, lessons, and research (sources,
     what was checked, findings). Nothing personal. It's checked before
     each coding job and saved after tests pass, and the laptop holds the combined copy and shares
     matching items across phones. Details are in MIND_THREE_DEVICES.md. Done when a fix one phone
     learned helps another phone pass the same kind of task, a research job reuses checked sources
     from earlier work, and the no-personal-items test passes.
  6b. **Teacher loop** (cfg, voice, 10:01 PM).
     - Work memory saves only verified items: a fix that passed its tests, a code pattern that passed,
       a source that was fetched and checked, a finding, an open question, and what didn't work. Each
       item has use and win counts, and pruning.
     - A teacher on the laptop distils lessons from failed jobs into work memory. The teacher is Claude
       through the laptop app's route, with a cap, and the local 9B as the fallback. Phones never call
       Claude.
     - Done when: the suite pass rate is reported with lessons and without, and with TEACHER=off and
       TEACHER=local, which shows the phones keep working and learning without Claude.
  7. cfg's extras (21:47Z): the Termux coding and research setup, worker logs with a scorecard, and the
     archive to D:\Geeg\archive.
- **Done when:**
  - 8 of 8 answer through the laptop queue.
  - Each phone's scorecard shows its tuned speed and temperature.
  - Each phone passes at least 3 of 5 coding tasks with its tests run on the phone, at least 3 of 5
    reasoning questions, and the multi-step task. (These bars are for small models, and the laptop
    checks their work.)
  - A hot phone is skipped.
  - No phone freezes over 3 reboots.
- **If it fails:** a phone that can't reach the bar takes only the kinds it passes (the scorecard
  decides), and the reason is reported.
- **Hands to:** step 5. It needs at least 4 workers passing.

## Step 5: Together test (the whole system)
**cfg's definition:** every device speaks its own language and is optimized. Moving cached data
between devices, over USB or wireless, through the N30, is seamless and thorough. Logic and
conversation are better than talking to the Claude or ChatGPT voice apps. Workflows and prompting are
pushed to always do their best, whatever the job. Complexity tests push the job output up, to keep
improving the system.
- **Owner:** this thread ("Bring Geeg together"), with the N30 thread doing the phone side and the
  laptop and swarm threads fixing what fails.
- **Starts from:** steps 1–4 done (a first pass can start after step 1 plus step 3 items 1–3).
- **Do:**
  1. **Own language.** Each device gets prompts in its model's own chat template and profile (from
     step 3). Between devices, one compact task format: JSON with the goal, the needed context by id,
     the schema and the checks. No device gets text it doesn't need.
  2. **Cached transfer.** Context is sent by content hash. A device that already holds it isn't sent it
     again. Each device keeps its prompt prefix fixed so its model cache is reused, and reports tokens
     reused against tokens read. Results stream back.
  3. **Seamless links.** USB first, Wi-Fi as backup. Unplug USB in the middle of a job and the job
     carries on over Wi-Fi with no lost or repeated part. Same in reverse.
  4. **Conversation bar.** 20 set conversations (small talk, planning, follow-ups, interruptions, "where
     were we", a correction mid-answer). cfg has each one with Geeg and with the Claude or ChatGPT
     voice app, then scores both blind on helpfulness, natural flow and getting it right.
  5. **Always its best.** Before answering, each answer gets a self-check (is it complete, does it
     answer what was asked, is anything made up). Hard jobs get a plan, and its steps are checked.
  6. **Complexity ladder.** Levels 1 to 5, from one fact up to a multi-day project with code, images
     and a report. Run the ladder after every big build, not on a schedule. Scores feed the learner,
     and a drop blocks the install.
  7. **The seven spoken requests** from before still run first, as the smoke test:
     - quick time,
     - timer,
     - a laptop plan with Opus,
     - the same plan with the 9B,
     - a swarm research job,
     - a risky text that asks first, answered no,
     - laptop unplugged.
- **Done when:**
  - The smoke test passes.
  - The USB and Wi-Fi switch loses nothing.
  - Cache reuse is above 80% of prompt tokens on repeat turns.
  - Geeg wins or ties at least 12 of the 20 conversations in cfg's scoring.
  - First spoken word is under 1.5 s on the laptop route and under 4 s on the phone alone.
  - The ladder reaches level 4 or higher, with the scores saved.
- **If it fails:** each failure goes to the step that owns it. Re-run only that part after the fix.
- **Hands to:** step 6.

## Step 6: One code line, Geeg v1
- **Owner:** this thread.
- **Starts from:** main holds only the first commit. Open PRs stack up as 1 (phone app) → 3 (folded
  into 1 by step 1) → 5 (swarm plan and tools) → 6 (laptop app).
- **Do:**
  1. Ask cfg with a decision card (merging into main needs cfg's yes).
  2. With the yes: merge PR 1 into main, then retarget PR 5 to main and merge it, then PR 6. Close PR 3
     as included.
  3. Run the tests once more on main, then tag "geeg-v1".
  4. Write the final test guide in the project files.
- **Done when:** main builds and passes, the tag exists, and every Geeg thread is resolved or has its
  next work listed here.

## Step 7: One mind across the three devices (cfg approved 9:17 PM: "Approve and build it")
- **Owner:** this thread coordinates. The N30 thread builds the phone side, the laptop thread the
  laptop side, and the swarm thread the job packets.
- **Starts from:** M3 memory, the M1 playbook and M4 cues are on the N30. M2 personality, M5 voice and
  all sharing aren't built. The full plan is in MIND_THREE_DEVICES.md.
- **Do:** memory sync (= step 3, item 8), then the shared playbook and profiles,
  then cues in hand-offs, then M2 with the laptop's reflection, then M5 voice.
- **Done when:** the checks in MIND_THREE_DEVICES.md "Done when" pass.
- **Hands to:** step 6 can tag v1 without it; it lands as v1.1 if it comes later.

## Usage limits (Opus, benchmarks and builds share cfg's plan)
- **Order of priority:** build and test work first, then Opus as Geeg's brain, then benchmarks.
- **Opus as the helm:** low effort for N30 hand-offs, medium for chat. Usage shows in the laptop app's
  Settings. When the plan's usage is close to its limit, or Opus errors, the 9B takes over on its own.
- **Benchmarks:** the 30-task set and the complexity ladder run on the 9B and the workers as often as
  needed, but on Opus only once per big build.
- **Laptop sessions:** short instructions and a few targeted runs. Re-run only the failing tests. Don't
  start a second session on the laptop while one is working.
- **If a session hits the limit:** the step's owner notes where it stopped in the live status, and the
  next session picks up from there. Nothing gets reinstalled twice.

## Waiting on cfg, and how to answer
cfg can answer any of these by saying it in the main Geeg chat or on a call (for example: "yes to the
image model"). Geeg passes it to the right thread. Where a card shows up in a thread, tapping it works
too.
| What | Why it needs cfg | Blocks |
|---|---|---|
| New voice model (step 7, M5) | It's a model swap | Step 7, last part |
| Worker model swaps | Model swaps need a yes. One card comes from the swarm thread with the test results. | Step 4, item 2 |
| Spotify account link | Signing in to cfg's account. Since Feb 2026, Spotify's developer access needs Premium | Step 3, item 9: "queue up" and playlists |
| 20 scored conversations | Only cfg can judge them | Step 5, item 4 |
| Merge into main and tag Geeg v1 | Changes the main code line | Step 6 |

## Rules that still hold
- Free local models by default. Opus is the one testing exception while cfg's plan has usage.
- A model swap needs a yes. Sends, payments and deletes need a yes.
- Only the N30 thread uses the N30. The laptop and swarm threads never touch it.
- Scheduled tasks are paused on purpose, so nothing here relies on them.
- New work is added here as a step, never started on the side.

## After v1: what to improve next (free only)
cfg asked for this research on Dec 15 at 9:25 PM, set one rule at 9:34 PM (**"Must be free."**) and
added at 9:40 PM: commands that chain, memory of what worked, more commands, and the logic for each.

Ranked by value to cfg: what changes daily hands-free use most comes first, and among equals the
smaller build. Every item uses free software, a free model file or a free plan. Nothing here starts
before Geeg v1 is tagged, unless cfg moves it up. An item that starts becomes a numbered step above,
with an owner.

- **The logic for every voice command, today's and 31 new ones:** [VOICE_COMMANDS_LOGIC.md](VOICE_COMMANDS_LOGIC.md)
- **Sources, what was rejected, and what was left out:** [research/AFTER_V1_RESEARCH.md](research/AFTER_V1_RESEARCH.md)

| # | What | What cfg gets | Cost | Needs from cfg |
|---|---|---|---|---|
| 1 | **Commands that chain, follow up and remember what worked** | "Dim the screen and set a 7 AM alarm" in one sentence. "Do that again", "undo that", "never mind". A shortcut once the same request has worked three times, and routines Geeg offers when it sees the same steps on three days. | Free, code only. Small to medium, in steps (logic file, 4.7). It connects the learning log that is written and unused. | Nothing to start. A yes or no when Geeg offers a routine. |
| 2 | **Geeg speaks first** | A reminder at a clock time, the morning briefing at a set time, a heads-up before a Pokémon GO event and when a laptop job is ready. | Free, code only. Medium. | Quiet hours and a briefing time. |
| 3 | **Messages read out as they arrive** | New messages read aloud with earbuds in, "what did I miss", "reply to Alex saying …". | Free, code only. Medium. It is roadmap phase 14, built with one rule: message text can never start an action. | Which apps and people are read aloud, and what is never read. |
| 4 | **Natural turn-taking in calls** | Geeg stops cutting in at a pause, and answers sooner after a finished sentence. | Free: one 8 MB model file (Smart Turn). Small to medium. Kept only if cut-offs drop on recordings of cfg. | A yes to the model file, and a few test calls. |
| 5 | **Smart Geeg away from home** | The laptop's brain answers anywhere, not only on home Wi-Fi. | Free: WireGuard, or Tailscale's free personal plan. Small. | A yes to change "home network only", and the pick. Tailscale needs one free sign-in. |
| 6 | **Open-ended asks: a model plans, the phone acts** | "Plan my Saturday": a model writes the plan, code checks it, the N30 runs each step, and every yes stays on the phone. A plan that worked is kept for next time. | Free, code only. Medium to large. Needs item 1 first, and uses the ladder in step 3, item 10. | Nothing. Geeg reads a new plan out once and asks. |
| 7 | **Memory that finds by meaning, plus old chats** | "What did I decide about …" across Geeg's memory and old Claude and ChatGPT chats, without the exact words. | Free: one model file of about 200 MB, on the laptop first. Medium. Roadmap phase 7. | The chat exports, downloaded by hand. A yes to the model file. |
| 8 | **Hearing that knows cfg's words and voice** | Names and app names heard right. The TV and other voices ignored in a call. | Free. Medium to large. It extends step 7's voice work with key terms and a voice filter. | Call audio kept with cfg's OK (1 to 2 hours), a short voice sample, and a yes to each model. |
| 9 | **Safety set** | A private mode, a filter before anything leaves home, a second encrypted backup, and model-written code tried on a worker phone first. | Free. Small to medium. | A backup password to keep, and the words that never leave home. |
| 10 | **Mail by voice** | "Any mail from …", summaries, and drafts that always ask before sending. | Free. Medium. Roadmap phase 8. Google's newer "Personal" app type should end the weekly sign-in (to confirm when built). | One Google sign-in, set up once. |
| 11 | **Geeg tunes itself overnight** | Prompts and routing improved against the benchmark at night, and real requests replayed as tests. | Free. Large, and the gain is not proven. The laptop has to rest between runs. | The laptop left on at night. |
| 12 | **Offline encyclopedia** | Facts looked up with no internet. | Free. Small. A download of about 57 GB, or about 7 GB for introductions only. | A yes to the download. |
| 13 | **Photo descriptions** | "What's in this photo." | Free model file, not picked yet. Medium. | A yes to a vision model. |
| 14 | **Outside tools the standard way** | A new service plugs in without new code for each one. | Free. Medium to large. | A service worth attaching. |
| 15 | **Workers take the night shift** | The eight phones build the meaning index, run the app's tests and try code overnight. | Free. Medium. | Nothing. |
| 16 | **Geeg on other screens** | Geeg on the iPhone's home screen, and voice at the desk. | Free. Small to medium. Voice on the iPhone needs item 5. | Add the page to the iPhone once. |
| 17 | **Phone speed and model watch** | Surer tool calls, and a test of each promising new model. | Free. Small each. | A yes per model swap. |
| 18 | **Desktop polish** | A side panel for long code and documents, a light theme. | Free. Small. | Nothing. |

**Left out because it costs money:** more laptop memory (about $210), fans, a powered USB hub and
replacement batteries for the worker phones, paid model plans and paid Tailscale.

**Heads-up for step 3, item 9:** since February 2026 Spotify's developer access needs a Spotify
Premium account. "Queue up" and playlists are free only if cfg already has Premium.

**How "smarter" gets measured:** a chain ladder beside step 5's complexity ladder. Ten spoken requests
at each rung: one step, two steps, three steps with a condition, a follow-up, and an open-ended ask.
The score is how many are done right the first time.

**Found while checking today's commands** (logic file, Part 3; read from the code, none tried live).
Whether these go before v1 is the plan owner's call:
- "Go back" plays the previous song and never presses the screen's back button.
- "Reply to Alex saying sounds good" sends the words "to Alex saying sounds good" to whoever wrote
  last, after the yes.
- For a call, text, reply or forget, the read-back comes before the look-up, so the yes covers cfg's
  words and not the person Geeg picks.
- A routine drops every step after one that needs a yes.
- "When I'm home" is true on any Wi-Fi.
- "I'm home" and "I'm leaving" are on the cheat sheet, and no such routines exist.

## Live status (updated by "Bring Geeg together")
| Step | Owner | Status | Updated |
|---|---|---|---|
| 1 One N30 app | N30 thread | 7275984 on the N30 (445 tests), backup + restore test OK. 5a Moonshine stays. 5b wake word: cfg chose "leave it off" (06:37Z); moved to after v1; long-press power opens Geeg. 5c pass. 5d unit tests only. 5e notification listener being fixed. 5f pass | 06:38Z |
| 1b Safety pieces | N30 thread | Passed: Diagnostics tab live, tool calls 0.1–0.8 s (weather ~5 s on a retry), none over 8 s | 06:21Z |
| 1c Command fixes | N30 thread | All 7 confirmed real and coded at 8ecd953; laptop building, testing, installing, live-checking 1–3 with "no" | 06:30Z |
| 2 Phone fast alone | N30 thread | Passed: 2.9–3.3 s per answer with the laptop away, no window jump. Left: first answer after app start is cold (~60 s) | 06:21Z |
| 3 Laptop app finished | Laptop thread | Pass live: items 1, 3, 4, 5 (DreamShaper 8 LCM, ~22 s warm), 6, 8. Item 2 waits on a full swarm re-check. Item 9: read-only media passes, Spotify queue/playlists not built. 558d691 installed (ladder, memory in hand-offs, nightly reflection), live checks running. Research found 5 ladder fixes (sent). Laptop cuts out under long load, so one heavy job at a time | 06:46Z |
| 4 Workers finished | Swarm thread | 8/8 answered via the laptop queue (c7f4bd4). P8 back on light duty (cfg's battery rule; auto-stop if it warms). P2 rejoins past 35% charge. Worker suite running, then work memory | 05:54Z |
| 5 Together test | This thread | Workers ready. First pass waits on step 1 live checks and step 3 items 1–3 live check | 05:29Z |
| 7 One mind, three devices | All three threads | 7.1 phone side passed (52 items, save/forget 2 s, laptop→phone 5 s); laptop answers don't use synced facts yet. 7.2 playbook installed. Next 7.3 cues, 7.4 M2, 7.5 M5 | 06:21Z |
| 6 One code line, Geeg v1 | This thread | Waits on 5 and cfg's yes | 04:55Z |
