# Geeg voice commands: cheat sheet

What to say to Geeg on the N30, in a call or typed in chat. Taken from the rule table in the app
(`app/src/main/java/app/geeg/tools/ToolRules.kt`) and the mind commands, as of 2026-12-16 (branch
`claude/project-thread-3jzinm`). "Hey Geeg," in front and "please" at the end are fine.

Status marks:
- **Checked** = tried live on the N30 and it worked.
- **Built** = in the app with passing automated tests, not yet tried live by hand.
- **Tonight** = installed or installing on Dec 15–16, live check still running.
- **Coming** = not built yet.

Anything that calls, texts, replies to a person, deletes or taps something risky is read back first:
say **"yes"** to go ahead or **"no"** to cancel. The question lapses after 60 seconds.

## Start and stop talking to Geeg
| To do this | Say or do | Also works | Status |
|---|---|---|---|
| Start a call | Open Geeg, tap the call button | | Checked |
| Start hands-free | "Hey Geeg" | | Off (cfg's choice, Dec 16): the small wake model doesn't hear "Geeg" in cfg's voice. Use the power button. |
| Start from anywhere | Long-press the power button | The assist gesture | Checked (Geeg is the phone's assistant app) |
| End the call | "Bye" | "Goodbye", "talk to you later" | Checked |
| Pause listening | Tap Pause on the call screen | | Built |
| Stop an answer | Tap Stop, then Continue or Try again | | Checked |

To switch the power button back to Google Assistant: Android Settings → Apps → Default apps →
Digital assistant app → Google. (From the laptop: `adb shell cmd role add-role-holder
android.app.role.ASSISTANT com.google.android.googlequicksearchbox 0`.)

## Time, timers, alarms
| To do this | Say | Also works | Status |
|---|---|---|---|
| Time | "What time is it" | "What time is it in Tokyo" | Built |
| Date | "What day is it" | "What's the date" | Built |
| Countdown | "How many days until Christmas" | | Built |
| Timer | "Set a timer for 10 minutes" | "10 minute timer", "…called pasta" | Checked |
| Alarm | "Set an alarm for 7 am" | "Wake me up at 6:30" | Built |
| See alarms | "Show my alarms" | | Built |

## Maths and units
| To do this | Say | Also works | Status |
|---|---|---|---|
| Work something out | "What's 15 percent of 80" | "12 times 4.5", "what is 52 divided by 7" | Checked |
| Convert | "Convert 5 miles to km" | "70 f in c" | Built |

## Music (Spotify on the phone)
| To do this | Say | Also works | Status |
|---|---|---|---|
| Play something | "Play Hey Jude" | "Play Redbone on Spotify" | Checked |
| Pause / resume | "Pause" / "Resume" | "Stop the music", "Continue" | Built |
| Next / previous | "Skip" / "Previous" | "Next song", "Go back a song" | Built |
| What's on | "What's playing" | "What's this song" | Built |
| Queue or playlist from your taste | "Queue up something like this" | "Make a playlist for the gym" | Coming (needs your Spotify sign-in) |

## Movies, shows and the media server (through the laptop)
| To do this | Say | Also works | Status |
|---|---|---|---|
| Is it up | "Is the media server up" | | Checked |
| Pick up where you left off | "What was I watching" | | Checked |
| Play on the Apple TV | "Play the movie Alien" | "Play the next episode" | Tonight (needs the laptop on) |
| Control it | "Pause the movie" | "Resume the movie", "Skip ahead", "Go back a bit" | Tonight |

Without the laptop, Geeg says it can't play movies yet and points you to Moonfin.

## Phone settings and apps
| To do this | Say | Also works | Status |
|---|---|---|---|
| Wi-Fi, Bluetooth, flashlight, do not disturb, airplane mode | "Turn on Wi-Fi" | "Flashlight off", "Turn off Bluetooth" | Checked (Wi-Fi) |
| Brightness / volume | "Set brightness to 20 percent" | "Volume up", "Mute" | Checked |
| Open or close an app | "Open Spotify" | "Launch Maps", "Close Chrome" | Built |
| Battery, storage, connection | "Battery" | "How much storage left", "Am I online" | Built |

## People and messages (always read back first)
| To do this | Say | Also works | Status |
|---|---|---|---|
| Call | "Call Mom" | "Ring Alex" | Built |
| Text | "Text Alex saying I'm on my way" | "Message Sam that dinner is at 7" | Built |
| Notifications | "Read my notifications" | "Clear my notifications" | Built |
| Reply to the last one | "Reply saying sounds good" | | Built |
| Reply to a person | "Reply to Alex saying sounds good" | "Reply to Alex with on my way" | Tonight |

## Notes and Geeg's memory
| To do this | Say | Also works | Status |
|---|---|---|---|
| Save something | "Remember that the garage code is on the fridge" | "Write a note that the beach day is Saturday" | Checked |
| Find it | "What did I tell you about the garage" | "Find my notes about the beach" | Checked |
| Date sums | "What day is 45 days from now" | "What's the date 2 weeks before Christmas", "What day of the week is March 3" | Coded |
| Count letters or words | "How many r's are in strawberry" | "How many words in …" | Coded |
| Have Geeg look harder | "Look further" | "Dig deeper", "Are you sure?" (right after a memory answer) | Coded |
| Forget it | "Forget about the garage code" | | Built |
| See or edit everything | ⋮ menu, then Memory (edit, teach, forget, tool log, diagnostics) | | Checked |
| Remind you later | "Remind me to take out the trash when I'm home" | "Next time we talk, remind me to order the brackets" | Checked |
| What Geeg knows | "What do you know about me" | "Show my preferences", "List my lessons" | Built |
| Who Geeg is | "Who are you" | | Checked |
| See how Geeg is doing | Tap ⋮ → Memory → Diagnostics | Model, last answer, laptop link, memory, last backup, storage, RAM, tool runs | Checked |

## Projects and routines
| To do this | Say | Also works | Status |
|---|---|---|---|
| Start a project | "Start a project called Garage shelves" | | Checked |
| Add to it | "Add a task: buy brackets" | "We decided to use pine" | Checked |
| Pick it up again | "Where were we" | "What's left on Garage shelves" | Checked |
| Its files | "Show the files for Garage shelves" | ⋮ menu, then Projects | Checked |
| Save a routine | "Save that as a routine called movie night" | | Checked |
| Run a routine | "Good morning" | "Good night", "Run my movie night routine" | Built |
| Your own routine | Do the steps, then "Save that as a routine called I'm home" | then just say "I'm home" | Built |
| Morning briefing | "Brief me" | "Morning briefing" | Built |

## Look things up
| To do this | Say | Also works | Status |
|---|---|---|---|
| Weather | "What's the weather" | "Weather tomorrow in Seattle", "Will it rain tomorrow" | Checked |
| Calendar | "What's on my calendar today" | "What do I have tomorrow" | Built |
| Web search | "Look up best NAS for media" | "Search for …", "Google …" | Built |
| Pokémon GO events | "Pokémon GO events" | "Any pogo events today" | Built |
| Translate | "How do you say thank you in Spanish" | "Translate good morning to Japanese" | Built |
| Directions | "Take me to the airport" | "Directions to Costco by bike", "Where am I" | Built |

## Files, photos, the screen
| To do this | Say | Also works | Status |
|---|---|---|---|
| Find or open a file | "Find the file called lease" | "Open the document named lease" | Built |
| Read a photo | "Read my last screenshot" | "What does the latest photo say" | Built |
| Read the screen | "Read my screen" | "What's on the screen" | Built |
| What can be tapped | "What can I tap" | "List the buttons" | Built (works over another app, in a call; needs a live call to check) |
| Tap, type, scroll | "Tap Settings" | "Type hello into the search box", "Scroll down", "Go back", "Home screen" | Built (needs a live call to check) |
| Run a Termux script | "Run my backup script" | | Built |
| Clipboard | "Read my clipboard" | "Copy call the plumber" | Built |

## Thinking, writing, planning (longer answers)
Just ask in your own words. Quick questions are answered on the phone. Writing, planning, code and
long reading go to the laptop when it's reachable, and the phone answers alone when it isn't.
| To do this | Say | Status |
|---|---|---|
| Plan | "Write a short plan for a beach day" | Checked |
| Explain | "Why is the sky blue" | Checked |
| Draft | "Draft a reply to my landlord about the heating" | Built |

## Coming
- Pictures made on the laptop ("make me an image of …").
- Big jobs split across the worker phones.
- Spotify queue and playlists from your taste (needs your Spotify sign-in).
- Notifications read out as they arrive, with hands-free replies.
