"""Run from the clean repository root with HERMES_SDK_CHECKOUT at the reviewed Git revision."""

import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from collections import Counter
from pathlib import Path


class TestKanbanSdk(unittest.TestCase):
    def test_strict_package_matches_reviewed_dependencies(self) -> None:
        host = Path(os.environ["HERMES_SDK_CHECKOUT"]).resolve()
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            package = root / "factonio"
            archive = root / "package.tar"
            subprocess.run(["git", "archive", "--output", archive, head], check=True)
            with tarfile.open(archive) as source:
                source.extractall(package, filter="data")
            baseline = json.loads((package / "tools/sdk_advisory_baseline.json").read_text(encoding="utf-8"))
            self.assertEqual(subprocess.check_output(["git", "-C", host, "rev-parse", "HEAD"], text=True).strip(),
                             baseline["hermes_revision"])
            self.assertFalse(subprocess.check_output(["git", "-C", host, "status", "--porcelain"]))
            home = root / "home"
            for path in (home / ".hermes", root / "workspaces", root / "tmp"):
                path.mkdir(parents=True)
            env = dict(os.environ, HOME=str(home), HERMES_HOME=str(home / ".hermes"), TMPDIR=str(root / "tmp"),
                       HERMES_KANBAN_DB=str(home / ".hermes/kanban.db"), HERMES_DISABLE_LAZY_INSTALLS="1",
                       HERMES_KANBAN_WORKSPACES_ROOT=str(root / "workspaces"), XDG_CACHE_HOME=str(home / ".cache"),
                       PYTHONPATH=str(host), PYTHONDONTWRITEBYTECODE="1")
            origins = subprocess.check_output([sys.executable, "-B", "-c", "import hermes_cli, hermes_sdk; "
                                               "print(hermes_cli.__file__); print(hermes_sdk.__file__)"],
                                              cwd=root, env=env, text=True).splitlines()
            self.assertEqual(len(origins), 2)
            for origin in origins:
                self.assertTrue(Path(origin).resolve().is_relative_to(host), origin)
            run = subprocess.run([sys.executable, "-B", "-m", "hermes_cli.main", "plugins", "validate", str(package),
                                  "--json", "--require-sdk"], cwd=root, env=env, text=True, capture_output=True)
            self.assertEqual(run.returncode, 1, run.stderr)
            result = json.loads(run.stdout)
            self.assertIs(result["ok"], False)
            checks = result["checks"]
            self.assertFalse(Counter(baseline["checks"]) - Counter(c["name"] for c in checks if c["ok"] is True))
            found: Counter[str] = Counter()
            for row in checks:
                if row["name"] != "Python SDK":
                    self.assertIs(row["ok"], True, row)
                    continue
                self.assertIs(row["ok"], False, row)
                key = re.sub(r"(\.py):\d+\b", r"\1", row["detail"]).replace(str(package), "<package>")
                found[key] += 1
            reviewed = Counter(baseline["sdk_findings"])
            if found != reviewed:
                self.fail(f"{found.total()} SDK findings vs {reviewed.total()} reviewed: "
                          f"extra={dict(found - reviewed)}, missing={dict(reviewed - found)}")


if __name__ == "__main__":
    unittest.main()
