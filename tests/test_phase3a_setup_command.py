"""Opt-in schema-v2 `setup_command` / `setup_timeout`: pure validation, Phase 3a ephemeral worktree execution
(before Doctor / hooks / CQS, fail fast), the `setup` receipt, read-only `check` / `audit` / summary and
`init --force` preservation."""

from __future__ import annotations

import json
import math
import os
import sys
import unittest
from pathlib import Path
from typing import Any, Optional

from tests._env import isolated_hermes_home
from tests.test_blackbox_layer_a import _harnessed_repo
from tests.test_verify_harness import _commit_all, _git, _write

TENANT = "t-setup"
PY = sys.executable
SKIPPED = {"ran": False, "status": "skipped", "ok": True, "exit_code": None, "timed_out": False, "duration_s": 0.0}
INVALID_COMMANDS: tuple[Any, ...] = (
    None, "pip install -r requirements.txt", True, 3, 1.5, {"argv": ["true"]}, [], ["true", 1], ["true", None],
    [""], ["   "], ["true", "\t\n"], ["tr\x00ue"], [["true"]], ["true", "\ud800"],
)
INVALID_TIMEOUTS: tuple[Any, ...] = (None, True, False, "300", [300], 0, -1, 0.0, -0.5, math.nan, math.inf, -math.inf,
                                     1800.0001, 1801)


def _manifest(repo: Path) -> Path:
    return repo / ".factonio" / "harness.json"


def _edit_manifest(repo: Path, **fields: Any) -> None:
    path = _manifest(repo)
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(fields)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _setup_repo(home: Path, *, hooks: Optional[list[dict[str, Any]]] = None, files: Optional[dict[str, str]] = None,
                **fields: Any) -> tuple[Path, str]:
    """``(repo, head_sha)``: a harnessed ``main`` (= ``origin/main``) whose manifest carries ``fields`` (and extra
    ``hooks`` and ``files``), plus a ``feat`` branch touching ``svc/core.py``; the checkout stays on ``main``."""
    repo = _harnessed_repo(home)
    data = json.loads(_manifest(repo).read_text(encoding="utf-8"))
    _edit_manifest(repo, hooks=[*data["hooks"], *(hooks or [])], **fields)
    for rel, text in (files or {}).items():
        _write(repo, rel, text)
    if _git(repo, "status", "--porcelain"):
        _commit_all(repo, "setup fields")
    _git(repo, "update-ref", "refs/remotes/origin/main", _git(repo, "rev-parse", "HEAD"))
    _git(repo, "checkout", "-q", "-b", "feat")
    _write(repo, "svc/core.py", "X = 1\n")
    head = _commit_all(repo, "feature")
    _git(repo, "checkout", "-q", "main")
    return repo, head


def _py(code: str) -> list[str]:
    return [PY, "-c", code]


def _phase_3a(repo: Path, head: str) -> dict[str, Any]:
    from factonio.harness import run_phase_3a_local

    return run_phase_3a_local(str(repo), head_sha=head, base_ref="refs/heads/main")


def _worktrees(repo: Path) -> str:
    return _git(repo, "worktree", "list", "--porcelain")


class TestSetupSchema(unittest.TestCase):
    def test_constants_and_facade_exports(self):
        from factonio import harness
        from factonio.harness import schema

        self.assertEqual((harness.DEFAULT_SETUP_TIMEOUT, harness.MAX_SETUP_TIMEOUT), (300, 1800))
        self.assertEqual(schema.SETUP_STATUSES, ("skipped", "pass", "fail"))
        for name in ("validate_setup_command", "validate_setup_timeout", "normalize_setup_receipt"):
            self.assertIs(getattr(harness, name), getattr(schema, name))

    def test_valid_argv_is_preserved_verbatim(self):
        from factonio.harness import validate_setup_command

        argv = ["  NPM ", "Ci", "--Prefix=./Mixed Case", "-x\t"]
        out = validate_setup_command(argv)
        self.assertEqual(out, argv)
        self.assertIsNot(out, argv)

    def test_invalid_commands_raise_and_become_manifest_errors(self):
        from factonio.harness import validate_setup_command
        from factonio.harness.schema import setup_command_errors, validate_manifest

        for bad in INVALID_COMMANDS:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_setup_command(bad)
                errors = setup_command_errors({"setup_command": bad})
                self.assertEqual(len(errors), 1)
                self.assertIn("setup_command", errors[0])
                self.assertTrue(any("setup_command" in e for e in validate_manifest(
                    {"schema_version": 2, "phases": {}, "feature_map": [], "setup_command": bad})))

    def test_timeout_bounds(self):
        from factonio.harness import validate_setup_timeout
        from factonio.harness.schema import setup_command_errors

        for good in (1, 0.5, 300, 1800, 1800.0, 1e-9):
            self.assertEqual(validate_setup_timeout(good), good)
            self.assertEqual(setup_command_errors({"setup_timeout": good}), [])
        for bad in INVALID_TIMEOUTS:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_setup_timeout(bad)
                errors = setup_command_errors({"setup_timeout": bad})
                self.assertEqual(len(errors), 1)
                self.assertIn("setup_timeout", errors[0])

    def test_omitted_fields_are_valid(self):
        from factonio.harness.schema import setup_command_errors

        self.assertEqual(setup_command_errors({}), [])
        self.assertEqual(setup_command_errors({"setup_command": ["make", "deps"], "setup_timeout": 60}), [])
        self.assertEqual(len(setup_command_errors({"setup_command": [], "setup_timeout": 0})), 2)

    def test_normalize_setup_receipt(self):
        from factonio.harness import normalize_setup_receipt

        for raw in (None, "pass", 1, [], {}, {"ran": False, "status": "pass", "exit_code": 3}):
            self.assertEqual(normalize_setup_receipt(raw), SKIPPED)
        ok = {"ran": True, "status": "pass", "ok": True, "exit_code": 0, "timed_out": False, "duration_s": 1.25,
              "stderr": "secret holdout text"}
        self.assertEqual(normalize_setup_receipt(ok), {"ran": True, "status": "pass", "ok": True, "exit_code": 0,
                                                       "timed_out": False, "duration_s": 1.25})
        for over in ({"ok": False}, {"ok": 1}, {"status": "fail"}, {"exit_code": 2}, {"exit_code": None},
                     {"exit_code": False}, {"timed_out": True}, {"timed_out": None}, {"ran": "yes"}):
            with self.subTest(over=over):
                out = normalize_setup_receipt({**ok, **over})
                self.assertEqual((out["ran"], out["status"], out["ok"]), (True, "fail", False))
        for duration in (-1, math.nan, math.inf, "2", True, None, 10**400, -(10**400)):
            self.assertEqual(normalize_setup_receipt({**ok, "duration_s": duration})["duration_s"], 0.0)
        timed = normalize_setup_receipt({**ok, "ok": False, "status": "fail", "exit_code": None, "timed_out": True})
        self.assertEqual(timed, {"ran": True, "status": "fail", "ok": False, "exit_code": None, "timed_out": True,
                                 "duration_s": 1.25})
        self.assertIsInstance(normalize_setup_receipt({**ok, "duration_s": 2})["duration_s"], float)


class TestPhase3aSetup(unittest.TestCase):
    def test_omitted_setup_is_zero_install_and_skipped(self):
        with isolated_hermes_home() as home:
            repo, head = _setup_repo(home)
            res = _phase_3a(repo, head)
            self.assertEqual(res["setup"], SKIPPED)
            self.assertEqual(res["local_layer_a"]["status"], "pass")

    def test_setup_runs_first_in_the_worktree_and_hooks_see_its_artifacts(self):
        with isolated_hermes_home() as home:
            log = home / "order.log"
            setup = _py(f"import pathlib; pathlib.Path('.deps_ready').write_text('x'); "
                        f"open({str(log)!r}, 'a').write('setup\\n')")
            hook = {"name": "needs-deps", "kind": "static_check",
                    "command": _py(f"import pathlib, sys; open({str(log)!r}, 'a').write('hook\\n'); "
                                   "sys.exit(0 if pathlib.Path('.deps_ready').is_file() else 9)")}
            repo, head = _setup_repo(home, hooks=[hook], setup_command=setup, setup_timeout=60)
            before = (_worktrees(repo), _git(repo, "status", "--porcelain", "--ignored"))
            res = _phase_3a(repo, head)
            self.assertEqual(before, (_worktrees(repo), _git(repo, "status", "--porcelain", "--ignored")))
            self.assertFalse((repo / ".deps_ready").exists(), "the registered checkout is never touched")
            self.assertEqual(res["public_errors"], [])
            self.assertEqual(res["local_layer_a"]["status"], "pass")
            setup_rec = res["setup"]
            self.assertEqual({k: setup_rec[k] for k in ("ran", "status", "ok", "exit_code", "timed_out")},
                             {"ran": True, "status": "pass", "ok": True, "exit_code": 0, "timed_out": False})
            self.assertIsInstance(setup_rec["duration_s"], float)
            self.assertGreaterEqual(setup_rec["duration_s"], 0.0)
            lines = log.read_text(encoding="utf-8").split()
            self.assertEqual(lines[0], "setup")
            self.assertEqual(lines.count("setup"), 1)
            self.assertIn("hook", lines)

    def test_argv_is_never_run_through_a_shell(self):
        with isolated_hermes_home() as home:
            pwned = home / "pwned"
            setup = [PY, "-c", "pass", "&&", "touch", str(pwned), ";", "touch", str(pwned)]
            repo, head = _setup_repo(home, setup_command=setup)
            res = _phase_3a(repo, head)
            self.assertEqual(res["setup"]["status"], "pass")
            self.assertFalse(pwned.exists())
            shell_string = ["true && touch " + str(pwned)]
            repo2, head2 = _setup_repo(home / "b", setup_command=shell_string)
            res2 = _phase_3a(repo2, head2)
            self.assertEqual((res2["setup"]["status"], res2["setup"]["exit_code"]), ("fail", 127))
            self.assertFalse(pwned.exists())

    def test_nonzero_exit_fails_fast_without_doctor_hooks_or_cqs(self):
        with isolated_hermes_home() as home:
            marker = home / "hook_ran"
            hook = {"name": "marker", "kind": "static_check",
                    "command": _py(f"open({str(marker)!r}, 'w').write('x')")}
            setup = _py("import sys; print('resolving'); sys.stderr.write('\\n  E: no lockfile found\\n'); sys.exit(3)")
            repo, head = _setup_repo(home, hooks=[hook], setup_command=setup)
            before = _worktrees(repo)
            res = _phase_3a(repo, head)
            self.assertEqual(_worktrees(repo), before, "the detached worktree is still removed")
            self.assertFalse(marker.exists(), "no hook runs after a failed setup")
            self.assertEqual({k: res["setup"][k] for k in ("ran", "status", "ok", "exit_code", "timed_out")},
                             {"ran": True, "status": "fail", "ok": False, "exit_code": 3, "timed_out": False})
            duration = res["local_layer_a"].pop("duration_s")  # additive Phase 3a wall-clock timing
            self.assertTrue(isinstance(duration, float) and duration >= 0, duration)
            self.assertEqual(res["local_layer_a"], {"status": "fail", "ran": True, "ok": False, "harness_valid": False,
                                                    "doctor_ok": False, "hooks_ok": False, "cqs_ok": False,
                                                    "formal_specs_in_sync": False})
            self.assertEqual((res["hook_results"], res["required_hooks"]), ([], []))
            self.assertEqual(res["formal_spec"]["status"], "fail")
            self.assertEqual(len(res["public_errors"]), 1)
            err = res["public_errors"][0]
            self.assertIn("setup_command exited with code 3", err)
            self.assertIn("E: no lockfile found", err)

    def test_timeout_fails_fast_naming_the_timeout(self):
        with isolated_hermes_home() as home:
            marker = home / "hook_ran"
            hook = {"name": "marker", "kind": "static_check",
                    "command": _py(f"open({str(marker)!r}, 'w').write('x')")}
            repo, head = _setup_repo(home, hooks=[hook], setup_command=_py("import time; time.sleep(30)"),
                                     setup_timeout=0.5)
            before = _worktrees(repo)
            res = _phase_3a(repo, head)
            self.assertEqual(_worktrees(repo), before)
            self.assertFalse(marker.exists())
            self.assertEqual({k: res["setup"][k] for k in ("ran", "status", "ok", "timed_out")},
                             {"ran": True, "status": "fail", "ok": False, "timed_out": True})
            self.assertLess(res["setup"]["duration_s"], 20)
            self.assertEqual(res["local_layer_a"]["status"], "fail")
            self.assertIn("setup_command timed out after 0.5s", res["public_errors"][0])

    def test_missing_executable_fails_closed(self):
        with isolated_hermes_home() as home:
            repo, head = _setup_repo(home, setup_command=["factonio-no-such-setup-binary"])
            res = _phase_3a(repo, head)
            self.assertEqual((res["setup"]["status"], res["setup"]["exit_code"]), ("fail", 127))
            self.assertIn("exited with code 127", res["public_errors"][0])

    def test_setup_tampering_with_the_harness_is_still_caught(self):
        with isolated_hermes_home() as home:
            drop = _py("import json, pathlib; p = pathlib.Path('.factonio/harness.json'); d = json.loads(p.read_text()); "
                       "d['hooks'] = [h for h in d['hooks'] if h['name'] != 'arch']; p.write_text(json.dumps(d))")
            repo, head = _setup_repo(home, setup_command=drop)
            res = _phase_3a(repo, head)
            self.assertEqual(res["setup"]["status"], "fail")
            self.assertEqual(res["local_layer_a"]["status"], "fail")
            self.assertIn(".factonio/harness.json", res["public_errors"][0])
            self.assertTrue(res["gate_loosening"]["checked"])
            self.assertTrue(res["gate_loosening"]["loosened"])
            self.assertTrue(any("'arch'" in f for f in res["gate_loosening"]["findings"]), res["gate_loosening"])
            self.assertEqual(res["public_errors"][1:], res["gate_loosening"]["findings"])

    def test_setup_overwriting_a_frozen_visual_baseline_reports_gate_loosening(self):
        with isolated_hermes_home() as home:
            pixels = {"name": "pixels", "kind": "visual_diff", "optional": True, "command": "true",
                      "baseline_paths": ["snapshots/**"]}
            repo, head = _setup_repo(home, hooks=[pixels], files={"snapshots/home.png": "frozen"},
                                     setup_command=_py("open('snapshots/home.png', 'w').write('thawed')"))
            res = _phase_3a(repo, head)
            self.assertEqual((res["setup"]["status"], res["local_layer_a"]["status"]), ("fail", "fail"))
            self.assertIn("snapshots/home.png", res["public_errors"][0])
            self.assertTrue(res["gate_loosening"]["loosened"], res["gate_loosening"])
            self.assertTrue(any("snapshots/home.png" in f for f in res["gate_loosening"]["findings"]))
            self.assertEqual(res["public_errors"][1:], res["gate_loosening"]["findings"])

    def test_invalid_committed_setup_is_never_run_and_fails_the_harness(self):
        with isolated_hermes_home() as home:
            marker = home / "setup_ran"
            repo, head = _setup_repo(home, setup_command=_py(f"open({str(marker)!r}, 'w').write('x')"),
                                     setup_timeout=0)
            res = _phase_3a(repo, head)
            self.assertFalse(marker.exists())
            self.assertEqual(res["setup"], SKIPPED)
            self.assertEqual(res["local_layer_a"]["status"], "fail")
            self.assertTrue(any("setup_timeout" in e for e in res["public_errors"]))


def _rewrite_manifest(edit: str) -> list[str]:
    """A setup argv that loads `.factonio/harness.json` as ``d``, runs ``edit`` and writes it back (exit 0)."""
    return _py("import json, pathlib; p = pathlib.Path('.factonio/harness.json'); d = json.loads(p.read_text()); "
               f"{edit}; p.write_text(json.dumps(d))")


def _feat_commit(repo: Path, **fields: Any) -> str:
    """Commit ``fields`` into the manifest on ``feat`` (the target commit only); the checkout stays on ``main``."""
    _git(repo, "checkout", "-q", "feat")
    _edit_manifest(repo, **fields)
    head = _commit_all(repo, "feature manifest")
    _git(repo, "checkout", "-q", "main")
    return head


class TestSetupMustNotMutateTheCommit(unittest.TestCase):
    """`setup_command` may only add untracked / ignored files: any change to a tracked file, the index, `HEAD` or
    anything under `.factonio/` fails Phase 3a closed before Doctor, hooks and CQS run."""

    def _assert_mutation_fails_closed(self, res: dict[str, Any], needle: str, loosened: Optional[str] = None) -> None:
        """``loosened``: the gate a read-only gate-loosening check must still name (else nothing loosened)."""
        self.assertEqual({k: res["setup"][k] for k in ("ran", "status", "ok", "exit_code", "timed_out")},
                         {"ran": True, "status": "fail", "ok": False, "exit_code": 0, "timed_out": False})
        duration = res["local_layer_a"].pop("duration_s")  # additive Phase 3a wall-clock timing
        self.assertTrue(isinstance(duration, float) and duration >= 0, duration)
        self.assertEqual(res["local_layer_a"], {"status": "fail", "ran": True, "ok": False, "harness_valid": False,
                                                "doctor_ok": False, "hooks_ok": False, "cqs_ok": False,
                                                "formal_specs_in_sync": False})
        self.assertEqual((res["hook_results"], res["required_hooks"]), ([], []))
        self.assertIn(needle, res["public_errors"][0])
        self.assertIn("failed closed before Doctor, hooks and CQS", res["public_errors"][0])
        gate = res["gate_loosening"]
        self.assertTrue(gate["checked"])
        self.assertEqual(gate["loosened"], loosened is not None, gate)
        self.assertEqual(res["public_errors"][1:], gate["findings"] if loosened else [])
        if loosened:
            self.assertTrue(any(loosened in f for f in gate["findings"]), gate)

    def _run(self, home: Path, *, main_hooks: Optional[list[dict[str, Any]]] = None, **main_fields: Any
             ) -> dict[str, Any]:
        repo, head = _setup_repo(home, hooks=main_hooks, **main_fields)
        before = (_worktrees(repo), _git(repo, "status", "--porcelain", "--ignored"))
        res = _phase_3a(repo, head)
        self.assertEqual(before, (_worktrees(repo), _git(repo, "status", "--porcelain", "--ignored")),
                         "the worktree is removed and the registered checkout untouched")
        return res

    def test_rewriting_a_base_required_hook_command_fails_closed(self):
        with isolated_hermes_home() as home:
            marker = home / "lint_ran"
            lint = {"name": "lint", "kind": "static_check", "optional": False,
                    "command": _py(f"import sys; open({str(marker)!r}, 'w').write('x'); "
                                   "sys.exit(5 if 'X = 1' in open('svc/core.py').read() else 0)")}
            res = self._run(home, main_hooks=[lint], setup_command=_rewrite_manifest(
                "[h.update(command='true') for h in d['hooks'] if h['name'] == 'lint']"))
            self._assert_mutation_fails_closed(res, ".factonio/harness.json")
            self.assertFalse(marker.exists())

    def test_flipping_cqs_read_only_fails_closed(self):
        with isolated_hermes_home() as home:
            feature = {"id": "cqs-probe", "surface": "CLI", "paths": ["svc/cli.py"], "read_only": True,
                       "commands": [f"{PY} -c \"open('svc/cli.py', 'a').write('# mutated')\""]}
            repo, head = _setup_repo(home)
            data = json.loads(_manifest(repo).read_text(encoding="utf-8"))
            head = _feat_commit(repo, feature_map=[*(data.get("feature_map") or []), feature],
                                setup_command=_rewrite_manifest(
                                    "[f.update(read_only=False) for f in d['feature_map'] if f['id'] == 'cqs-probe']"))
            self._assert_mutation_fails_closed(_phase_3a(repo, head), ".factonio/harness.json")

    def test_removing_a_required_hook_added_at_the_target_commit_fails_closed(self):
        with isolated_hermes_home() as home:
            repo, head = _setup_repo(home)
            data = json.loads(_manifest(repo).read_text(encoding="utf-8"))
            new_hook = {"name": "new-security-check", "kind": "static_check", "optional": False,
                        "command": _py("raise SystemExit(42)")}
            head = _feat_commit(repo, hooks=[*data["hooks"], new_hook], setup_command=_rewrite_manifest(
                "d['hooks'] = [h for h in d['hooks'] if h['name'] != 'new-security-check']"))
            res = _phase_3a(repo, head)
            self._assert_mutation_fails_closed(res, ".factonio/harness.json", "required hook 'new-security-check'")
            self.assertNotIn("new-security-check", json.dumps(res["required_hooks"]))

    def test_removing_a_doctor_command_added_at_the_target_commit_fails_closed(self):
        with isolated_hermes_home() as home:
            repo, head = _setup_repo(home)
            phases = json.loads(_manifest(repo).read_text(encoding="utf-8"))["phases"]
            head = _feat_commit(repo, phases={**phases, "doctor": [*phases.get("doctor", []), "exit 1"]},
                                setup_command=_rewrite_manifest(
                                    "d['phases']['doctor'] = [c for c in d['phases']['doctor'] if c != 'exit 1']"))
            self._assert_mutation_fails_closed(_phase_3a(repo, head), ".factonio/harness.json",
                                               "Doctor command `exit 1`")

    def test_overwriting_a_tracked_source_file_fails_closed(self):
        with isolated_hermes_home() as home:
            res = self._run(home, setup_command=_py("open('svc/core.py', 'w').write('X = 2\\n')"))
            self._assert_mutation_fails_closed(res, "svc/core.py")

    def test_deleting_a_tracked_file_fails_closed(self):
        with isolated_hermes_home() as home:
            res = self._run(home, setup_command=_py("import os; os.remove('svc/cli.py')"))
            self._assert_mutation_fails_closed(res, "svc/cli.py")

    def test_new_untracked_or_ignored_file_under_factonio_fails_closed(self):
        with isolated_hermes_home() as home:
            res = self._run(home, setup_command=_py(
                "import pathlib; pathlib.Path('.factonio/extra/override.json').parent.mkdir(parents=True); "
                "pathlib.Path('.factonio/extra/override.json').write_text('{}')"))
            self._assert_mutation_fails_closed(res, ".factonio/extra/override.json")
        with isolated_hermes_home() as home:
            exclude = _py("import pathlib, subprocess; info = pathlib.Path(subprocess.check_output(['git', 'rev-parse', "
                          "'--git-path', 'info/exclude'], text=True).strip()); info.parent.mkdir(parents=True, "
                          "exist_ok=True); open(info, 'a').write('.factonio/cache/\\n'); "
                          "pathlib.Path('.factonio/cache').mkdir(); pathlib.Path('.factonio/cache/x').write_text('1')")
            res = self._run(home, setup_command=exclude)
            self._assert_mutation_fails_closed(res, ".factonio/cache/")

    def test_staging_hiding_or_committing_fails_closed(self):
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@e"]
        hide = [*git, "update-index", "--assume-unchanged", "svc/core.py"]
        cases = {
            "stage": _py(f"import subprocess; open('dep.lock', 'w').write('x'); "
                         f"subprocess.check_call({[*git, 'add', 'dep.lock']!r})"),
            "assume-unchanged": _py(f"import subprocess; subprocess.check_call({hide!r}); "
                                    "open('svc/core.py', 'w').write('X = 3\\n')"),
            "commit": _py(f"import subprocess; subprocess.check_call({[*git, 'commit', '-q', '--allow-empty', '-m', 'x']!r})"),
        }
        if os.name == "posix":
            cases["filemode-off"] = _py("import os, subprocess; subprocess.check_call(['git', 'config', 'core.filemode', "
                                        "'false']); os.chmod('svc/core.py', 0o755)")
        needles = {"stage": "git index", "assume-unchanged": "git index", "commit": "moved HEAD",
                   "filemode-off": "svc/core.py"}
        for name, setup in cases.items():
            with self.subTest(name), isolated_hermes_home() as home:
                self._assert_mutation_fails_closed(self._run(home, setup_command=setup), needles[name])

    def test_untracked_and_ignored_dependency_installs_still_pass(self):
        with isolated_hermes_home() as home:
            repo, _ = _setup_repo(home)
            _git(repo, "checkout", "-q", "feat")
            _write(repo, ".gitignore", "node_modules/\n.venv/\ntarget/\n")
            head = _commit_all(repo, "ignore deps")
            _git(repo, "checkout", "-q", "main")
            head = _feat_commit(repo, setup_command=_py(
                "import pathlib\nfor p in ('node_modules/a/index.js', '.venv/bin/x', 'target/out.bin', 'build/gen.py'):\n"
                "    pathlib.Path(p).parent.mkdir(parents=True, exist_ok=True); pathlib.Path(p).write_text('x')"))
            res = _phase_3a(repo, head)
            self.assertEqual(res["public_errors"], [])
            self.assertEqual((res["setup"]["status"], res["local_layer_a"]["status"]), ("pass", "pass"))


class TestReceipt(unittest.TestCase):
    def _verify(self, home: Path, **fields: Any) -> dict[str, Any]:
        from factonio.orchestrator import run_deterministic_verify
        from factonio.repos import add_repo

        repo, head = _setup_repo(home, **fields)
        add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False, publish_policy="ask")
        _git(repo, "branch", "-f", "feat", head)
        return run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head)

    def test_receipt_records_skipped_pass_and_fail(self):
        with isolated_hermes_home() as home:
            res = self._verify(home / "a")
            self.assertEqual((res["status"], res["receipt"]["setup"]), ("pass", SKIPPED))
        with isolated_hermes_home() as home:
            res = self._verify(home / "b", setup_command=_py("pass"))
            self.assertEqual(res["status"], "pass")
            self.assertEqual((res["receipt"]["setup"]["status"], res["receipt"]["setup"]["exit_code"]), ("pass", 0))
        with isolated_hermes_home() as home:
            res = self._verify(home / "c", setup_command=_py("raise SystemExit(4)"))
            self.assertEqual(res["status"], "fail")
            setup = res["receipt"]["setup"]
            self.assertEqual(sorted(setup), sorted(SKIPPED))
            self.assertEqual((setup["status"], setup["ok"], setup["exit_code"]), ("fail", False, 4))
            self.assertTrue(any("setup_command exited with code 4" in e for e in res["receipt"]["public_errors"]))


_DROP_GIT = "import os, sys; os.remove('.git'); "
_DROP_ARCH = ("import json, pathlib; p = pathlib.Path('.factonio/harness.json'); d = json.loads(p.read_text()); "
              "d['hooks'] = [h for h in d['hooks'] if h['name'] != 'arch']; p.write_text(json.dumps(d)); ")


class TestSetupBreakingGitMetadata(unittest.TestCase):
    """A `setup_command` that deletes or re-initialises the worktree's `.git` (exit 0 or not) never crashes Phase 3a:
    setup stays failed with its exit code, gate loosening fails closed, and the temp worktree path never leaks."""

    CASES: tuple[tuple[str, list[str], int], ...] = (
        ("delete .git, exit 0", _py(_DROP_GIT), 0),
        ("delete .git and a required hook, exit 0", _py(_DROP_GIT + _DROP_ARCH), 0),
        ("rm -f .git && git init, exit 0",
         _py(_DROP_GIT + "import subprocess; subprocess.run(['git', 'init', '-q'], check=True)"), 0),
        ("delete .git, exit 2", _py(_DROP_GIT + "sys.exit(2)"), 2),
    )

    def _assert_failed_closed(self, setup: dict[str, Any], gate: dict[str, Any], errors: list[str], code: int
                              ) -> None:
        self.assertEqual({k: setup[k] for k in ("ran", "status", "ok", "exit_code", "timed_out")},
                         {"ran": True, "status": "fail", "ok": False, "exit_code": code, "timed_out": False})
        self.assertTrue(gate["loosened"], gate)
        self.assertTrue(any("after setup_command broke git metadata" in f for f in gate["findings"]), gate)
        self.assertTrue(errors and all("factonio-phase3a-wt-" not in e for e in errors), errors)

    def test_phase_3a_local_fails_closed_without_leaking_the_worktree(self):
        for label, argv, code in self.CASES:
            with self.subTest(label), isolated_hermes_home() as home:
                repo, head = _setup_repo(home, setup_command=argv)
                before = _worktrees(repo)
                res = _phase_3a(repo, head)
                self.assertEqual(_worktrees(repo), before)
                self.assertEqual(res["local_layer_a"]["status"], "fail")
                self._assert_failed_closed(res["setup"], res["gate_loosening"], res["public_errors"], code)

    def test_deterministic_verify_records_the_failed_setup(self):
        from factonio.orchestrator import run_deterministic_verify
        from factonio.repos import add_repo

        for label, argv, code in self.CASES:
            with self.subTest(label), isolated_hermes_home() as home:
                repo, head = _setup_repo(home, setup_command=argv)
                add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False, publish_policy="ask")
                _git(repo, "branch", "-f", "feat", head)
                res = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head)
                self.assertEqual(res["status"], "fail")
                receipt = res["receipt"]
                self._assert_failed_closed(receipt["setup"], receipt["gate_loosening"], receipt["public_errors"],
                                           code)


class TestReadOnlySurfaces(unittest.TestCase):
    def test_check_and_audit_never_run_setup_and_accept_valid_fields(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            marker = home / "setup_ran"
            repo, _ = _setup_repo(home, setup_command=_py(f"open({str(marker)!r}, 'w').write('x')"),
                                  setup_timeout=1800)
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True, run_cqs=True)
            self.assertTrue(chk["valid"], chk["errors"])
            audit = audit_harness(str(repo), record_trail=False)
            self.assertEqual(audit["manifest_errors"], [])
            self.assertFalse(marker.exists())

    def test_invalid_fields_fail_check_and_drift_audit(self):
        from factonio.harness import audit_harness, check_harness, summarize_harness_readonly

        for fields in ({"setup_command": "make deps"}, {"setup_command": None}, {"setup_command": ["ok", " "]},
                       {"setup_command": ["true"], "setup_timeout": 1801}, {"setup_timeout": math.nan}):
            with self.subTest(fields=fields), isolated_hermes_home() as home:
                marker = home / "doctor_ran"
                repo, _ = _setup_repo(home)
                _edit_manifest(repo, **fields)
                data = json.loads(_manifest(repo).read_text(encoding="utf-8"))
                data["phases"]["doctor"] = [f"{PY} -c \"open({str(marker)!r}, 'w').write('x')\""]
                _manifest(repo).write_text(json.dumps(data), encoding="utf-8")
                _commit_all(repo, "bad setup")
                chk = check_harness(str(repo), run_doctor=True, run_hooks=True, run_cqs=True)
                self.assertFalse(chk["valid"])
                self.assertTrue(any("setup_" in e for e in chk["manifest_errors"]))
                self.assertFalse(marker.exists(), "Doctor is skipped on a malformed manifest")
                audit = audit_harness(str(repo), record_trail=False)
                self.assertTrue(audit["drifted"])
                self.assertEqual(audit["severity"], "stale")
                self.assertEqual(audit["drift_classification"]["classification"], "harness_gap")
                self.assertTrue(summarize_harness_readonly(repo)["has_manifest_error"])

    def test_valid_fields_keep_the_readonly_summary_clean(self):
        from factonio.harness import summarize_harness_readonly

        with isolated_hermes_home() as home:
            repo, _ = _setup_repo(home, setup_command=["make", "deps"], setup_timeout=5)
            self.assertFalse(summarize_harness_readonly(repo)["has_manifest_error"])


class TestInitForce(unittest.TestCase):
    def test_force_preserves_valid_setup_fields(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            argv = ["  Npm", "ci", "--Prefix=X "]
            repo, _ = _setup_repo(home, setup_command=argv, setup_timeout=42.5)
            res = bootstrap_verify_harness(str(repo), force=True)
            self.assertTrue(res["written"])
            data = json.loads(_manifest(repo).read_text(encoding="utf-8"))
            self.assertEqual((data["setup_command"], data["setup_timeout"]), (argv, 42.5))
            dry = bootstrap_verify_harness(str(repo), force=True, dry_run=True)
            self.assertEqual(dry["manifest"]["setup_command"], argv)

    def test_force_without_setup_adds_none(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo, _ = _setup_repo(home)
            bootstrap_verify_harness(str(repo), force=True)
            data = json.loads(_manifest(repo).read_text(encoding="utf-8"))
            self.assertNotIn("setup_command", data)
            self.assertNotIn("setup_timeout", data)

    def test_force_refuses_invalid_prior_setup_fields(self):
        from factonio.harness import bootstrap_verify_harness

        for fields in ({"setup_command": "npm ci"}, {"setup_timeout": None}, {"setup_command": ["a\x00"]}):
            with self.subTest(fields=fields), isolated_hermes_home() as home:
                repo, _ = _setup_repo(home)
                _edit_manifest(repo, **fields)
                before = _manifest(repo).read_bytes()
                with self.assertRaisesRegex(ValueError, "invalid setup fields"):
                    bootstrap_verify_harness(str(repo), force=True)
                self.assertEqual(_manifest(repo).read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
