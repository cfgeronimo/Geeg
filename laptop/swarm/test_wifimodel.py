import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import wifimodel as wm


class WifiModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = Path(self.tmp.name) / "m.gguf"
        self.f.write_bytes(b"x" * 300_000)
        wm.SHAS = Path(self.tmp.name) / "sha.json"

    def test_serves_only_the_one_path_and_holds_the_rate(self):
        srv = wm.OneFile(self.f, host="127.0.0.1", port=0, rate=1_000_000)
        port = srv.srv.server_address[1]
        try:
            base = f"http://127.0.0.1:{port}"
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(base + "/m.gguf", timeout=5)
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(f"{base}/{srv.tok}/../sha.json", timeout=5)
            t = time.time()
            body = urllib.request.urlopen(f"{base}/{srv.tok}/m.gguf", timeout=10).read()
            self.assertEqual(len(body), 300_000)
            self.assertGreater(time.time() - t, 0.2)          # 0.3 MB at 1 MB/s
            self.assertTrue(srv.sent_all.wait(2))
        finally:
            srv.stop()

    def test_sha_is_worked_out_once(self):
        a = wm.sha_of(self.f)
        self.assertIn(a, wm.SHAS.read_text())
        self.assertEqual(wm.sha_of(self.f), a)

    def test_copy_skips_a_phone_that_has_it_and_refuses_a_bad_sha(self):
        sha = wm.sha_of(self.f)

        class P:
            def __init__(s, out):
                s.out, s.cmds = out, []

            def load_workers(s):
                return {"P1": {"serial": "s1"}}

            def su(s, serial, cmd, check=True, timeout=300):
                s.cmds.append(cmd)
                return s.out(cmd)

        class W:
            def __init__(s, *a):
                pass

            def undo(s, *a):
                pass

        class Srv:
            def __init__(s, path):
                s.url = "http://x/t/m.gguf"

            def stop(s):
                pass
        p = P(lambda c: f"{sha}  /data/geeg/evalmodels/m.gguf" if "sha256sum" in c else "")
        self.assertEqual(wm.copy_to("P1", self.f, p, W, Srv)["copied"], False)
        p = P(lambda c: "a b c 99999999" if c.startswith("df") else "bad  x" if "sha256sum" in c else "")
        r = wm.copy_to("P1", self.f, p, W, Srv)
        self.assertFalse(r["ok"])
        self.assertTrue(any("rm -f" in c and ".part" in c for c in p.cmds))


if __name__ == "__main__":
    unittest.main()
