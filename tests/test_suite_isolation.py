"""Every test process isolates itself from its caller: a Kanban worker runs the suite as CI does."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests._env import PLUGIN_ROOT, unfenced_temp_root

_PROBE = """
import json, os, tempfile
import tests
from tests._env import isolated_hermes_home
import factonio
with isolated_hermes_home(stores=True) as home:
    stores = sorted(p.name for p in home.rglob("*.db"))
env = {k: v for k, v in os.environ.items() if k.startswith("HERMES_") or k in ("HOME", "TMPDIR")}
print(json.dumps({"env": env, "stores": stores, "temp": tempfile.gettempdir(), "factonio": factonio.__file__}))
"""


def _within(path: str, root: Path) -> bool:
    resolved = Path(path).resolve()
    return resolved == root.resolve() or root.resolve() in resolved.parents


class TestSuiteIsolation(unittest.TestCase):
    def _probe(self, extra: dict[str, str]) -> tuple[dict, dict[str, str]]:
        env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
        env.update(extra)
        caller = dict(env)
        proc = subprocess.run([sys.executable, "-c", _PROBE], cwd=PLUGIN_ROOT, env=env, capture_output=True,
                              text=True, timeout=120, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(env, caller)  # the caller's environment is never edited
        return json.loads(proc.stdout.strip().splitlines()[-1]), env

    def test_worker_context_is_dropped_and_homes_are_disposable(self):
        with tempfile.TemporaryDirectory() as tmp:
            user = Path(tmp) / "user"
            real = user / ".hermes"
            profile = real / "profiles" / "factonio"
            scratch = profile / "cache" / "scratch"
            scratch.mkdir(parents=True)
            (user / ".cache").mkdir()
            out, _ = self._probe({
                "HOME": str(user), "HERMES_HOME": str(profile), "TMPDIR": str(scratch),
                "HERMES_DELEGATED_CHILD_CONTEXT": str(real), "HERMES_KANBAN_TASK": "t_probe",
                "HERMES_KANBAN_WORKSPACE": str(user / "ws"), "HERMES_PROFILE": "factonio",
                "HERMES_KANBAN_DB": str(real / "kanban.db"), "HERMES_SESSION_ID": "s",
            })
            env = out["env"]
            self.assertEqual(sorted(env), ["HERMES_HOME", "HOME", "TMPDIR"])
            self.assertEqual(env["HERMES_HOME"], str(Path(env["HOME"]) / ".hermes"))
            for key in ("HOME", "TMPDIR"):
                self.assertFalse(_within(env[key], real), (key, env[key]))
            self.assertFalse(_within(out["temp"], real))
            self.assertEqual(out["stores"], ["kanban.db", "trail.db"])  # fixture stores open read-write
            self.assertTrue(_within(out["factonio"], PLUGIN_ROOT / "src"))
            self.assertEqual(sorted(p.name for p in real.rglob("*")), ["cache", "factonio", "profiles", "scratch"])
            self.assertFalse(Path(env["HOME"]).parent.exists())  # removed at exit

    def test_missing_tmpdir_under_hermes_root_is_redirected(self):
        with tempfile.TemporaryDirectory() as tmp:
            user = Path(tmp) / "user"
            real = user / ".hermes"
            (real / "profiles" / "factonio").mkdir(parents=True)
            missing = real / "profiles" / "factonio" / "cache" / "scratch"
            out, _ = self._probe({"HOME": str(user), "HERMES_HOME": str(real / "profiles" / "factonio"),
                                  "TMPDIR": str(missing)})
            self.assertNotEqual(out["env"]["TMPDIR"], str(missing))
            for path in (out["env"]["TMPDIR"], out["temp"], out["env"]["HOME"]):
                self.assertFalse(_within(path, real), path)
            self.assertFalse(missing.exists())

    @unittest.skipIf(os.geteuid() == 0, "root writes into a read-only directory")
    def test_read_only_cache_falls_back_and_import_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            user = Path(tmp) / "user"
            real = user / ".hermes"
            scratch = real / "profiles" / "factonio" / "cache" / "scratch"
            scratch.mkdir(parents=True)
            cache = user / ".cache"
            cache.mkdir()
            cache.chmod(0o555)
            try:
                out, _ = self._probe({"HOME": str(user), "HERMES_HOME": str(real / "profiles" / "factonio"),
                                      "TMPDIR": str(scratch)})
            finally:
                cache.chmod(0o755)
            for path in (out["env"]["TMPDIR"], out["temp"], out["env"]["HOME"]):
                self.assertFalse(_within(path, real), path)
                self.assertFalse(_within(path, cache), path)
            self.assertEqual(os.listdir(cache), [])
            self.assertFalse(Path(out["env"]["HOME"]).parent.exists())  # removed at exit

    @unittest.skipIf(os.geteuid() == 0, "root writes to a read-only directory")
    def test_a_fenced_temp_root_skips_a_cache_it_cannot_write(self):
        shared, real_dir, real_access = ("/var/tmp", "/tmp"), Path.is_dir, os.access
        usable = list(shared)
        with tempfile.TemporaryDirectory() as tmp:
            home, fenced = Path(tmp) / "home", Path(tmp) / "fenced"
            cache = home / ".cache"
            cache.mkdir(parents=True)
            fenced.mkdir()
            with mock.patch.dict(os.environ, {"HOME": str(home), "HERMES_DELEGATED_CHILD_CONTEXT": str(fenced)}), \
                    mock.patch.object(tempfile, "tempdir", str(fenced)):
                self.assertEqual(unfenced_temp_root(), cache)
                cache.chmod(0o500)
                try:
                    # both shared directories usable, then only the last, whatever this host allows
                    with mock.patch.object(Path, "is_dir", lambda p: str(p) in usable or real_dir(p)), \
                            mock.patch.object(os, "access", lambda p, mode: str(p) in usable if str(p) in shared
                                              else real_access(p, mode)):
                        self.assertEqual(unfenced_temp_root(), Path("/var/tmp"))
                        usable.remove("/var/tmp")
                        self.assertEqual(unfenced_temp_root(), Path("/tmp"))
                finally:
                    cache.chmod(0o700)

    def test_ci_environment_keeps_its_temp_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, _ = self._probe({"HOME": str(Path(tmp) / "runner"), "TMPDIR": tmp})
            self.assertTrue(_within(out["env"]["HOME"], Path(tmp)))
            self.assertEqual(out["env"]["TMPDIR"], tmp)
            self.assertEqual(sorted(out["env"]), ["HERMES_HOME", "HOME", "TMPDIR"])
            self.assertEqual(os.listdir(tmp), [])


if __name__ == "__main__":
    unittest.main()
