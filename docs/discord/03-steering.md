# 🧭 Steering from Discord
Everything happens in <#steer>. Only cfg's own Discord account is obeyed; everyone else is ignored.

## 💬 Commands
- **Just type** · a question for Geeg itself. It routes it like a hand-off from the N30 (laptop model, the swarm, or a tool) and the answer comes back as a card.
- `ask P3 write a haiku about rain` · a new task for one device (`L1` the laptop model, `P1`–`P8` the worker phones)
- `steer L1 make it shorter` · a note to the answer that device is writing **right now**, like a note to Claude mid-answer. It rewrites with your change.
- `stop P5` · stop the test run on P5 after the case it is on
- `hold P8` / `free P8` · keep a device out of new work, or let it back in
- `status` · the device board now
- `help` · this list

## 🛑 Things that ask first
A command that would **call, text, message, email, send, delete, remove, pay, buy, order, transfer or install** gets a code:
> 🛑 This asks for an action… Reply `confirm 4821` within 60 s to go ahead.

The code lapses after **60 seconds**, the same rule as the N30's confirm. If Geeg itself wants a yes for a request, it asks the same way.

## 🚫 What can't be steered here
- **The N30.** It is cfg's live phone and never a test device. Ask `geeg` instead.
- **Personal text to a worker phone.** It is refused and stays on the laptop; send it to `L1` or just ask Geeg.

**The nonstop test loop**
`loop play` · `loop pause` · `loop stop` · `loop status` run, pause or stop the loop, or ask where it is.
`yes <id>` / `no <id>` answer an item the loop holds for your yes. Its reports arrive in batch-reports and dev-log.
