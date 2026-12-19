# Geegee: where everything is

One page for finding things. What Geegee does and why is in [COMMANDS.md](COMMANDS.md) sections 21
to 23; its place in the plan is [FINISH_PLAN.md](FINISH_PLAN.md) steps 1d and 1e.

Geegee is package `app.geegee` on the N30. It installs beside Geeg (`app.geeg`) and never over it.

## Geegee 1.0 (Dec 19, 2026)

cfg, Dec 18: "Let's get 1.0 done with all the changes YOU deem necessary and then push." The version shows
at the foot of Geegee's menu; the commit is tagged `geegee-v1.0.0`; the built app is kept on the laptop
at `C:\Geeg\geegee\releases`.

What 1.0 is:
- **The conductor:** one full-screen thread, calls on the same screen, larger jobs with their progress
  and their whole result in the thread (COMMANDS.md section 21).
- **It does things:** any app, music and YouTube from ordinary speech; research on the phone with
  sources and a page to open; tasks inside another app; "open it", and "buy it" only after a yes
  (section 22).
- **Its brain can be swapped** by a tap or a sentence: the model services that are still free, DeepSeek
  and Claude with a key, and cfg's own Claude plan through Claude Code on the laptop.
- **What it will not do:** send anything personal to a model service; read anything inside the home
  network for a job; pay, send or delete without a yes.

What went in last, for 1.0:
- Times and lengths said in words set alarms and timers: "wake me up at seven tomorrow morning", "set an
  alarm for quarter past eight", "a timer for half an hour" (section 23).
- Research reads the public web only: an address inside the home network is never fetched.
- The link to the Claude plan follows the laptop when the router gives it another address.
- The thread no longer shows through the header behind the status line.

How it was checked (Dec 18 and 19):
- 908 unit tests pass and lint has no errors; the laptop service has 27 tests of its own. Four more tests
  ask real services and only run when asked: from the laptop, the guarded page fetcher read real pages and
  search results, and the app's own client got answers from the Claude plan.
- On the N30, typed and silent, the phone untouched and under the laptop's lock: the version in the menu;
  the Claude plan over Wi-Fi under its one name (2.0 s); a sum; a research job on the free service (60 s,
  five sources); earlier that night two research jobs and a task inside Chrome on the plan.
- On the N30, spoken without the microphone and with the volume turned down (`tools\n30-calltest.ps1`, sets
  conductor and agent, 24 requests): opening YouTube, Settings, email and Discord, playing music and a
  YouTube video, a web search and plain questions were answered rightly. What missed: the test voice was
  misheard four times ("hot" as "heart", "for me" as "from me", "play" as "place", "Chrome and" as "and
  crumbs"); one question's turn was taken by a finished job reporting back; the phone's own model did not
  connect "that planet" to Jupiter three turns earlier; and three expected wordings in the lists were out of
  date. None of it is new in 1.0.
- Not checked: alarms and timers on the phone itself (a test alarm would have rung in the night; the rule
  and the tool call are unit-tested), anything said by cfg himself, the plan stepping back at 85% for real.

What it does not have yet:
- No free service that needs a key has answered on the phone: cfg has pasted no key (Menu > Brain).
- Away from home the Claude plan cannot be reached; the free services answer.
- Laptop hand-off and the wake word are off; opening the app starts the call.
- An alarm for a day that is not the next one ("on Friday") sets nothing rather than the wrong day.

## On the laptop

| Where | What is there |
|---|---|
| `C:\Projects\Geeg-geegee` | The code. A git worktree of `C:\Projects\Geeg`, branch `geegee/dot-conductor`, pushed to GitHub with 1.0 (not merged into main). |
| `app\src\main\java\app\geeg\dot` | The conductor: its rules, laptop jobs, phone jobs, what it says. |
| `app\src\main\java\app\geeg\agent` | What it does: apps, music, YouTube, research, tasks inside apps, and the brain (model services, the link to the laptop). |
| `app\src\main\java\app\geeg\ui\dot` | Its screens: the thread, Activity, the menu, the Brain pages. |
| `app\src\geegee` | What makes a build Geegee: name, icon, which addresses it may reach in plain HTTP. |
| `app\src\test\java\app\geeg\{dot,agent,ui\dot}` | Its tests. |
| `laptop\geegee` | The laptop service that asks Claude Code on cfg's Claude plan, and its tests. |
| `tools\geegee-build.ps1` | Tests, build and lint under the laptop's one-job lock. |
| `tools\geegee-backup.ps1` | Copies Geegee's own data off the phone before an install (not the 3.9 GB of model and speech files). |
| `tools\geegee-install.ps1` | Puts the build on the N30 and sets it up. |
| `tools\geegee-claude-link.ps1` | Installs and starts the Claude plan service and links the phone to it. |
| `tools\n30-calltest.ps1`, `tools\n30-ui.py` | Spoken checks without the microphone; taps, typing and pictures on the phone. |
| `D:\Geeg\geegee-build` | Build output. `app_build`, `llama_build` and `llama__cxx` are where the worktree's build folders point: leave them. `probe` is scratch: pictures from phone checks, what the model services answered. |
| `C:\Geeg\geegee\releases` | The built app of each release (`Geegee-1.0.0.apk` and its checksum). |
| `D:\Geeg\backups\n30\geegee_*` | Copies of Geegee's own data, one per install that asked for one. |
| `C:\Geeg\geegee` | The Claude plan service as it runs: `service\claude_plan.py` (the installed copy), `claude-plan.json` (its token and settings; never print it), `claude-plan.log` (times and counts, no text), `claude-plan.pid`. |
| Startup folder, `Geegee Claude plan.lnk` | Starts that service hidden at logon. |
| `%TEMP%\geegee-heavy` | Build logs and the lock wrapper's journal. Safe to empty. |
| `D:\Geeg\calltest\geegee*`, `agent*` | What came back from spoken checks. |
| `D:\Geeg\archive\n30-storage-root-20261218` | Test leftovers taken off the phone's storage root on Dec 18. |

## On the N30

| Where | What is there |
|---|---|
| `/data/data/app.geegee/files` | Geegee's own data: the thread (`conversation.jsonl`), jobs (`dot_jobs.json`), settings (`datastore`), the tool log, and the speech models that ship with the app (`models`, 0.3 GB). |
| `/data/data/app.geegee/shared_prefs` | Keys and links, encrypted; cfg's pick of a brain. |
| `/sdcard/Android/data/app.geegee/files/models` | The phone's own model (3.3 GB). |
| `/sdcard/Android/data/app.geegee/files/call` | Hearing and voice files (0.6 GB). |
| `/sdcard/Android/data/app.geeg` | Geeg's own copies of the same, and its other models. Not Geegee's: leave them to the N30 thread. |

Geegee keeps nothing in the phone's shared folders (Download, Pictures, the storage root). A link
file from the laptop (`files/laptop_link.json`, `files/claude_plan_link.json`) is saved encrypted and
deleted the first time the app sees it.

## The usual steps

```powershell
# tests, build, lint (waits for the laptop's lock)
C:\Projects\Geeg-geegee\tools\geegee-build.ps1 -What 'Geegee: tests, build and lint'

# a copy of its own data first, then onto the phone (an update keeps the files and the link)
C:\Projects\Geeg-geegee\tools\geegee-backup.ps1 -Target v1.0.0
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\Geeg-geegee\tools\geegee-install.ps1 -SkipFiles -SkipLink -NoStart

# the Claude plan service: how it is, set up or link again, take out
C:\Projects\Geeg-geegee\tools\geegee-claude-link.ps1 -Status
C:\Projects\Geeg-geegee\tools\geegee-claude-link.ps1
C:\Projects\Geeg-geegee\tools\geegee-claude-link.ps1 -Remove
```

Before driving the phone's screen, look at what is in front and take the laptop's lock: the phone is
shared with cfg and with other threads.
