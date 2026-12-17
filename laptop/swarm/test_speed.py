"""Speed plan (research/SWARM_SPEED_RESEARCH.md): the worker's speculative-decoding and parallel flags, the router
preset, the tune script's clock nodes and restore file, and tune.py's conf helpers. Runs the real shell functions
with a POSIX sh against a fake /data/geeg and /sys."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import tune

HERE = Path(__file__).resolve().parent
WORKER = HERE / "worker" / "geeg-worker.sh"
TUNE = HERE / "worker" / "geeg-tune.sh"
SH = shutil.which("sh")


def run(script: Path, body: str, env: dict) -> str:
    e = dict(os.environ, GEEG_TEST="1", **env)
    out = subprocess.run([SH, "-c", f". {script}\n{body}"], env=e, capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return out.stdout


@unittest.skipUnless(SH, "needs a POSIX sh")
class WorkerFlags(unittest.TestCase):
    def setUp(self):
        self.g = Path(tempfile.mkdtemp())
        (self.g / "models").mkdir()
        (self.g / "models" / "small.gguf").write_text("x")

    def tearDown(self):
        shutil.rmtree(self.g)

    def flags(self, conf: str) -> dict:
        out = run(WORKER, f"CTX=4096; PARALLEL=1; SPEC=''; DRAFT=''; SPEC_N=3; MODEL=main.gguf; {conf}\n"
                          "speed_setup; echo \"CTXALL=$CTXALL\"; echo \"SP=$SP\"; echo \"PARALLEL=$PARALLEL\"; "
                          "echo ---; router_ini", {"G": str(self.g)})
        head, ini = out.split("---\n")
        d = dict(l.split("=", 1) for l in head.splitlines())
        d["ini"] = ini
        return d

    def test_default_is_unchanged(self):
        d = self.flags("")
        self.assertEqual(d["SP"], "")
        self.assertEqual(d["CTXALL"], "4096")
        self.assertEqual(d["ini"], "version = 1\n[main]\nload-on-startup = true\n")

    def test_ngram_only(self):
        d = self.flags("SPEC=ngram-mod")
        self.assertEqual(d["SP"], "--spec-type ngram-mod --spec-draft-n-max 3")
        self.assertIn("[*]\nspec-type = ngram-mod\n", d["ini"])
        self.assertNotIn("model-draft", d["ini"])

    def test_draft_goes_to_main_model_only(self):
        d = self.flags("SPEC=ngram-mod; DRAFT=small.gguf; SPEC_N=4")
        self.assertEqual(d["SP"], f"--spec-type draft-simple,ngram-mod --spec-draft-n-max 4 -md {self.g}/models/small.gguf")
        main = d["ini"].split("[main]\n", 1)[1]
        self.assertIn(f"model-draft = {self.g}/models/small.gguf", main)
        self.assertIn("spec-type = draft-simple,ngram-mod", main)
        star = d["ini"].split("[main]")[0]
        self.assertNotIn("model-draft", star)   # the coder never gets the draft
        self.assertNotIn("draft-simple", star)

    def test_missing_draft_is_dropped(self):
        d = self.flags("DRAFT=gone.gguf")
        self.assertEqual(d["SP"], "")
        self.assertNotIn("model-draft", d["ini"])

    def test_parallel_multiplies_context_and_is_bounded(self):
        self.assertEqual(self.flags("PARALLEL=2")["CTXALL"], "8192")
        d = self.flags("PARALLEL=9")
        self.assertEqual((d["PARALLEL"], d["CTXALL"]), ("1", "4096"))

    def test_bad_spec_n_falls_back(self):
        self.assertIn("--spec-draft-n-max 3", self.flags("SPEC=ngram-mod; SPEC_N=abc")["SP"])


@unittest.skipUnless(SH, "needs a POSIX sh")
class TuneClocks(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.sys = self.root / "sys"
        for c in range(8):
            f = self.sys / f"devices/system/cpu/cpu{c}/cpufreq"
            f.mkdir(parents=True)
            (f / "scaling_min_freq").write_text("300000\n")
            (f / "cpuinfo_max_freq").write_text(f"{2000000 + c}\n")
        for name, lo, hi in (("soc:qcom,cpubw", "762", "13763"), ("soc:qcom,memlat-cpu4", "100", "1804"),
                             ("5000000.qcom,kgsl-3d0", "257", "710"), ("soc:qcom,mincpubw", "1", "2")):
            d = self.sys / "class/devfreq" / name
            d.mkdir(parents=True)
            (d / "min_freq").write_text(lo + "\n")
            (d / "max_freq").write_text(hi + "\n")
        self.t = self.root / "tune"
        self.t.mkdir()
        self.g = self.root / "geeg"
        self.g.mkdir()

    def tearDown(self):
        shutil.rmtree(self.root)

    def sh(self, body: str, mask="f0") -> str:
        return run(TUNE, f"BIGMASK={mask}; CLOCKS=1\n{body}", {"G": str(self.g), "T": str(self.t), "SYS": str(self.sys)})

    def val(self, rel: str) -> str:
        return (self.sys / rel).read_text().strip()

    def test_nodes_follow_mask_and_skip_gpu(self):
        nodes = [l.split()[0] for l in self.sh("clock_nodes", mask="c0").splitlines()]
        cpus = [n for n in nodes if "/cpu/" in n]
        self.assertEqual([Path(n).parent.parent.name for n in cpus], ["cpu6", "cpu7"])
        self.assertTrue(any("cpubw" in n for n in nodes) and any("memlat" in n for n in nodes))
        self.assertFalse(any("kgsl" in n or "mincpubw" in n for n in nodes))

    def test_max_then_restore(self):
        self.sh("clocks_max")
        self.assertEqual(self.val("devices/system/cpu/cpu4/cpufreq/scaling_min_freq"), "2000004")
        self.assertEqual(self.val("devices/system/cpu/cpu0/cpufreq/scaling_min_freq"), "300000")   # little core
        self.assertEqual(self.val("class/devfreq/soc:qcom,cpubw/min_freq"), "13763")
        self.assertEqual(self.val("class/devfreq/5000000.qcom,kgsl-3d0/min_freq"), "257")          # GPU untouched
        self.sh("clocks_max")   # a second "work" must not overwrite the saved first values
        self.sh("clocks_restore")
        self.assertEqual(self.val("devices/system/cpu/cpu4/cpufreq/scaling_min_freq"), "300000")
        self.assertEqual(self.val("class/devfreq/soc:qcom,cpubw/min_freq"), "762")

    def test_off_does_nothing(self):
        run(TUNE, "BIGMASK=f0; CLOCKS=0; clocks_max", {"G": str(self.g), "T": str(self.t), "SYS": str(self.sys)})
        self.assertEqual(self.val("devices/system/cpu/cpu4/cpufreq/scaling_min_freq"), "300000")
        self.assertFalse((self.t / "clocks.orig").exists())


class ConfHelpers(unittest.TestCase):
    def test_conf_value_and_set(self):
        text = 'BIGMASK="f0"\nCLOCKS=0\nNICE=-10\n'
        self.assertEqual(tune.conf_value(text, "BIGMASK"), "f0")
        self.assertEqual(tune.conf_value(text, "MISSING"), "")
        new = tune.set_conf(text, "CLOCKS", "1")
        self.assertEqual(tune.conf_value(new, "CLOCKS"), "1")
        self.assertEqual(new.count("CLOCKS="), 1)
        self.assertIn('BIGMASK="f0"', new)


if __name__ == "__main__":
    unittest.main()


class HeatLimit(unittest.TestCase):
    """Step B: the phone's HEAT_CPU_C moves only the CPU limit; battery stays 45 C; coordinator and testfarm agree."""
    def test_coordinator_reads_phone_limit(self):
        import coordinator as c
        v = c.parse_vitals("c=93000 b=300 m=900000 h=95")
        self.assertEqual(v["cpu_hot"], 95.0)
        self.assertFalse(c.is_cooling(v, False))
        self.assertTrue(c.is_cooling(dict(v, cpu_c=95.0), False))
        self.assertTrue(c.is_cooling(dict(v, cpu_c=82.0), True))     # resumes 15 C under its own limit
        self.assertFalse(c.is_cooling(dict(v, cpu_c=79.0), True))
        self.assertTrue(c.is_cooling(dict(v, batt_c=45.0), False))   # battery limit unchanged

    def test_no_or_bad_limit_keeps_85(self):
        import coordinator as c
        for out in ("c=86000 b=300 m=900000 h=", "c=86000 b=300 m=900000 h=150", "c=86000 b=300 m=900000"):
            v = c.parse_vitals(out)
            self.assertNotIn("cpu_hot", v)
            self.assertTrue(c.is_cooling(v, False))

    def test_testfarm_follows_coordinator(self):
        import testfarm as t
        base = {"state": "device", "busy": False, "batt_level": 90, "batt_c": 30, "serial": "x-heat"}
        self.assertIsNone(t.eligible(dict(base, cpu_c=92, cooling=0)))
        self.assertEqual(t.eligible(dict(base, cpu_c=60, cooling=1)), "hot")
        self.assertEqual(t.eligible(dict(base, cpu_c=60, cooling=0, batt_c=46)), "hot")
        self.assertEqual(t.eligible(dict(base, serial="y-heat", cpu_c=86)), "hot")   # no coordinator value: old rule


@unittest.skipUnless(SH, "needs a POSIX sh")
class WorkerHeatLine(unittest.TestCase):
    def test_guard_reads_heat_line(self):
        text = WORKER.read_text()
        self.assertIn('[ "$C" -ge $((HC * 1000)) ]', text)
        self.assertIn('[ "$B" -ge 450 ]', text)
        g = Path(tempfile.mkdtemp())
        try:
            (g / "serve.conf").write_text('MODEL=a.gguf\nHEAT_CPU_C="95"\n')
            line = next(l for l in text.splitlines() if l.strip().startswith("HC=$(sed"))
            out = subprocess.run([SH, "-c", f"G={g}\n{line.strip()}\necho $HC"], capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), "95")
        finally:
            shutil.rmtree(g)


class ProfileLoopWithoutCoreCtl(unittest.TestCase):
    def test_clocks_run_without_core_ctl(self):
        """P7 trial: the Pixel 4 has no core_ctl, so the work/idle loop (and with it the clocks) never ran."""
        text = TUNE.read_text()
        self.assertIn('if { [ -n "$CORECTL_CPU" ] || [ "$CLOCKS" = 1 ]; } && [ "${PROFILE:-on}" != off ]; then', text)
        self.assertIn('CC=/dev/null; [ -n "$CORECTL_CPU" ] && CC=', text)
