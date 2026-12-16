# Memory sync: N30 (master) to the laptop (read copy)

Finish plan step 3 item 8 and step 7.1. The N30's `geeg_memory.db` is the only writer. The laptop's `mind.db`
keeps a copy for its answers, and sends its own learnings back only as suggestions. Version 1 of the wire format.

## Who calls whom
The phone calls the laptop, on the routes it already uses for hand-offs (Wi-Fi URL or `http://127.0.0.1:8770`
over adb reverse), with the same phone token: `Authorization: Bearer <token>`. The laptop never calls the phone.

## The phone keeps a change log
Every add, edit and forget appends one row to a log on the phone: `seq` (integer, only ever goes up), the item's
phone `id`, its `v` (version, starts at 1, +1 on every edit), and the op. The phone remembers the last `seq` the
laptop acknowledged.

## POST /mind/sync
Sent within 2 seconds of any memory change (changes inside that window go together), on every reconnect, and at
least every 15 minutes with an empty `changes` list to collect suggestions.

```json
{
  "format": 1,
  "device": "n30",
  "since": 41,
  "full": false,
  "changes": [
    {"seq": 42, "op": "put", "id": "17", "v": 3, "category": "PREF", "text": "Prefers metric units",
     "source": "cfg", "pinned": false, "created": 1797400000, "updated": 1797403600},
    {"seq": 43, "op": "forget", "id": "9", "v": 2}
  ],
  "handled": [{"sid": 5, "accepted": true, "id": "52"}, {"sid": 6, "accepted": false}]
}
```

- `since`: the last seq the laptop acknowledged, as the phone knows it. `changes` holds every seq after it, in order.
  At most 200 changes per call; send the rest in the next call.
- `op: "put"`: add or replace the item with this `id`. The laptop keeps it only if `v` is higher than what it has.
- `op: "forget"`: the laptop deletes the item's text, its search entry and its meaning vector at once, and keeps
  only the id as "gone" so a late older `put` cannot bring it back. Nothing forgotten stays readable on the laptop.
- `full: true`: the changes are the phone's complete memory (all `put`s, in pages of 200, `"more": true` on all but
  the last page). Each call also carries `"head"`: the phone's newest seq when the full sync began; the puts need no
  `seq` (the phone may instead put its newest seq on every put and leave `head` out; the laptop takes the highest). After the last page the laptop deletes every N30 item it did not just receive and answers `ack` = `head`.
  Changes made on the phone during a full sync are sent afterwards as normal changes. Used the first time, and
  whenever the laptop asks.
- `category`: the phone's own names (SELF, FACT, PREFERENCE, PERSON, SCRIPT, DOC, EVENT, NOTE, LESSON, PLAN). The laptop stores them as they come.
- `handled`: what cfg or the phone did with earlier laptop suggestions (see below). An accepted one comes back as a
  normal `put` as well, with its new phone `id`.
- Times are seconds since 1970 (UTC). Text is UTF-8, at most 2,000 characters per item.

Answer, 200:

```json
{
  "format": 1,
  "ack": 43,
  "need_full": false,
  "items": 47,
  "suggestions": [
    {"sid": 7, "kind": "memory", "category": "LESSON", "text": "Short answers work better in calls", "why": "3 chats on Dec 15", "at": 1797410000},
    {"sid": 8, "kind": "trait", "trait": "humor", "delta": 0.05, "why": "cfg joked back in 4 of 5 chats", "at": 1797410000}
  ]
}
```

- `ack`: the highest seq now applied. The phone stores it and sends later changes from there.
- `need_full: true`: the laptop's copy does not line up (`since` is not what it has, a gap in seq, or a fresh
  install). The phone answers with a full sync.
- `suggestions`: the laptop's open suggestions, never applied on the laptop. `kind` is `memory` (a lesson or fact to
  save) or `trait` (a personality nudge; the phone applies its own limits, at most 0.1 a day). They repeat in every
  answer until the phone lists them in `handled`. At most 20 per answer. `"explicit": true` marks one that cfg asked
  for in words on the laptop ("remember that I park on level 3"): the phone can save it without asking again.
- Errors: 401 wrong token, 400 `{"error": "..."}` for a body the laptop cannot read (nothing is applied), 409
  `{"need_full": true}` when `format` is newer than the laptop knows.

A call is safe to repeat: the same seq applied twice changes nothing.

## What the laptop does with its copy
- Synced items are stored with source `n30` and the phone's id and version. The laptop's chat cannot edit or delete
  them; "remember that…" typed on the laptop becomes a suggestion for the phone instead of a local write.
- They are used in laptop answers the same way local items are today (search by words and by meaning).
- Privacy: worker phones and free cloud models get none of them. Claude and the laptop model get only the few
  items picked for that turn.
- GET `/mind/sync` (Desktop token) shows the state: device, last ack, item count, last sync time, open suggestions.

## Cue and trait lines in hand-offs (step 7.3)
`POST /v1/chat/completions` from the phone may carry one extra field next to `messages`:

```json
"geeg": {"cue": "Call, 9:40 PM, cfg sounds rushed, just asked about the garage shelves.", "traits": "Warm 0.7, brief 0.8, playful 0.4."}
```

Both are plain one-line strings, at most 300 characters each, either may be missing. The laptop puts them into the
prompt of whichever model answers (Claude, the laptop model), after the persona, and never sends them to worker
phones or free cloud models.

## Done when
An item saved on the phone shows up in a laptop answer within a minute, and "forget that" on the phone removes it
on the laptop too (the laptop's Memory page and search no longer find it).
