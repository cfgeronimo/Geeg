# Geegee: where everything is

One page for finding things. What Geegee does and why is in [COMMANDS.md](COMMANDS.md) sections 21
and 22; its place in the plan is [FINISH_PLAN.md](FINISH_PLAN.md) steps 1d and 1e.

Geegee is package `app.geegee` on the N30. It installs beside Geeg (`app.geeg`) and never over it.

## On the laptop

| Where | What is there |
|---|---|
| `C:\Projects\Geeg-geegee` | The code. A git worktree of `C:\Projects\Geeg`, branch `geegee/dot-conductor`. Local commits only. |
| `app\src\main\java\app\geeg\dot` | The conductor: its rules, laptop jobs, phone jobs, what it says. |
| `app\src\main\java\app\geeg\agent` | What it does: apps, music, YouTube, research, tasks inside apps, and the brain (model services, the link to the laptop). |
| `app\src\main\java\app\geeg\ui\dot` | Its screens: the thread, Activity, the menu, the Brain pages. |
| `app\src\geegee` | What makes a build Geegee: name, icon, which addresses it may reach in plain HTTP. |
| `app\src\test\java\app\geeg\{dot,agent,ui\dot}` | Its tests. |
| `laptop\geegee` | The laptop service that asks Claude Code on cfg's Claude plan, and its tests. |
| `tools\geegee-build.ps1` | Tests, build and lint under the laptop's one-job lock. |
| `tools\geegee-install.ps1` | Puts the build on the N30 and sets it up. |
| `tools\geegee-claude-link.ps1` | Installs and starts the Claude plan service and links the phone to it. |
| `tools\n30-calltest.ps1`, `tools\n30-ui.py` | Spoken checks without the microphone; taps, typing and pictures on the phone. |
| `D:\Geeg\geegee-build` | Build output. `app_build`, `llama_build` and `llama__cxx` are where the worktree's build folders point: leave them. `probe` is scratch: pictures from phone checks, what the model services answered. |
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

# onto the phone (an update keeps the files and the link)
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\Geeg-geegee\tools\geegee-install.ps1 -SkipFiles -SkipLink -NoStart

# the Claude plan service: how it is, set up or link again, take out
C:\Projects\Geeg-geegee\tools\geegee-claude-link.ps1 -Status
C:\Projects\Geeg-geegee\tools\geegee-claude-link.ps1
C:\Projects\Geeg-geegee\tools\geegee-claude-link.ps1 -Remove
```

Before driving the phone's screen, look at what is in front and take the laptop's lock: the phone is
shared with cfg and with other threads.
