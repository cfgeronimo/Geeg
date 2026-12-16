import unittest

import ctxsend


class Fake:
    """Answers like the swarm coordinator: it knows which blocks a worker holds."""

    def __init__(self, forget_once=()):
        self.held, self.bodies, self.forget_once = set(), [], set(forget_once)

    def __call__(self, url, token, body, timeout):
        self.bodies.append(body)
        for b in body["context"]:
            if "text" in b:
                if ctxsend.fingerprint(b["text"]) != b["h"]:
                    return 400, {"error": "text does not match h"}
                self.held.add(b["h"])
        lost = [b["h"] for b in body["context"] if "text" not in b and (b["h"] not in self.held or b["h"] in self.forget_once)]
        if lost:
            self.forget_once -= set(lost)
            return 409, {"missing": lost}
        sent = sum(len(b["text"].encode()) for b in body["context"] if "text" in b)
        ref = sum(1 for b in body["context"] if "text" not in b) * 100
        return 200, {"job": len(self.bodies), "state": "done", "answer": "ok", "worker": "P1", "bytes_sent": sent, "bytes_referenced": ref}


class CtxSend(unittest.TestCase):
    def test_fingerprint_ignores_line_ends_and_trailing_space(self):
        self.assertEqual(ctxsend.fingerprint("a  \r\nb\r\n\n"), ctxsend.fingerprint("a\nb"))
        self.assertNotEqual(ctxsend.fingerprint("a\nb"), ctxsend.fingerprint("a\n b"))
        self.assertEqual(len(ctxsend.fingerprint("x")), 64)

    def test_order_is_fixed(self):
        bs = [ctxsend.block("work_item", "zzz"), ctxsend.block("task", "the task"), ctxsend.block("work_item", "aaa"),
              ctxsend.block("playbook", "how to work"), ctxsend.block("task", "the task")]
        got = ctxsend.ordered(bs)
        self.assertEqual([b["kind"] for b in got], ["playbook", "task", "work_item", "work_item"])
        self.assertEqual([b["h"] for b in got[2:]], sorted(b["h"] for b in got[2:]))
        self.assertEqual(got, ctxsend.ordered(list(reversed(bs))))

    def test_text_travels_once_then_only_the_fingerprint(self):
        fake = Fake()
        s = ctxsend.Sender("http://x", "t", fake)
        bs = [ctxsend.block("playbook", "how to work " * 50), ctxsend.block("task", "compare three ways " * 20)]
        self.assertEqual(s.send("research", "part 1: apps", bs, worker="P1")["status"], 200)
        self.assertTrue(all("text" in b for b in fake.bodies[0]["context"]))
        self.assertEqual(s.send("research", "part 2: tutors", bs, worker="P1")["answer"], "ok")
        self.assertTrue(all("text" not in b for b in fake.bodies[1]["context"]))
        self.assertEqual(fake.bodies[1]["text"], "part 2: tutors")
        self.assertLess(s.resent_share(), 1.0)
        s.send("research", "part 3", bs, worker="P2")                 # another phone has read nothing yet
        self.assertTrue(all("text" in b for b in fake.bodies[2]["context"]))

    def test_the_outcome_of_a_part_is_reported(self):
        calls = []
        s = ctxsend.Sender("http://x", "t", post=lambda url, tok, body, timeout: (calls.append((url, body)), (200, {}))[1])
        self.assertTrue(s.outcome(17, False))
        self.assertEqual(calls, [("http://x/jobs/17/outcome", {"passed": False})])

    def test_a_block_the_phone_dropped_is_sent_again(self):
        bs = [ctxsend.block("task", "the task")]
        fake = Fake()
        s = ctxsend.Sender("http://x", "t", fake)
        s.send("summary", "p1", bs, worker="P1")
        fake.forget_once = {bs[0]["h"]}
        r = s.send("summary", "p2", bs, worker="P1")
        self.assertEqual(r["status"], 200)
        self.assertEqual(len(fake.bodies), 3)
        self.assertIn("text", fake.bodies[2]["context"][0])


if __name__ == "__main__":
    unittest.main()
