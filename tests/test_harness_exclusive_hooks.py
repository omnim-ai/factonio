"""Schema-v3 hook ``exclusive``: strict-boolean, v3-only validation (`harness/schema.py`), solo scheduling under
parallel hooks (`runtime.hook_schedule` / `run_harness_hooks`, real hook timestamps), session-failure stops, and
neutrality to the owner approval digest and gate loosening."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _make_repo, approval_stub, fake_env_runner, start_approval_stub

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.ports import EnvRunnerError
from factonio.harness import runtime as hr
from factonio.harness import schema as hs
from tests.test_harness_v3_and_migrate import MISE, _py, _report_hook, _runtime_repo, _v2, _v3


def setUpModule() -> None:
    start_approval_stub()


TIMED_HOOK = """import pathlib, sys, time
logs, me, partner = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
(logs / (me + ".start")).write_text(repr(time.time()))
deadline = time.time() + 10
while partner != "-" and not (logs / (partner + ".start")).exists() and time.time() < deadline:
    time.sleep(0.02)
time.sleep(0.2)
(logs / (me + ".end")).write_text(repr(time.time()))
sys.exit(0 if partner == "-" or (logs / (partner + ".start")).exists() else 1)
"""


class TestExclusiveHooks(unittest.TestCase):
    """Schema-v3 ``exclusive`` hooks run alone under parallel hooks, and are neutral to approval and the gate."""

    def _repo(self, home: Path) -> tuple[Path, str]:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        res = bootstrap_verify_harness(str(repo), hooks=[{"name": "arch", "kind": "architecture", "command": "true"},
                                                         {"name": "props", "kind": "property_test", "command": "true"}])
        self.assertTrue(res["written"], res)
        return repo, _commit_all(repo, "harness")

    @staticmethod
    def _set_hooks(repo: Path, hooks: list[dict[str, Any]]) -> dict[str, Any]:
        path = repo / ".factonio" / "harness.json"
        manifest = {**json.loads(path.read_text(encoding="utf-8")), "hooks": hooks}
        path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return manifest

    def test_hook_schedule(self) -> None:
        from factonio.harness.runtime import hook_schedule

        hooks = [{"name": "p"}, {"exclusive": True}, {"exclusive": False}, {"exclusive": True}, {"exclusive": 1}]
        self.assertEqual(hook_schedule(hooks, False), [(0,), (1,), (2,), (3,), (4,)])
        self.assertEqual(hook_schedule(hooks, True), [(1,), (3,), (0, 2, 4)])
        self.assertEqual(hook_schedule(hooks[:2], True), [(1,), (0,)])
        self.assertEqual(hook_schedule([hooks[1], hooks[3]], True), [(0,), (1,)])
        self.assertEqual(hook_schedule([hooks[0], hooks[2]], True), [(0, 1)])
        self.assertEqual((hook_schedule([], True), hook_schedule([], False)), ([], []))

    def test_exclusive_hooks_run_alone_first_while_the_others_still_pool(self) -> None:
        from factonio.harness import run_harness_hooks

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home)
            logs, script = home / "logs", home / "timed.py"
            logs.mkdir()
            script.write_text(TIMED_HOOK, encoding="utf-8")

            def hook(name: str, partner: str, exclusive: bool) -> dict[str, Any]:
                return {"name": name, "kind": "custom", "command": [sys.executable, str(script), str(logs), name,
                                                                     partner], "exclusive": exclusive}

            # `pool-a` / `pool-b` each pass only once the other started: they must still run concurrently.
            hooks = [hook("pool-a", "pool-b", False), hook("solo-1", "-", True), hook("pool-b", "pool-a", False),
                     hook("solo-2", "-", True)]
            self._set_hooks(repo, hooks)
            with mock.patch("os.cpu_count", return_value=8):
                res = run_harness_hooks(repo, parallel_hooks=True)
            self.assertTrue(res["ok"], res)
            self.assertEqual([r["name"] for r in res["results"]], ["pool-a", "solo-1", "pool-b", "solo-2"])
            span = {h["name"]: tuple(float((logs / f"{h['name']}.{e}").read_text()) for e in ("start", "end"))
                    for h in hooks}
            for solo in ("solo-1", "solo-2"):
                for other, (start, end) in span.items():
                    if other != solo:
                        with self.subTest(solo=solo, other=other):
                            self.assertTrue(end <= span[solo][0] or start >= span[solo][1], span)
            self.assertLessEqual(span["solo-1"][1], span["solo-2"][0])
            self.assertLessEqual(span["solo-2"][1], min(span["pool-a"][0], span["pool-b"][0]))

    def test_exclusive_is_neutral_to_the_approval_digest_and_the_gate(self) -> None:
        from factonio.harness import approval as ha
        from factonio.harness import detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, base = self._repo(home)
            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            hooks, digest = manifest["hooks"], ha.compute_harness_command_digest(manifest)[0]
            for variant in ({"exclusive": True}, {"exclusive": False}):
                with self.subTest(variant=variant):
                    live = self._set_hooks(repo, [{**hooks[0], **variant}, {**hooks[1], **variant}])
                    self.assertEqual(ha.compute_harness_command_digest(live)[0], digest)
                    gate = detect_harness_gate_loosening(repo, base)
                    self.assertEqual((gate["loosened"], gate["findings"]), (False, []), gate)
            self._set_hooks(repo, [{**hooks[0], "exclusive": True}, hooks[1]])
            exclusive_base = _commit_all(repo, "exclusive arch")
            self._set_hooks(repo, hooks)
            gate = detect_harness_gate_loosening(repo, exclusive_base)
            self.assertEqual((gate["loosened"], gate["findings"]), (False, []), gate)


class TestExclusiveHookSchema(unittest.TestCase):
    """Schema-v3 hook ``exclusive``: a boolean that normalizes away when false, refused outside schema v3."""

    PLAIN = {"name": "plain", "kind": "custom", "command": "x"}

    def test_exclusive_is_a_boolean_kept_only_when_true(self) -> None:
        hooks = [self.PLAIN, {**self.PLAIN, "name": "solo", "exclusive": True},
                 {**self.PLAIN, "name": "off", "exclusive": False}]
        self.assertEqual(hs.validate_manifest(_v3(hooks=hooks)), [])
        plain, solo, off = hs.validate_hooks(hooks)
        self.assertEqual(solo, {"name": "solo", "kind": "custom", "command": "x", "optional": False, "exclusive": True})
        self.assertEqual(json.dumps(off), json.dumps({**plain, "name": "off"}))
        self.assertNotIn("exclusive", plain)
        for bad in (None, 1, 0, "true", "false", [], {}, 1.0):
            with self.subTest(bad=bad):
                errors = hs.validate_manifest(_v3(hooks=[self.PLAIN, {**self.PLAIN, "name": "b", "exclusive": bad}]))
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("hooks[1].exclusive must be a boolean", errors[0])
                with self.assertRaisesRegex(ValueError, r"^hooks\[0\]\.exclusive must be a boolean$"):
                    hs.validate_hooks([{**self.PLAIN, "exclusive": bad}])

    def test_exclusive_is_schema_v3_only(self) -> None:
        hint = f"requires a schema_version 3 harness.json ({hs.MIGRATE_HINT})"
        for value in (True, False):
            with self.subTest(value=value):
                hooks = [self.PLAIN, {**self.PLAIN, "name": "solo", "exclusive": value}]
                self.assertEqual(hs.validate_manifest(_v2(hooks=hooks), allow_legacy_v2=True),
                                 [f"harness.json hooks[1].exclusive {hint}"])
                self.assertEqual(hs.validate_manifest(_v2(hooks=json.dumps(hooks)), allow_legacy_v2=True),
                                 [f"harness.json hooks[1].exclusive {hint}"])
                with self.assertRaises(ValueError):
                    hs.migrate_manifest(_v2(hooks=hooks))
        both = {**_report_hook(), "exclusive": True}
        self.assertEqual(hs.hook_report_version_errors(None, [both]),
                         [f"hooks[0].report {hint}", f"hooks[0].exclusive {hint}"])
        self.assertEqual(hs.hook_report_version_errors({"schema_version": 3}, [both]), [])
        for manifest, errors in ((None, 1), (_v2(), 1), (_v3(), 0)):
            with self.subTest(manifest=manifest):
                info = {"present": True, "hooks": [{**self.PLAIN, "exclusive": True}], "manifest": manifest}
                self.assertEqual(hr.verify_md_hook_errors(info), [f"verify.md hooks[0].exclusive {hint}"] * errors)
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            with self.assertRaisesRegex(ValueError, r"^hooks\[0\]\.exclusive requires a schema_version 3"):
                hr.selected_hooks(repo, [{**self.PLAIN, "exclusive": True}], None, _v2())
            self.assertIs(hr.selected_hooks(repo, [{**self.PLAIN, "exclusive": True}], None, _v3())[0]["exclusive"],
                          True)


class TestExclusiveSessionFailure(unittest.TestCase):
    """A session failure stops every queued hook, exclusive or pooled, from starting."""

    def test_a_session_failure_stops_queued_exclusive_and_pooled_hooks(self) -> None:
        from factonio.harness import run_harness_hooks

        def hook(name: str, exclusive: bool) -> dict[str, Any]:
            return {"name": name, "kind": "architecture", "command": _py("pass"), "exclusive": exclusive}

        real, started = hr._execute_hook, []

        def execute(entry: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
            started.append(entry["name"])
            if entry["name"] == "b":
                raise EnvRunnerError("runner died")
            return real(entry, *args, **kwargs)

        # `b` fails as an exclusive hook (later exclusive and pooled hooks never start) and as a pooled one.
        cases = (([hook("p", False), hook("a", True), hook("b", True), hook("c", True), hook("q", False)],
                  ["a", "b"], ["a"]),
                 ([hook("a", True), hook("b", False), hook("c", False), hook("d", False)], ["a", "b"], ["a"]))
        for hooks, want_started, want_results in cases:
            started.clear()
            with self.subTest(hooks=[h["name"] for h in hooks]), isolated_hermes_home() as home:
                repo = _runtime_repo(home, home / "m", MISE, setup=False)
                with approval_stub(), fake_env_runner(), mock.patch.object(hr, "_execute_hook", execute), \
                        mock.patch.object(hr.os, "cpu_count", return_value=1):  # one worker: a deterministic queue
                    res = run_harness_hooks(repo, hooks=hooks, parallel_hooks=True)
                self.assertEqual(started, want_started)
                self.assertEqual(([r["name"] for r in res["results"]], res["ok"]), (want_results, False))
                self.assertEqual(res["error"], hr.SESSION_FAILED_ERROR.format("runner died"))


if __name__ == "__main__":
    unittest.main()
