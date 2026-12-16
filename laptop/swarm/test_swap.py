import json
import tempfile
import unittest
from pathlib import Path

import agent_hub as ah
import routerswap as swap


class FakeWk:
    id, url, token, s = "P7", "http://x", "t", "s"

    def __init__(self):
        self.conf = 'MODEL="a.gguf"'
        self.undos = []

        class P:
            def su(p_, s, cmd, check=False):
                import re
                m = re.search(r'/MODEL="([^"]+)"/', cmd)
                if m:
                    self.conf = f'MODEL="{m.group(1)}"'
                return ""
        self.p = P()

    def serving(self):
        return self.conf.split('"')[1]

    def undo(self, change, undo):
        self.undos.append((change, undo))


class RouterTest(unittest.TestCase):
    def test_load_unloads_others_and_keeps_serve_conf_in_step(self):
        wk = FakeWk()
        r = swap.Router(wk)
        state = {"a": "loaded", "b": "unloaded"}
        calls = []

        def req(path, body=None, timeout=30):
            calls.append((path, body))
            if path == "/models":
                return {"data": [{"id": k, "status": {"value": v}} for k, v in state.items()]}
            if path == "/models/unload":
                state[body["model"]] = "unloaded"
            if path == "/models/load":
                state[body["model"]] = "loaded"
            return {"success": True}
        r._req = req
        r.load("b.gguf")
        self.assertIn(("/models/unload", {"model": "a"}), calls)
        self.assertEqual(wk.serving(), "b.gguf")
        self.assertIn('MODEL="a.gguf"', wk.undos[-1][1])
        self.assertEqual(wk.cur, "b.gguf")

    def test_unknown_model(self):
        r = swap.Router(FakeWk())
        r._req = lambda path, body=None, timeout=30: {"data": [{"id": "a", "status": {"value": "loaded"}}]}
        with self.assertRaises(LookupError):
            r.load("zzz")

    def test_not_a_router(self):
        r = swap.Router(FakeWk())
        r._req = lambda path, body=None, timeout=30: {"data": [{"id": "/data/geeg/models/a.gguf"}]}
        self.assertFalse(r.is_router())


class WantModelTest(unittest.TestCase):
    def test_off_by_default_and_per_kind(self):
        d = Path(tempfile.mkdtemp())
        self.assertIsNone(ah.want_model("coding", "P7", d / "none.json"))
        f = d / "m.json"
        f.write_text(json.dumps({"on": False, "kinds": {"coding": {"*": "c"}}}))
        self.assertIsNone(ah.want_model("coding", "P7", f))
        f.write_text(json.dumps({"on": True, "kinds": {"coding": {"P7": "c3", "*": "c15"}}}))
        self.assertEqual(ah.want_model("coding", "P7", f), "c3")
        self.assertEqual(ah.want_model("coding", "P1", f), "c15")
        self.assertIsNone(ah.want_model("research", "P1", f))


if __name__ == "__main__":
    unittest.main()
