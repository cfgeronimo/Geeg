"""Tests for split/intake.py (design section 2). Made-up requests only; no devices, no models."""
import unittest

from split import contract, intake

W1 = ("Write Python code for a small tool that reads a folder of .srt subtitle files, then shifts all timings by "
      "N seconds, keeps the originals, and has tests.")
W2 = ("Compare a heat pump and a gas furnace for a 1,500 sq ft house in a cold climate: upfront cost, running cost, "
      "lifespan, upkeep.")
W3 = ("Plan my Saturday: dentist at 10, groceries, the gym, and the post office closes at noon. "
      "Text Sam when I'm free.")


class Walkthroughs(unittest.TestCase):
    def test_coding_task(self):
        sc = intake.score(W1, past_solo_rate=0.6)
        self.assertEqual(sc["kind"], "CODE_OR_BUILD")
        self.assertEqual((sc["score"], sc["level"]), (8, 5))
        self.assertEqual(len(sc["deliverables"]), 4)
        self.assertEqual(sc["width"], 3)                  # "then shifts" waits on the reader
        self.assertEqual(sc["needs_yes"], [])

    def test_coding_task_without_history_is_level_4(self):
        self.assertEqual(intake.score(W1)["score"], 7)
        self.assertEqual(intake.score(W1, past_solo_rate=0.9)["score"], 7)

    def test_research_question(self):
        sc = intake.score(W2)
        self.assertEqual((sc["kind"], sc["score"], sc["level"], sc["width"]), ("LONG_RESEARCH", 7, 4, 4))
        self.assertEqual(sc["deliverables"], ["upfront cost", "running cost", "lifespan", "upkeep"])

    def test_personal_assistant_task(self):
        slots = {}
        c = intake.make_card(W3, names=("Sam",), slots_out=slots)
        self.assertEqual((c["kind"], c["score"], c["level"]), ("BIG_THINKING", 8, 5))
        self.assertTrue(c["needs_yes"])
        self.assertNotIn("Sam", c["goal"])
        self.assertIn("P_1", c["goal"])
        self.assertEqual(slots, {"P_1": "Sam"})
        self.assertEqual(c["personal_slots"], ["P_1"])
        self.assertNotIn("Sam", repr(c))                 # the slot value never rides in the card
        self.assertEqual(len(c["deliverables"]), 4)

    def test_hi(self):
        sc = intake.score("hi")
        self.assertEqual((sc["kind"], sc["score"], sc["level"]), ("QUICK_ANSWER", 0, 1))
        self.assertEqual(intake.route(sc), "SOLO_N30")
        self.assertEqual(intake.make_card("hi")["route"], "SOLO_N30")


class Classify(unittest.TestCase):
    def test_rules_first_match_wins(self):
        cases = {"play the next episode": "MEDIA_SERVER", "debug my repo": "CODE_OR_BUILD",
                 "look into solar panels": "LONG_RESEARCH", "write a termux script": "SMALL_SCRIPT",
                 "open spotify": "OPEN_APP", "turn on bluetooth": "PHONE_CONTROL",
                 "pros and cons of renting": "BIG_THINKING", "what is 2 plus 2": "QUICK_ANSWER",
                 "Summarize these PDFs": "LONG_RESEARCH", "Wi-Fi off": "PHONE_CONTROL"}
        for text, kind in cases.items():
            self.assertEqual(intake.classify(text), kind, text)

    def test_open_with_build_is_not_open_app(self):
        self.assertEqual(intake.classify("start the build of the apk"), "CODE_OR_BUILD")
        self.assertEqual(intake.classify("Launch the timer"), "OPEN_APP")


    def test_open_first_like_the_n30(self):
        # TaskPlacement checks a leading open/launch/start/close before every other rule
        self.assertEqual(intake.classify("open Jellyfin"), "OPEN_APP")
        self.assertEqual(intake.classify("open the camera app"), "OPEN_APP")
        self.assertEqual(intake.classify("can you open spotify"), "OPEN_APP")   # the rule matches mid-text too
        self.assertEqual(intake.classify("the post office closes at noon"), "QUICK_ANSWER")


class Signs(unittest.TestCase):
    def test_nouns_need_no_yes(self):
        self.assertEqual(intake.needs_yes("Write a script that reads text files and counts words"), [])
        self.assertEqual(intake.needs_yes("Summarize the book and list the main ideas"), [])
        self.assertEqual(intake.needs_yes("Text Sam, then book a table and pay the bill"), ["text", "book", "pay"])
        self.assertEqual(intake.needs_yes("delete the old builds"), ["delete"])

    def test_clock_colon_is_not_a_list_colon(self):
        self.assertEqual(intake.deliverables("Meet Ada at 10:30, then the gym and the shops"),
                         ["Meet Ada at 10:30", "then the gym", "the shops"])
        self.assertEqual(intake.deliverables("My day: lunch at 12:30, gym, shops"), ["lunch at 12:30", "gym", "shops"])


    def test_levels(self):
        self.assertEqual([intake.level_of(p) for p in range(10)], [1, 1, 2, 2, 3, 3, 4, 4, 5, 5])

    def test_long_and_file_inputs(self):
        sc = intake.score("hello " * 230, input_types=["text", "files"], file_tokens=0)
        self.assertIn(("long input", 2), sc["signs"])
        self.assertIn(("code or file input", 1), sc["signs"])
        self.assertIn(("long input", 2), intake.score("read it", file_tokens=5000)["signs"])

    def test_list_lines_are_deliverables(self):
        items = intake.deliverables("Make these:\n- a parser\n- a writer\n- tests")
        self.assertEqual(items, ["a parser", "a writer", "tests"])

    def test_number_commas_are_not_lists(self):
        self.assertEqual(intake.deliverables("What is 1,500 times 3"), [])


class Route(unittest.TestCase):
    def sc(self, level, width=1):
        return {"level": level, "width": width}

    def test_table(self):
        R = intake.route
        self.assertEqual(R(self.sc(2)), "SOLO_N30")
        self.assertEqual(R(self.sc(3, 4)), "SOLO_LAPTOP")
        self.assertEqual(R(self.sc(5, 3)), "SOLO_LAPTOP")              # not promoted, not asked
        self.assertEqual(R(self.sc(5, 3), promoted=True), "SPLIT")
        self.assertEqual(R(self.sc(4, 2), user_split=True), "SPLIT")
        self.assertEqual(R(self.sc(5, 1), user_split=True), "SOLO_LAPTOP")   # width 1: votes, not a split
        self.assertEqual(R(self.sc(5, 3), laptop_up=False, user_split=True), "SOLO_N30")
        self.assertEqual(R(self.sc(1), outside_pick="deepseek"), "OUTSIDE")
        self.assertEqual(R(self.sc(2), test_arm="C"), "SPLIT")
        self.assertEqual(R(self.sc(5, 3), test_arm="A"), "SOLO_N30")
        self.assertEqual(R(self.sc(5, 3), test_arm="b"), "SOLO_LAPTOP")

    def test_card_routes(self):
        self.assertEqual(intake.make_card(W2, promoted=True)["route"], "SPLIT")
        self.assertEqual(intake.make_card(W2)["route"], "SOLO_LAPTOP")
        c = intake.make_card(W1, user_split=True, past_solo_rate=0.6, id="n30-1")
        self.assertEqual((c["route"], c["level"], c["id"]), ("SPLIT", 5, "n30-1"))
        self.assertTrue(intake.make_card("hi", outside_pick="relay")["outside_ok"])
        with self.assertRaises(TypeError):
            intake.make_card("hi", colour="red")


class Scrub(unittest.TestCase):
    def test_round_trip(self):
        text = "Ask Zebulon Quarry and zebulon quarry's sister Ada about 12 Elm Street."
        out, slots = intake.scrub(text, names=("Zebulon Quarry", "Ada"))
        for word in ("Zebulon", "Quarry", "Ada", "Elm"):
            self.assertNotIn(word.lower(), out.lower())
        self.assertEqual(len(set(contract.slots_in(out))), 3)           # same name in any case: one slot
        self.assertEqual(intake.fill(out, slots).lower(), text.lower())

    def test_email_and_phones(self):
        text = "Mail zq.test@example.test, call 555 0100 or +1 555-010-0100."
        out, slots = intake.scrub(text)
        self.assertEqual(out, "Mail P_1, call P_2 or P_3.")
        self.assertEqual(slots, {"P_1": "zq.test@example.test", "P_2": "555 0100", "P_3": "+1 555-010-0100"})
        self.assertEqual(intake.fill(out, slots), text)

    def test_name_inside_word_stays(self):
        out, slots = intake.scrub("Samples for Sam", names=("Sam",))
        self.assertEqual(out, "Samples for P_1")

    def test_numbers_that_are_not_phones_stay(self):
        out, slots = intake.scrub("a 1,500 sq ft house, dentist at 10, year 2026")
        self.assertEqual(slots, {})


if __name__ == "__main__":
    unittest.main()
