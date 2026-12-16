"""Guard (N2): the split tests must never write into the real roots (C:\\Geeg, C:\\Geeg\\split\\jobs, the Discord
outbox). A live Windows run of the suite once left 10 j-<stamp>-* job folders of "fake" models in C:\\Geeg\\split\\jobs:
a test reached splitrun.default_job_dir without a temp root. On Linux the default root resolves to a temp folder, so
such a leak is silent here; this test makes it loud by pointing every default root at a sentinel folder, running
the split test modules in a child process, and asserting nothing was written there."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

# The modules that reach splitrun / splitarms / autoloop / devtasks. test_split_app.py and test_laptop_app.py take
# ~20 s together and set their own GEEG_SPLIT_ROOT temp folders; they are left out to keep this guard fast.
MODULES = ["test_split_devtasks", "test_split_splitarms", "test_split_splitrun", "test_split_autoloop",
           "test_split_fixes_pipeline", "test_split_devloop", "test_split_adapters", "test_split_plan",
           "test_split_splitlog", "test_split_scheduler", "test_split_verify", "test_split_merge",
           "test_split_contract", "test_split_intake", "test_split_codeops", "test_split_models",
           "test_split_registry", "test_split_ladder", "test_swarm_safety", "test_worker_schemas",
           "test_lessonpool", "test_scorecard2", "test_teacher2", "test_trainlog"]


def written(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []


@unittest.skipIf(os.environ.get("GEEG_NOLEAK_CHILD"), "already inside the guard's child run")
class NoLeakTest(unittest.TestCase):
    def test_split_tests_write_nothing_to_the_default_roots(self):
        sent = Path(tempfile.mkdtemp(prefix="geeg-noleak-"))
        try:
            tmp = sent / "tmp"
            tmp.mkdir()
            env = dict(os.environ, GEEG_ROOT=str(sent / "root"), GEEG_SPLIT_ROOT=str(sent / "split"),
                       GEEG_DISCORD_OUTBOX=str(sent / "outbox"), GEEG_ROLES=str(sent / "roles.json"),
                       TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp), GEEG_NOLEAK_CHILD="1")
            mods = [m for m in MODULES if (HERE / f"{m}.py").exists()]
            r = subprocess.run([sys.executable, "-m", "unittest", "-q", *mods], cwd=str(HERE), env=env,
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            for name in ("root", "split", "outbox"):
                self.assertEqual(written(sent / name), [], f"a test wrote into the default {name} root")
            # splitrun.default_job_dir's off-laptop fallback (<temp>/geeg-split/jobs) counts as a leak too
            self.assertEqual(written(tmp / "geeg-split"), [])
            self.assertFalse((sent / "roles.json").exists())
        finally:
            shutil.rmtree(sent, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
