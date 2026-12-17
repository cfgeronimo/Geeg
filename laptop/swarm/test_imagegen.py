"""The image maker: the laptop model steps aside, the picture is checked, a flat frame is drawn again."""
import os
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

import imagegen


def png(w, h, flat=False):
    rows = b"".join(b"\x00" + (bytes([40, 40, 40]) * w if flat else bytes((x * 7 + y * 13 + i * 50) % 256 for x in range(w) for i in range(3)))
                    for y in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


class FakeTool:
    def __init__(self, *frames):
        self.frames, self.cmds = list(frames), []

    def __call__(self, cmd, **kw):
        self.cmds.append(cmd)
        f = self.frames.pop(0)
        out, w, h = cmd[cmd.index("-o") + 1], int(cmd[cmd.index("-W") + 1]), int(cmd[cmd.index("-H") + 1])
        if f != "none":
            Path(out).write_bytes(png(w, h, f == "flat"))
        return type("R", (), {"returncode": 0 if f == "good" else 1, "stdout": "", "stderr": "CUDA out of memory"})()


class ImagesTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.conf = {"on": True, "exe": "sd-cli.exe", "model": "z.gguf", "vae": "ae.sft", "llm": "q.gguf", "name": "Z-Image Turbo"}
        self.log = []

    def images(self, tool, exists=lambda p: True):
        return imagegen.Images(lambda: self.conf, self.conf.update, lambda: self.log.append("aside"), lambda: self.log.append("back"),
                               run=tool, exists=exists)

    def test_png_check(self):
        self.assertEqual(imagegen.png_info(png(64, 48)), {"w": 64, "h": 48, "flat": False})
        self.assertTrue(imagegen.png_info(png(64, 48, True))["flat"])
        self.assertIsNone(imagegen.png_info(b"not a png"))

    def test_draws_with_the_laptop_model_aside(self):
        tool = FakeTool("good")
        r = self.images(tool).draw("a red bicycle", self.dir, "wide")
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["w"], r["h"], r["file"], r["by"]), (1024, 576, "picture.png", "Z-Image Turbo"))
        self.assertEqual(self.log, ["aside", "back"])
        cmd = tool.cmds[0]
        self.assertEqual(cmd[cmd.index("-p") + 1], "a red bicycle")
        self.assertIn("--offload-to-cpu", cmd)

    def test_flat_frame_is_drawn_again_and_failure_is_said(self):
        r = self.images(FakeTool("flat", "good")).draw("x", self.dir)
        self.assertTrue(r["ok"])
        self.assertEqual((r["tries"], r["file"]), (2, "picture-2.png"))
        r = self.images(FakeTool("flat", "none")).draw("x", self.dir / "b")
        self.assertFalse(r["ok"])
        self.assertTrue(any("CUDA out of memory" in p for p in r["problems"]))
        self.assertEqual(self.log, ["aside", "back", "aside", "back"])      # the laptop model always comes back

    def test_the_model_comes_back_when_the_tool_breaks(self):
        def boom(cmd, **kw):
            raise OSError("missing dll")
        r = self.images(boom).draw("x", self.dir)
        self.assertFalse(r["ok"])
        self.assertEqual(self.log, ["aside", "back"])

    def test_not_installed_or_off(self):
        im = self.images(FakeTool(), exists=lambda p: False)
        self.assertEqual(im.missing(), ["exe", "model", "vae", "llm"])
        self.assertFalse(im.ready())
        with self.assertRaises(RuntimeError):
            im.draw("x", self.dir)
        self.conf["on"] = False
        self.assertFalse(self.images(FakeTool()).ready())

    def test_one_file_model_drops_vae_and_llm_flags(self):
        self.conf.update(vae="", llm="")
        tool = FakeTool("good")
        self.images(tool).draw("x", self.dir)
        self.assertNotIn("--vae", tool.cmds[0])
        self.assertNotIn("--llm", tool.cmds[0])

    def test_settings_are_clamped(self):
        st = self.images(FakeTool()).set({"w": 5000, "h": 500, "steps": 0, "on": False, "args": ["{exe}", "-o", "{out}"]})
        self.assertEqual((st["w"], st["h"], st["steps"], st["on"]), (1536, 496, 1, False))


if __name__ == "__main__":
    unittest.main()
