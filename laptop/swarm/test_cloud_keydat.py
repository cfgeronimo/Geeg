"""Claude's key from key.dat (DPAPI), as the Claude Code launcher stores it. Windows only; uses a made-up key."""
import os
import shutil
import subprocess
import tempfile
import unittest

import cloud

FAKE = "sk-ant-test-0000-not-a-real-key"


def protect(text: str) -> str:
    """The same as ConvertFrom-SecureString: hex of a DPAPI blob of UTF-16 text."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    raw = text.encode("utf-16-le")
    buf = ctypes.create_string_buffer(raw, len(raw))
    src, out = Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    assert ctypes.windll.crypt32.CryptProtectData(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out))
    try:
        return ctypes.string_at(out.pbData, out.cbData).hex()
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


@unittest.skipUnless(os.name == "nt", "DPAPI is Windows only")
class KeyDat(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "key.dat")
        self.old = {k: os.environ.pop(k, None) for k in ("GEEG_CLAUDE_KEYDAT", "ANTHROPIC_API_KEY", "GEEG_PAID_KEYS")}
        os.environ["GEEG_PAID_KEYS"] = os.path.join(self.dir, "paid_keys.json")     # empty: no pasted keys

    def tearDown(self):
        for k, v in self.old.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
        shutil.rmtree(self.dir, ignore_errors=True)

    def use(self, content: str):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(content)
        os.environ["GEEG_CLAUDE_KEYDAT"] = self.path

    def test_tests_never_read_the_real_file(self):
        self.assertIsNone(cloud.keydat_path("claude"))
        self.assertIsNone(cloud.source_of("claude"))

    def test_reads_and_decrypts(self):
        self.use(protect(FAKE) + "\r\n")
        self.assertEqual(cloud.key_of("claude"), FAKE)
        self.assertEqual(cloud.source_of("claude"), "key.dat")
        a = cloud.available()["claude"]
        self.assertTrue(a["key_set"])
        self.assertEqual(a["source"], "key.dat")
        self.assertNotIn(FAKE, repr(cloud.available()))      # the status never carries the key

    def test_powershell_format(self):
        ps = shutil.which("powershell")
        if not ps:
            self.skipTest("no powershell")
        script = (f"ConvertTo-SecureString '{FAKE}' -AsPlainText -Force | ConvertFrom-SecureString | "
                  f"Set-Content -LiteralPath '{self.path}'")
        subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", script], check=True,
                       creationflags=0x08000000, timeout=60)
        os.environ["GEEG_CLAUDE_KEYDAT"] = self.path
        self.assertEqual(cloud.key_of("claude"), FAKE)

    def test_only_claude(self):
        self.use(protect(FAKE))
        self.assertIsNone(cloud.key_of("chatgpt"))
        self.assertIsNone(cloud.key_of("deepseek"))

    def test_off_switch_and_bad_files(self):
        self.use(protect(FAKE))
        os.environ["GEEG_CLAUDE_KEYDAT"] = "off"
        self.assertIsNone(cloud.key_of("claude"))
        self.assertIsNone(cloud.source_of("claude"))
        self.use("not hex at all")
        self.assertIsNone(cloud.key_of("claude"))
        self.use("00ff00ff")
        self.assertIsNone(cloud.key_of("claude"))
        os.environ["GEEG_CLAUDE_KEYDAT"] = os.path.join(self.dir, "missing.dat")
        self.assertIsNone(cloud.key_of("claude"))
        self.assertIsNone(cloud.source_of("claude"))

    def test_env_and_pasted_key_win(self):
        self.use(protect(FAKE))
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-from-env"
        self.assertEqual(cloud.key_of("claude"), "sk-ant-from-env")
        self.assertEqual(cloud.source_of("claude"), "env")

    def test_request_uses_it_and_errors_hide_it(self):
        self.use(protect(FAKE))
        seen = {}

        def post(url, headers, body, timeout=120):
            seen.update(url=url, key=headers.get("x-api-key"), model=body["model"])
            return {"content": [{"type": "text", "text": "ready"}], "usage": {"input_tokens": 3, "output_tokens": 1}}
        r = cloud.complete("claude", [{"role": "user", "content": "hi"}], 16, post=post)
        self.assertEqual(r["text"], "ready")
        self.assertEqual(seen["key"], FAKE)
        self.assertEqual(seen["url"], "https://api.anthropic.com/v1/messages")

        def boom(url, headers, body, timeout=120):
            raise OSError(f"failed with {headers['x-api-key']}")
        with self.assertRaises(cloud.CloudError) as e:
            cloud.complete("claude", [{"role": "user", "content": "hi"}], 16, post=boom)
        self.assertNotIn(FAKE, str(e.exception))


if __name__ == "__main__":
    unittest.main()
