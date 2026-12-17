# How to teach Geeg while you test

*Dec 17 2026, for Geeg 0.5 on the N30. Short version: teach in the words you'll use again, one thing per lesson, then check it in a new chat.*

## How Geeg learns

Geeg doesn't retrain itself. Everything it learns is a short memory item on the N30, which is the master copy. When you ask something, Geeg looks up the **3 items whose key words best match your message** and puts them in front of the model. A few short facts about you also come along every time.

There are three ways an item gets in:

| Way | What you do | What it becomes |
|---|---|---|
| **Say it** | "remember that the test locker is number 12" | Your own item. Geeg picks the kind (fact, preference, note…) |
| **Teach Geeg** | Memory → **Teach Geeg**, type it, pick the kind (e.g. **Lessons**, **Preferences**) | Your own item, the kind you picked |
| **Correct it** | Right after a wrong answer, start with "no,", "wrong", "I said…", "I meant…" or "that's not what I asked" | A lesson Geeg wrote itself ("cfg corrected X with Y") |

Your own items are always trusted first and are never thrown away by Geeg. Lessons Geeg wrote itself count for less. Any it never uses get dropped after 30 days, and repeats are merged once a day.

## What makes a good lesson

- **Use the words you'll actually say next time.** Matching is by key words, so "When I say *brief me*, run the good morning routine" works. "Morning summaries should be comprehensive" won't be found when you say "brief me".
- **One thing per lesson, under about 120 characters.** Only the first 120 characters reach the model.
- **Say what to do, not just what went wrong.** "Answer 'what's the time' with the time only, no date" beats "too wordy".
- **Changing your mind is fine.** Teach the new version. When two items say different things, the newest wins.
- **Made-up test words only while testing:** Testy Tester, Sam Sample, test shelves. Geeg refuses to keep PINs, passwords or codes.

Bad lessons: long pasted instructions ("after every task do…"), vague taste ("be smarter"), and several rules in one item. Geeg stores them, but they either never match or the model starts treating them as orders.

## Teach, mark a fail, or both?

| What happened | Do this |
|---|---|
| Geeg didn't know something about you or your stuff | **Teach** it (say it or use Teach Geeg) |
| Geeg knew the right thing but said it badly (too long, wrong tone) | **Teach** a style lesson, *and* mark `odd` in the Test agent |
| A command or tool did the wrong thing, or nothing (wrong song, timer not set, wrong app) | **Mark `fail`**. That's a code or routing bug. A lesson can't fix it, and the phone thread can |
| Anything risky (it sent, called or deleted without asking) | **Mark `fail`** right away and stop that section |
| You're not sure | Mark `odd` with a note. It gets looked at either way |

A lesson fixes your phone now. A `fail` gets the cause fixed in the build, plus a test so it stays fixed. Do both when both apply.

## Where lessons go

- **N30:** the master copy.
- **Laptop:** gets a copy only when **Share memory with the laptop** is on. Lessons, docs, scripts and notes are copied over without asking. Something you type as "remember that…" on the laptop reaches the phone within about a minute.
- **Worker phones and free cloud models:** never get your items. Workers run with a neutral setup on made-up test data.

## Check that it took

1. Open **Memory** and look under the kind you picked (e.g. **Lessons**). Your item should be there, word for word.
2. Start a **new chat** so the old conversation can't help. Ask the same thing again, in the same words.
3. Pass: Geeg follows it. Not followed: try rewording the lesson with your exact phrase in it. If it still doesn't work, mark `fail` with a note like "taught X, still does Y".
4. To undo it, say "forget …" (Geeg reads it back first), or open the item and tap **Forget this**. In 0.5 that deletes the item and hides the matching chat lines. Switching an item off instead of deleting it comes in a later build.

---
Back to the test guide: [TEST_GUIDE_step10_live.md](TEST_GUIDE_step10_live.md) (section 5).
