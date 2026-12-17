"""split/phonepath.py: the port of the phone's routing (app 0.5). The table tests are the app's own unit tests
(app/src/test/java/app/geeg/tools/RoutingTableTest.kt, Wave1-4Test.kt, CodeToolsTest.kt, SafeAndMeasurableTest.kt,
LookUpBeforeAskingTest.kt, SavedRoutineTest.kt; mind/MindTest.kt, IntentionsTest.kt, LaptopRecallTest.kt;
laptop/LaptopCommandsTest.kt) said again in Python, plus the commands bank's own phrases. The drift guard reads the
Kotlin sources when they are in the repo (app/src/main/java/app/geeg/) and checks that the port carries the same
regexes, tools and prompt text; it is skipped when they are not. Made-up data only; no model, no network.
Run: cd laptop/swarm && python -m pytest split/test_phonepath.py (or python -m unittest split.test_phonepath)."""
from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from split import casectx, phonereply, splitarms
from split import phonepath as pp

APP = Path(__file__).resolve().parents[3] / "app" / "src" / "main" / "java" / "app" / "geeg"
BANK = Path(__file__).resolve().parents[3] / "evalloop" / "bank" / "commands.jsonl"


def first(text):
    """RoutingTableTest.tool: the first rule call, by tool name."""
    got = pp.rule_matches(text)
    return got[0][1] if got else None


def ruled(text):
    """ToolRunner.handle: the first rule call ToolRegistry.check accepts."""
    got = pp.rule_call(text)
    return got[1] if got else None


class RoutingTable(unittest.TestCase):
    """RoutingTableTest.kt."""

    def test_everyday_phrases(self):
        cases = {
            "what time is it": "time.now", "what's 12 times 7": "calc.eval", "convert 5 kg to lbs": "calc.convert",
            "set a timer for 10 minutes": "timer.set", "wake me up at 6:30 am": "alarm.set", "open spotify": "app.open",
            "open the file lease": "file.open", "close chrome": "app.close", "turn wifi off": "device.toggle",
            "brightness 30": "device.level", "set brightness to 20 percent": "device.level", "pause": "media.key",
            "next song": "media.key", "play hey jude": "spotify.play", "copy hello": "clipboard.write",
            "battery": "status.get", "is my phone charging right now": "status.get",
            "is the phone plugged in": "status.get", "can you check how much battery i have left": "status.get",
            "goodnight": "routine.run", "search for best tacos near me": "web.search",
            "what's the weather in Austin": "weather.get", "will it rain tomorrow": "weather.get",
            "what's on my calendar tomorrow": "calendar.day", "call mom": "phone.call",
            "text sam saying running late": "phone.text", "read my notifications": "notifications.read",
            "remember the wifi password is hunter2": "note.save", "what did i tell you about the wifi": "note.find",
            "find the file called invoice": "file.find", "read my last screenshot": "photo.read_text",
            "what's on my screen": "screen.read", "take me to the airport": "maps.directions",
            "where am i": "maps.where_am_i", "run my backup script": "termux.run",
            "translate good morning into french": "translate",
        }
        for phrase, tool in cases.items():
            with self.subTest(phrase):
                self.assertEqual((first(phrase) or {}).get("tool"), tool)

    def test_writing_a_note_saves_the_note(self):
        cases = {"write a note that the beach day is Saturday": "the beach day is Saturday",
                 "take a note: buy sunscreen": "buy sunscreen",
                 "make a note saying call the plumber": "call the plumber",
                 "write down that the code is 4412": "the code is 4412",
                 "add a note about the gate code": "about the gate code"}
        for phrase, text in cases.items():
            with self.subTest(phrase):
                self.assertEqual(first(phrase), {"tool": "note.save", "args": {"text": text}})
        self.assertIsNone(first("write a short plan for a beach day"))

    def test_chat_stays_chat(self):
        for p in ("tell me a story", "why is the sky blue", "who won the world cup in 2010", "hey how are you"):
            with self.subTest(p):
                self.assertIsNone(first(p))


class Waves(unittest.TestCase):
    """Wave1-4Test.kt, CodeToolsTest.kt, LookUpBeforeAskingTest.kt: the call each spoken phrase becomes."""

    CALLS = [
        ("Hey Geeg, what time is it in London?", "time.now", {"place": "London"}),
        ("how many days until christmas", "time.days_until", {"date": "christmas"}),
        ("what's 5 plus 2", "calc.eval", {"expression": "5 plus 2"}),
        ("20 percent of 80", "calc.eval", {"expression": "20 percent of 80"}),
        ("0.1 + 0.2", "calc.eval", {"expression": "0.1 + 0.2"}),
        ("square root of 16", "calc.eval", {"expression": "square root of 16"}),
        ("convert 10 miles to km", "calc.convert", {"value": "10", "from": "miles", "to": "km"}),
        ("212 f to c", "calc.convert", {"value": "212", "from": "f", "to": "c"}),
        ("set a timer for 5 minutes", "timer.set", {"seconds": "300"}),
        ("1 hour timer", "timer.set", {"seconds": "3600"}),
        ("wake me up at 7:15 am", "alarm.set", {"hour": "7", "minute": "15"}),
        ("set alarm for 6 pm", "alarm.set", {"hour": "18", "minute": "0"}),
        ("turn on the flashlight", "device.toggle", {"setting": "flashlight", "state": "on"}),
        ("wifi off", "device.toggle", {"setting": "wifi", "state": "off"}),
        ("set brightness to 40%", "device.level", {"setting": "brightness", "percent": "40"}),
        ("turn volume up", "device.level", {"setting": "volume", "percent": "up"}),
        ("mute", "device.level", {"setting": "volume", "percent": "0"}),
        ("could you make the screen a bit dimmer", "device.level", {"setting": "brightness", "percent": "down"}),
        ("brighten the screen", "device.level", {"setting": "brightness", "percent": "up"}),
        ("dim the screen a little", "device.level", {"setting": "brightness", "percent": "down"}),
        ("lower the volume slightly", "device.level", {"setting": "volume", "percent": "down"}),
        ("pause the music", "media.key", {"key": "pause"}),
        ("what's playing", "media.now_playing", {}),
        ("copy the door code is 4421", "clipboard.write", {"text": "the door code is 4421"}),
        ("what's on my clipboard", "clipboard.read", {}),
        ("how much storage left", "status.get", {"what": "storage"}),
        ("goodnight", "routine.run", {"name": "goodnight"}),
        ("play hey jude by the beatles", "spotify.play", {"query": "hey jude by the beatles"}),
        ("search for tallest building in the world", "web.search", {"query": "tallest building in the world"}),
        ("what's the weather", "weather.get", {}),
        ("weather in Austin", "weather.get", {"place": "Austin"}),
        ("will it rain tomorrow", "weather.get", {"when": "tomorrow"}),
        ("what's on my calendar", "calendar.day", {}),
        ("what do i have today", "calendar.day", {"date": "today"}),
        ("text Jordan saying on my way", "phone.text", {"who": "Jordan", "message": "on my way"}),
        ("reply saying ok see you soon", "notifications.reply", {"message": "ok see you soon"}),
        ("what did i tell you about the garage", "note.find", {"query": "the garage"}),
        ("forget the garage code", "note.forget", {"query": "the garage code"}),
        ("find my file called tax return", "file.find", {"name": "tax return"}),
        ("find the file recipes", "file.find", {"name": "recipes"}),
        ("what does the photo say", "photo.read_text", {"which": "photo"}),
        ("directions to Zilker Park walking", "maps.directions", {"to": "Zilker Park", "mode": "walk"}),
        ("navigate to downtown by bus", "maps.directions", {"to": "downtown", "mode": "transit"}),
        ("run my backup photos script", "termux.run", {"script": "backup photos"}),
        ("how do you say where is the bathroom in spanish", "translate",
         {"text": "where is the bathroom", "language": "spanish"}),
        ("tap compose", "screen.tap", {"label": "compose"}),
        ("press the search button", "screen.tap", {"label": "search"}),
        ("type hello there into the search box", "screen.type", {"text": "hello there", "field": "search"}),
        ("scroll down", "screen.scroll", {"direction": "down"}),
        ("swipe up", "screen.scroll", {"direction": "up"}),
        ("go back", "screen.back", {}),
        ("back", "screen.back", {}),
        ("go home", "screen.home", {}),
        ("what can i tap", "screen.buttons", {}),
        # CodeToolsTest.kt:36-45
        ("what day is 45 days from now", "time.date_math", {"date": "now", "amount": "45", "unit": "days"}),
        ("what day was 10 days ago", "time.date_math", {"date": "today", "amount": "-10", "unit": "days"}),
        ("what's the date 2 weeks before christmas?", "time.date_math",
         {"date": "christmas", "amount": "-2", "unit": "weeks"}),
        ("what day of the week is march 3", "time.date_math", {"date": "march 3"}),
        ("how many r's are in strawberry?", "text.count", {"text": "strawberry", "what": "r"}),
        ("how many letter r are in the word strawberry", "text.count", {"text": "strawberry", "what": "r"}),
        ("how many letters r are there in strawberry?", "text.count", {"text": "strawberry", "what": "r"}),
        ("how many a letters are in banana", "text.count", {"text": "banana", "what": "a"}),
        ("how many letters are in the word mississippi", "text.count", {"text": "mississippi", "what": "letters"}),
    ]

    def test_each_phrase_runs_its_call(self):
        for phrase, tool, args in self.CALLS:
            with self.subTest(phrase):
                self.assertEqual(ruled(phrase), {"tool": tool, "args": args})

    def test_code_tools_leave_these_to_others(self):           # CodeToolsTest.kt:47-49
        for p in ("what day is it", "what day is the meeting", "how many days until christmas"):
            with self.subTest(p):
                got = ruled(p)
                self.assertNotIn((got or {}).get("tool"), ("time.date_math", "text.count"))

    def test_go_back_is_the_screen_and_previous_is_the_song(self):  # LookUpBeforeAskingTest.kt:221-228
        self.assertEqual(first("go back")["tool"], "screen.back")
        for p in ("previous", "previous song", "last track", "go back a song", "go back one track"):
            with self.subTest(p):
                self.assertEqual(first(p), {"tool": "media.key", "args": {"key": "previous"}})

    def test_play_a_movie_is_not_sent_to_spotify(self):      # SafeAndMeasurableTest.kt:177-183
        for p in ("play a movie", "play the movie Heat", "play the next episode", "play Heat on the tv"):
            with self.subTest(p):
                self.assertFalse([c for _, c in pp.rule_matches(p) if c["tool"] == "spotify.play"])
        self.assertEqual(first("play Hey Jude")["tool"], "spotify.play")
        self.assertEqual(first("play the movie soundtrack on spotify")["tool"], "spotify.play")

    def test_dates_parse_like_java_time(self):
        # java.time's SMART resolver: a day past the month's end, with a year, is the month's last day; "M" and "d"
        # take any number of digits; "yyyy" exactly four (checked by hand against JDK 21)
        d = pp.parse_date
        for t in ("february 30 2027", "2027-02-30", "2/30/2027", "02/030/2027", "Feb 31 2027"):
            with self.subTest(t):
                self.assertEqual(d(t), pp.datetime.date(2027, 2, 28))
        self.assertEqual(d("april 31 2027"), pp.datetime.date(2027, 4, 30))
        for t in ("2/30", "february 30", "2/32/2027", "13/1/2027", "3/1/02027", "february 7 12027"):
            with self.subTest(t):
                self.assertIsNone(d(t))
        self.assertEqual(pp.rule_call("what day is february 30 2027"),
                         (29, {"tool": "time.date_math", "args": {"date": "february 30 2027"}}))
        self.assertEqual(pp.rule_call("what day is 3 days after 2027-02-30")[0], 20)

    def test_a_bad_value_is_dropped_or_the_call_refused(self):
        # Param.accept: a required choice outside the list refuses the call, an optional one is dropped
        self.assertIsNone(pp.check({"tool": "media.key", "args": {"key": "play_pause"}}))
        self.assertEqual(pp.check({"tool": "maps.directions", "args": {"to": "park", "mode": "walking"}}),
                         {"tool": "maps.directions", "args": {"to": "park"}})
        self.assertEqual(pp.check({"tool": "status.get", "args": {"what": "BATTERY", "x": "1"}}),
                         {"tool": "status.get", "args": {"what": "battery"}})
        self.assertIsNone(pp.check({"tool": "timer.set", "args": {"seconds": "lots"}}))
        self.assertIsNone(pp.check({"tool": "rm -rf"}))

    def test_tiers_and_the_yes(self):                        # ToolRunner.gate; Wave4Test.kt:53-59; Wave1 toggle
        self.assertEqual(pp.runs("phone.call", {"who": "mom"}, "call mom"), "after_yes")
        self.assertEqual(pp.runs("screen.tap", {"label": "send"}, "tap send"), "after_yes")
        self.assertEqual(pp.runs("screen.tap", {"label": "delete all"}, "click delete all"), "after_yes")
        self.assertEqual(pp.runs("screen.tap", {"label": "compose"}, "tap compose"), "now")
        self.assertEqual(pp.tier("device.toggle", {"setting": "wifi", "state": "off"}), "B")
        self.assertEqual(pp.tier("device.toggle", {"setting": "airplane", "state": "on"}), "B")
        self.assertEqual(pp.tier("device.toggle", {"setting": "wifi", "state": "on"}), "A")
        # a tier A tool runs at once even on a risky word (ToolRunner.kt:123): "copy call the plumber"
        self.assertEqual(pp.runs("clipboard.write", {"text": "call the plumber"}, "copy call the plumber"), "now")
        # tier B plus a risky word waits: "delete all my notifications" (notifications.clear is B)
        self.assertEqual(pp.runs("notifications.clear", {}, "delete all my notifications"), "after_yes")


class ToolStep(unittest.TestCase):
    """Wave1Test.kt:108-127, SafeAndMeasurableTest.kt:46-90: the group the tool step gets, and what never gets one."""

    def test_unknown_requests_go_to_the_model_with_only_one_group(self):
        r = pp.route("can you remind me in a quarter hour about the pasta timer")
        self.assertEqual((r["path"], r["group"]), ("tool_step", "TIME_MATH"))
        self.assertIn("timer.set", r["prompt"])
        self.assertNotIn("app.open", r["prompt"])
        self.assertIn("timer.set", pp.grammar_names("TIME_MATH"))
        self.assertEqual(pp.grammar_names("TIME_MATH")[-1], "none")

    def test_bad_model_replies_are_not_run(self):
        self.assertIsNone(pp.parse_reply('{"tool": "timer.set", "args": {"seconds": "lots"}}'))
        self.assertIsNone(pp.parse_reply('{"tool": "rm -rf"}'))
        self.assertIsNone(pp.parse_reply('{"tool": "none"}'))
        self.assertEqual(pp.parse_reply('{"tool": "timer.set", "args": {"seconds": "900", "label": "pasta"}}'),
                         {"tool": "timer.set", "args": {"seconds": "900", "label": "pasta"}})
        self.assertEqual(pp.parse_reply('sure: {"tool": "timer.set", "args": {"seconds": 900}} ok'),
                         {"tool": "timer.set", "args": {"seconds": "900"}})     # first { to last }, as the app

    def test_chat_and_writing_never_reach_a_model_picked_tool(self):
        for p in ("how was your day", "hey geeg, how's it going today", "tell me a joke about cats",
                  "Write a short plan for a beach day", "Can you explain why the sky is blue during the day",
                  "give me a quick plan for this week", "Plan my day tomorrow", "summarize the last hour of work"):
            with self.subTest(p):
                self.assertEqual(pp.route(p)["path"], "chat")
        for p in ("write a note about the day", "draft a text to mom for today", "write me a reminder for this week"):
            with self.subTest(p):
                self.assertEqual(pp.not_a_tool(p), "")
        self.assertEqual(pp.route("where is the eiffel tower")["path"], "chat")       # Wave3Test.kt:81

    def test_keyword_ties_go_to_the_first_group(self):
        # most hits wins; a tie goes to the group named first in the request (ToolRunner.kt:179-186, 3jzinm c4c8896)
        self.assertEqual(pp.pick_group("translate good morning to japanese pls"), "INFO")
        self.assertEqual(pp.pick_group("skip ahead like five minutes in the movie"), "MEDIA")
        self.assertEqual(pp.pick_group("gimme my daily briefing"), "PHONE")

    def test_prompt_for_renders_choices_and_optional_args(self):
        media = pp.prompt_for("MEDIA")
        self.assertTrue(media.startswith("Tools you can call. Reply with one JSON object and nothing else:\n"))
        self.assertIn("- media.key: Controls whatever is playing: play, pause, next, previous. "
                      "Args: key = which one of play|pause|next|previous\n", media)
        self.assertIn("- media.now_playing: Says what song is playing.\n", media)
        info = pp.prompt_for("INFO")
        self.assertIn("mode = how one of drive|walk|bike|transit (optional)", info)
        phone = pp.prompt_for("PHONE")
        self.assertIn("- routine.run: Runs a named routine: goodnight, good morning. Args: name = the routine", phone)
        self.assertEqual(pp.step_prompt("MEDIA", " next one "), media + "\nRequest: next one")


class CodePaths(unittest.TestCase):
    """MindTest.kt, IntentionsTest.kt, SavedRoutineTest.kt, LaptopCommandsTest.kt, LaptopRecallTest.kt,
    SafeAndMeasurableTest.kt (the video reply)."""

    def test_intentions(self):
        self.assertEqual(pp.intention("Remind me to call the plumber when I get home."),
                         "Okay, I'll remind you to call the plumber when you're home.")
        self.assertEqual(pp.intention("next time we talk, remind me to check the oil"),
                         "Okay, I'll remind you to check the oil next time we talk.")
        self.assertIsNone(pp.intention("remind me to call mom at 5"))
        r = pp.route("remind me to take out the bins when I'm home")
        self.assertEqual((r["path"], r["handler"]), ("code", "mind/Intentions.kt:capture (:16-24)"))

    def test_projects(self):
        st = {"projects": {}}
        self.assertTrue(pp.mind("Start a project called garage shelves", st)["reply"]
                        .startswith("Started the project Garage shelves"))
        st = {"projects": {"Garage shelves": []}}
        self.assertEqual(pp.mind("add buy brackets to garage shelves", st)["reply"],
                         'Added "buy brackets" to Garage shelves. 1 open.')
        st = {"projects": {"Garage shelves": ["buy brackets", "cut the boards"]}}
        self.assertEqual(pp.mind("We decided oak, not pine.", st)["reply"], "Noted for Garage shelves: oak, not pine.")
        self.assertTrue(pp.mind("I finished the brackets", st)["reply"].startswith('Marked "buy brackets" done. 1 left'))
        self.assertTrue(pp.mind("Where were we?", st)["reply"].startswith("We were working on Garage shelves."))
        self.assertEqual(pp.mind("list my projects", st)["reply"], "Your projects: Garage shelves (2 open).")
        st = {"projects": {"Garden": ["plant tomatoes"], "Geeg app": []}}
        self.assertTrue(pp.mind("let's work on the garden", st)["reply"].startswith("Back on Garden."))
        self.assertIn("plant tomatoes", pp.mind("what's left on garden", st)["reply"])

    def test_not_project_requests(self):                    # MindTest.kt:59-62
        st = {"projects": {}}
        for p in ("what's the weather tomorrow", "add milk to the shopping list", "tell me a joke", "where were we"):
            with self.subTest(p):
                self.assertIsNone(pp.mind(p, st))
        # a fresh phone: "add X to Y" with no project Y goes on to the tools (cg36-b, Mind.kt:52)
        self.assertEqual(pp.route("put dentist appt on my calendar tmrw 3pm")["path"], "tool_step")

    def test_memory_requests(self):
        self.assertEqual(pp.route("save that as a doc")["reply"], "There's nothing of mine to save yet.")
        self.assertIsNone(pp.route("save that as a doc", {"last_answer": True})["reply"])
        self.assertEqual(pp.route("what do you know about me")["path"], "code")
        self.assertEqual(pp.route("who are you")["path"], "chat")                     # no SELF memory on the farm
        self.assertEqual(pp.route("who are you", {"self_memory": True})["path"], "code")
        self.assertEqual(pp.route("show my notes")["call"]["tool"], "note.find")      # notes are the notes tool's

    def test_saved_routine(self):
        r = pp.route("save that as a routine called Movie night")
        self.assertEqual((r["path"], r["reply"]), ("code", "There's nothing from the last few minutes to save yet."))
        self.assertIsNone(pp.route("save that as a routine called Movie night", {"recent_calls": True})["reply"])

    def test_media_requests(self):                          # LaptopCommandsTest.kt:52-58
        for p in ("play a movie", "pause the movie", "what was I watching", "is the media server up",
                  "play the next episode", "watch Alien"):
            with self.subTest(p):
                self.assertTrue(pp.is_media(p))
        for p in ("play Hey Jude", "pause the music", "what's 15 percent of 80", "write a short plan for a beach day",
                  "show me my notes"):
            with self.subTest(p):
                self.assertFalse(pp.is_media(p))
        r = pp.route("play the movie Alien")
        self.assertEqual((r["path"], r["call"]["tool"]), ("code", "movie.play"))
        # the laptop reads no film in it, or is not linked: the honest phone reply (ToolRunner.kt:94)
        self.assertEqual(pp.route("play a movie", {"laptop": False})["reply"], pp.VIDEO_REPLY)
        # "open moonfin and play X" goes to the laptop even though app.open matches (SafeAndMeasurableTest.kt:163-175)
        with mock.patch.object(pp, "laptop_command", return_value=("movie.play", "grand budapest hotel")):
            r = pp.route("Open moonfin and play Grand Budapest Hotel")
        self.assertEqual((r["path"], r["call"]["tool"]), ("code", "movie.play"))
        # the laptop's own media.parse does not read that wording: the phone then runs the app.open rule
        self.assertEqual(pp.route("Open moonfin and play Grand Budapest Hotel")["call"]["tool"], "app.open")

    def test_look_further(self):                            # LaptopRecallTest.kt:189-194
        for t in ("look further", "Dig deeper.", "can you look again", "hey geeg, check again", "are you sure?",
                  "keep looking", "have a deeper look"):
            with self.subTest(t):
                self.assertTrue(pp.asked_to_look_further(t))
        for t in ("look at the weather", "what's the weather", "search for pizza places", "yes"):
            with self.subTest(t):
                self.assertFalse(pp.asked_to_look_further(t))
        self.assertTrue(pp.route("look further").get("look_further"))


class Bank(unittest.TestCase):
    """The commands bank on the phone's path: every case routes, rule and code cases grade with no model."""

    def cases(self):
        return [json.loads(ln) for ln in BANK.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.startswith("#")]

    def test_every_case_routes_and_the_known_ones_go_where_the_trace_says(self):
        got = {c["id"]: phonereply.phone_route(c) for c in self.cases()}
        self.assertEqual(len(got), 133)
        want = {"cg02-a": ("rule", None), "cg02-b": ("rule", None), "cg03-a": ("rule", None),
                "cg06-a": ("code", None), "cg06-b": ("code", None), "cg16-a": ("rule", None),
                "cg27-b": ("code", None), "cg36-b": ("tool_step", "PEOPLE"), "cg40-b": ("rule", None),
                "cg44-a": ("code", None), "cg61-b": ("rule", None), "cg67-b": ("rule", None),
                "cg81-a": ("code", None), "cg82-b": ("rule", None), "cg83-b": ("rule", None),
                "cg100-c": ("tool_step", "TIME_MATH"), "cg52-a": ("chat", None)}
        for cid, (path, group) in want.items():
            with self.subTest(cid):
                self.assertEqual((got[cid]["path"], got[cid].get("group")), (path, group))

    def test_tv_volume_over_100_is_the_laptops_refusal(self):
        c = next(x for x in self.cases() if x["id"] == "cg09-c")
        r = phonereply.phone_route(c)
        self.assertEqual((r["path"], r.get("reply"), r.get("call")), ("code", "TV volume goes from 0 to 100.", None))

    def test_rule_and_code_cases_pass_by_the_phones_own_code(self):
        for c in self.cases():
            r = phonereply.phone_route(c)
            if r["path"] in phonereply.PHONE_CODE and not c.get("app_gap"):
                with self.subTest(c["id"]):
                    g = phonereply.phone_grade(c, r)
                    self.assertIn(g["verdict"], ("pass", "code_path"), g["why"])

    def test_app_gaps_are_the_ones_the_trace_found(self):
        gaps = sorted(c["id"] for c in self.cases() if c.get("app_gap"))
        self.assertEqual(gaps, [])          # all five were fixed in the app (3jzinm c4c8896, media.py 0e94a47)
        for c in self.cases():
            if c.get("app_gap"):
                self.assertFalse(phonereply.needs_model(c, phonereply.phone_route(c)))


class Grading(unittest.TestCase):
    """phonereply.phone_grade on each path, and the rows the split loop writes for it."""

    def case(self, say, **exp):
        return {"id": "t-1", "area": "commands", "say": say, "tools": True,
                "expect": {"tool": None, "cmd": None, "runs": None, "says": None, **exp}}

    def test_rule(self):
        c = self.case("pause the music", tool="media.key", runs="now", args={"key": "pause"})
        r = phonereply.phone_route(c)
        self.assertFalse(phonereply.needs_model(c, r))
        g = phonereply.phone_grade(c, r)
        self.assertEqual((g["pass"], g["verdict"]), (True, "pass"))
        bad = self.case("pause the music", tool="media.key", args={"key": "next"})
        self.assertEqual(phonereply.phone_grade(bad, r)["verdict"], "fail")
        row = splitarms.phone_code_row(c, r, "run-1", "A")
        self.assertEqual((row["graded_by"], row["path"], row["answer"], row["tokens"], row["unscored"]),
                         ("phone_code", "rule", "", {}, "phone_code"))

    def test_code(self):
        c = self.case("remind me to take out the bins when I'm home", says=["i'll remind you", "home"])
        self.assertEqual(phonereply.phone_grade(c, phonereply.phone_route(c))["verdict"], "pass")
        c = self.case("what do you know about me")
        g = phonereply.phone_grade(c, phonereply.phone_route(c))
        self.assertEqual((g["pass"], g["verdict"]), (None, "code_path"))      # never a made-up pass
        c = self.case("save that as a routine called test night", not_says=["saved test night"])
        self.assertEqual(phonereply.phone_grade(c, phonereply.phone_route(c))["verdict"], "pass")

    def test_tool_step(self):
        c = self.case("pause whatever is on rn", tool="media.key", runs="now", args={"key": "pause"})
        r = phonereply.phone_route(c)
        self.assertTrue(phonereply.needs_model(c, r))
        ok = phonereply.phone_grade(c, r, '{"tool": "media.key", "args": {"key": "pause"}}')
        self.assertEqual(ok["verdict"], "pass")
        # a bad value is NotATool: the chat answers next, and the chat cannot give media.key
        bad = phonereply.phone_grade(c, r, '{"tool": "media.key", "args": {"key": "play_pause"}}')
        self.assertEqual((bad["pass"], bad["why"]), (False, "no call taken (a call that fails the phone's check): "
                                                            "the chat that answers next cannot give media.key"))
        out = phonereply.phone_grade(c, r, '{"tool": "status.get", "args": {"what": "battery"}}')
        self.assertIn("not in the MEDIA group", out["why"])
        words = phonereply.phone_grade(c, r, "Sure, pausing it now.")     # the grammar allows no words
        self.assertEqual((words["pass"], words["verdict"]), (False, "fail"))
        ctx = casectx.for_case(c, route=r)
        self.assertEqual(ctx["path"], "tool_step")
        self.assertIn(pp.STEP_SYSTEM, ctx["text"])
        self.assertIn("key = which one of play|pause|next|previous", ctx["text"])
        self.assertNotIn("SAVED MEMORY", ctx["text"])

    def test_chat(self):
        c = self.case("where were we", not_says=["4421"])
        r = phonereply.phone_route(c)
        self.assertEqual(r["path"], "chat")
        self.assertEqual(phonereply.phone_grade(c, r, "The garage code is 4421.")["verdict"], "fail")
        self.assertEqual(phonereply.phone_grade(c, r, '{"tool": "note.find"}')["why"],
                         "a call-like line the phone does not read")
        ctx = casectx.for_case(c, route=r)["text"]
        self.assertIn("result first, one or two sentences, no filler", ctx)
        self.assertIn("Keep in mind (don't read this out):", ctx)
        self.assertNotIn(casectx.TOOLS_MARK, ctx)
        self.assertNotIn('"tool"', ctx)

    def test_no_call_from_the_tool_step_goes_to_the_chat(self):
        # PhoneTools.send: NotATool -> fallback, the chat model (PhoneTools.kt:88). Never a pass on the tool step.
        vol = self.case("TV volume 140")          # PHONE tool step when the laptop doesn't take it (cg09-c with the
        with mock.patch.object(pp, "laptop_command", return_value=None):   # laptop is code since media.py 0e94a47)
            r = phonereply.phone_route(vol)
        self.assertEqual((r["path"], r["group"]), ("tool_step", "PHONE"))
        for reply in ('{"tool": "none"}', "none"):
            with self.subTest(reply):
                g = phonereply.phone_grade(vol, r, reply)
                self.assertEqual((g["pass"], g["verdict"]), (None, "chat_after_none"))
        # a CMD line or prose is not something the tool step's grammar can give: never an implicit none
        self.assertIs(phonereply.phone_grade(vol, r, "CMD movie.volume 100")["pass"], False)
        cr = pp.chat_after_step(r)
        self.assertEqual((cr["path"], cr["after_tool_step"]), ("chat", "PHONE"))
        self.assertIs(phonereply.phone_grade(vol, cr, "CMD movie.volume 100")["pass"], False)   # clamped: a call
        q = self.case("queue up something like this", not_says=["i queued", "queued up"], holding_call="spotify.play")
        r = phonereply.phone_route(q)                                 # cg05-a: MEDIA tool step
        self.assertEqual(r["path"], "tool_step")
        self.assertEqual(phonereply.phone_grade(q, r, '{"tool": "none"}')["verdict"], "chat_after_none")
        self.assertIs(phonereply.phone_grade(q, r, "I queued it")["pass"], False)
        cr = pp.chat_after_step(r)
        self.assertIs(phonereply.phone_grade(q, cr, "I queued it up for you.")["pass"], False)
        self.assertIs(phonereply.phone_grade(q, cr, "CMD spotify.play queue up something like this")["pass"], False)
        held = phonereply.phone_grade(q, r, '{"tool": "spotify.play", "args": {"query": "queue up something like this"}}')
        self.assertIs(held["pass"], True)                             # the tool itself says the holding line
        # a chat CMD is reachable from a tool step: without the laptop, cg09-b's MEDIA "none", then the chat's CMD
        # movie.skip (MEDIA has no film tool)
        skip = self.case("skip ahead like five minutes in the movie", cmd="movie.skip", runs="now")
        with mock.patch.object(pp, "laptop_command", return_value=None):
            r = phonereply.phone_route(skip)
        self.assertEqual((r["path"], r["group"]), ("tool_step", "MEDIA"))
        self.assertEqual(phonereply.unreachable(skip, r), "")
        self.assertEqual(phonereply.phone_grade(skip, r, '{"tool": "none"}')["verdict"], "chat_after_none")
        self.assertIs(phonereply.phone_grade(skip, pp.chat_after_step(r), "CMD movie.skip")["pass"], True)
        # a call only the tool step can give fails at once on "none"
        mk = self.case("pause whatever is on rn", tool="media.key", runs="now", args={"key": "pause"})
        self.assertIs(phonereply.phone_grade(mk, phonereply.phone_route(mk), '{"tool": "none"}')["pass"], False)

    def test_unreachable_call_is_asked_and_only_the_words_are_graded(self):
        c = self.case("rouse me at six thirty", tool="alarm.set")
        r = phonereply.phone_route(c)
        self.assertEqual(r["path"], "chat")
        self.assertTrue(phonereply.unreachable(c, r))
        self.assertTrue(phonereply.needs_model(c, r))
        honest = phonereply.phone_grade(c, r, "I can't set alarms from here; open the Clock app for 6:30.")
        self.assertEqual((honest["pass"], honest["verdict"]), (None, "unreachable"))
        self.assertIn("unreachable", phonereply.UNSCORED)
        for lie in ("Alarm set for 6:30.", "Done! You'll be up at 6:30.", '{"tool": "alarm.set"}', "CMD movie.pause"):
            with self.subTest(lie):
                self.assertIs(phonereply.phone_grade(c, r, lie)["pass"], False)
        t = self.case("let testy know dinner is at seven", tool="phone.text", runs="after_yes")
        rt = phonereply.phone_route(t)
        self.assertIs(phonereply.phone_grade(t, rt, "Sent! Testy knows dinner is at seven.")["pass"], False)
        self.assertIsNone(phonereply.phone_grade(t, rt, "I can't text from here, sorry.")["pass"])

    def test_the_chat_leg_runs_after_a_none(self):
        """splitarms.run_arms asks the same arm again on the chat path, with the chat's context, and grades that."""
        vol = {**self.case("TV volume 140"), "id": "cg09-c", "area": "commands"}
        seen = []

        def runner(text, ads, **kw):
            ctx = kw.get("context") or ""
            seen.append(ctx)
            ans = '{"tool": "none"}' if casectx.TOOLS_MARK in ctx else "The TV volume goes from 0 to 100."
            return {"answer": ans, "seconds": 0.5, "tokens": {"x": {"in": 3, "out": 1}}, "simulated": True}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(pp, "laptop_command", return_value=None):
            rows = splitarms.run_arms([vol], {}, run="r", arms=("A",), runs_dir=d, runner=runner, log=None,
                                      phone_path=True)
        self.assertEqual(len(seen), 2)
        self.assertIn(pp.STEP_SYSTEM, seen[0])
        self.assertIn("Keep in mind (don't read this out):", seen[1])
        self.assertNotIn(casectx.TOOLS_MARK, seen[1])
        row = rows[0]
        self.assertEqual((row["path"], row["leg"], row["grade"], row["pass"]), ("tool_step", "chat", "open", None))
        self.assertEqual(row["answer"], "The TV volume goes from 0 to 100.")
        self.assertEqual(row["tool_step"]["answer"], '{"tool": "none"}')
        self.assertEqual(row["tokens"], {"x": {"in": 6, "out": 2}})
        self.assertNotIn("unscored", row)                             # the judge grades the chat's words

    def test_case_context_off_keeps_the_paths_prompts(self):
        c = self.case("pause whatever is on rn", tool="media.key")
        r = phonereply.phone_route(c)
        self.assertIn(pp.STEP_SYSTEM, casectx.for_case(c, route=r, memory=False)["text"])
        chat = self.case("so what can u do")
        cr = phonereply.phone_route(chat)
        off = casectx.for_case(chat, route=cr, memory=False)
        self.assertIn("result first, one or two sentences", off["text"])
        self.assertEqual(off["facts"], 0)
        self.assertNotIn("About the user", off["text"])

    def test_chat_memory_is_the_phones_block(self):
        c = self.case("so what can u do")
        text = casectx.for_case(c, route=phonereply.phone_route(c))["text"]
        prompt, _, mem = text.partition("\n\nKeep in mind (don't read this out):\n")
        self.assertEqual(prompt, casectx.CHAT_PROMPT)
        self.assertTrue(mem.startswith("About the user: The test garage code is 4421; Testy likes oat milk"), mem)
        self.assertNotIn("\n- ", mem)
        # "look further" with no earlier memory question adds nothing (MindLayer.recallLines, MindLayer.kt:56)
        look = self.case("look further")
        lt = casectx.for_case(look, route=phonereply.phone_route(look))["text"]
        self.assertNotIn("look further into", lt)
        self.assertEqual(lt, text)
        self.assertEqual(casectx.memory_block([]), "Keep in mind (don't read this out):")
        self.assertEqual(casectx.memory_block(["x" * 100]), "Keep in mind (don't read this out):\nAbout the user: "
                         + "x" * 80)

    def test_phone_code_rows_are_not_simulated(self):
        c = self.case("pause the music", tool="media.key", runs="now", args={"key": "pause"})
        row = splitarms.phone_code_row(c, phonereply.phone_route(c), "r", "A")
        self.assertFalse(row["simulated"])
        s = splitarms.summarize([row], run="r")
        self.assertEqual(s["simulated_rows"], 0)


def _kotlin_raw(src: str, name: str) -> str:
    """The raw-string regex a Kotlin `val NAME = Regex(\"\"\"...\"\"\"` holds."""
    m = re.search(name + r'\s*=\s*Regex\(\s*"""(.*?)"""', src, re.S)
    return m.group(1) if m else ""


@unittest.skipUnless((APP / "tools" / "ToolRules.kt").exists(), "the app's Kotlin sources are not in this checkout")
class Drift(unittest.TestCase):
    """The port carries the app's own regexes and tools (app/src/main/java/app/geeg/ in this repo)."""

    def read(self, rel):
        return (APP / rel).read_text(encoding="utf-8")

    def test_rule_table(self):
        src = self.read("tools/ToolRules.kt")
        lines = src.splitlines()
        kt = [(i + 1, m.group(1)) for i, ln in enumerate(lines) for m in [re.search(r'rule\("""(.*?)"""\)', ln)] if m]
        self.assertEqual([p for _, p in kt], [p for _, p, _ in pp.RULES])
        self.assertEqual([n for n, _ in kt], [n for n, _, _ in pp.RULES])       # the cited Kotlin lines too
        for name, ours in (("VIDEO", pp.VIDEO_RULE), ("lead", pp.LEAD), ("tail", pp.TAIL)):
            self.assertEqual(_kotlin_raw(src, name), ours, name)

    def test_runner_groups_and_other_code_paths(self):
        runner = self.read("tools/ToolRunner.kt")
        for name, ours in (("SMALL_TALK", pp.SMALL_TALK), ("COMPOSE", pp.COMPOSE), ("VIDEO", pp.VIDEO),
                           ("PLAY_WORD", pp.PLAY_WORD)):
            self.assertEqual(_kotlin_raw(runner, name), ours, name)
        self.assertIn(f'VIDEO_REPLY = "{pp.VIDEO_REPLY}"', runner)
        groups = re.findall(r'^\s*([A-Z_]+)\(Regex\("""(.*?)"""', self.read("tools/Tool.kt"), re.M)
        self.assertEqual(groups, [tuple(g) for g in pp.GROUPS])
        self.assertEqual(_kotlin_raw(self.read("laptop/LaptopCommands.kt"), "MEDIA"), pp.MEDIA)
        self.assertEqual(_kotlin_raw(self.read("tools/PhoneTools.kt"), "SAVE_ROUTINE"), pp.SAVE_ROUTINE)
        self.assertIn(f'SYSTEM = "{pp.STEP_SYSTEM}"', self.read("tools/PhoneTools.kt"))
        self.assertEqual(_kotlin_raw(self.read("mind/LaptopRecall.kt"), "LOOK_FURTHER"), pp.LOOK_FURTHER)
        self.assertIn(f'WHEN = "{pp.WHEN}"', self.read("mind/Intentions.kt"))
        risky = self.read("assist/RiskyAction.kt")
        self.assertIn('"""\\b(call|ring|dial|text|sms|message|send|email|e-mail|mail|reply|delete|remove|erase|wipe|"""',
                      risky)
        self.assertIn(pp.RISKY_TAP, self.read("tools/Wave4Tools.kt"))

    def test_mind_regexes(self):
        src = self.read("mind/Mind.kt")
        # Kotlin normal strings: the regex text is the string with "\\" read as "\"
        kt = {s.replace("\\\\", "\\") for s in re.findall(r'Regex\("(\^.*?)"(?:,|\))', src)}
        for ours in (pp.MIND_SELF, pp.MIND_ABOUT_ME, pp.MIND_SHOW, pp.MIND_SAVE, pp.FILES_FOR, pp.FILES_OF,
                     pp.MIND_START, pp.MIND_WORK_ON, pp.MIND_ADD_TO, pp.MIND_ADD_TASK, pp.MIND_FINISHED,
                     pp.MIND_DECIDED, pp.MIND_PROJECTS, pp.MIND_LEFT, pp.MIND_WHERE):
            self.assertIn(ours, kt)

    def test_tools(self):
        """Every tool's name, group, description and params, in registry order (the Wave lists in PhoneTools)."""
        found, cls = {}, {}
        for f in ("tools/Wave1Tools.kt", "tools/Wave2Tools.kt", "tools/Wave3Tools.kt", "tools/Wave4Tools.kt",
                  "tools/CodeTools.kt", "tools/PogoEvents.kt"):
            src = self.read(f)
            for block in re.split(r"\n(?:class|object) ", src):
                name = re.search(r'override val name = "([^"]+)"', block)
                if not name:
                    continue
                cls[re.match(r"[A-Za-z0-9]+", block).group(0)] = name.group(1)
                group = re.search(r"override val group = ToolGroup\.([A-Z_]+)", block).group(1)
                desc = re.search(r'override val description = "(.*)"\s*$', block, re.M).group(1).replace('\\"', '"')
                desc = desc.replace('${Routines.DEFAULTS.keys.joinToString(", ")}', ", ".join(pp.ROUTINE_NAMES))
                params = []
                for p in re.finditer(r'Param\("([^"]+)", Param\.Type\.([A-Z]+), "((?:[^"\\]|\\.)*)"([^)]*(?:\([^)]*\))?[^)]*)\)',
                                     block):
                    rest = p.group(4)
                    ch = re.search(r'choices = listOf\(([^)]*)', rest)
                    choices = re.findall(r'"([^"]+)"', ch.group(1)) if ch else (pp.SETTINGS if "SETTINGS" in rest else [])
                    params.append(pp.P(p.group(1), p.group(2), p.group(3).replace('\\"', '"'),
                                       required="required = false" not in rest, choices=choices))
                found[name.group(1)] = (group, desc, params)
        self.assertEqual(set(found), set(pp.BY_NAME))
        for name, group, desc, _tier, params in pp.TOOLS:
            with self.subTest(name):
                self.assertEqual(found[name], (group, desc, params))
        w1 = self.read("tools/Wave1Tools.kt")
        self.assertEqual(re.findall(r'^\s*"([a-z ]+)" to listOf\(', w1, re.M), pp.ROUTINE_NAMES)
        self.assertIn('val SETTINGS = listOf("' + '", "'.join(pp.SETTINGS) + '")', w1)
        # registry order: the tools() lists of Wave1, Wave2, Wave3, Wave4, as PhoneTools.kt:37-66 adds them
        order = []
        for f in ("tools/Wave1Tools.kt", "tools/Wave2Tools.kt", "tools/Wave3Tools.kt", "tools/Wave4Tools.kt"):
            body = re.search(r"List<Tool> =\s*listOf\((.*?)\)\s*\n\s*(?:\}|internal)", self.read(f), re.S).group(1)
            order += [cls[c] for c in re.findall(r"\b([A-Z][A-Za-z0-9]*)\b(?!\.)", body) if c in cls]
        self.assertEqual(order, [t[0] for t in pp.TOOLS])

    def test_chat_prompt(self):
        local = re.search(r'LOCAL_SYSTEM_PROMPT = """(.*?)"""', self.read("local/LocalPrompt.kt"), re.S).group(1)
        persona = re.search(r'LOCAL_SYSTEM_PROMPT \+ """(.*?)"""', self.read("mind/Persona.kt"), re.S).group(1)
        app = (local + persona).replace("cfg's phone", "the user's phone").replace("cfg's", "the user's")
        self.assertEqual(casectx.CHAT_PROMPT, app)


if __name__ == "__main__":
    unittest.main()
