"""Opt-in schema-v2 `setup_command` / `setup_timeout`: pure validation, Phase 3a ephemeral worktree execution
(before Doctor / hooks / CQS, fail fast), the `setup` receipt, read-only `check` / `audit` / summary and
`init --force` preservation."""

from __future__ import annotations

import json
import math
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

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


def _common_state(repo: Path, *, identity: bool = False) -> dict[str, Any]:
    """Type, mode and bytes / link target of `.git/config` and everything under `.git/info/` and `.git/hooks/`
    (``identity`` adds inode + mtime, so a rewrite with identical bytes still shows)."""
    git = repo / ".git"
    state: dict[str, Any] = {}
    for name in ("config", "info", "hooks"):
        top = git / name
        if not os.path.lexists(top):
            state[name] = None
            continue
        below = sorted(top.rglob("*")) if top.is_dir() and not top.is_symlink() else []
        for path in [top, *below]:
            st = os.lstat(path)
            body = path.read_bytes() if stat.S_ISREG(st.st_mode) else (
                os.readlink(path) if stat.S_ISLNK(st.st_mode) else None)
            state[path.relative_to(git).as_posix()] = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), body,
                                                       *((st.st_ino, st.st_mtime_ns) if identity else ()))
    return state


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

    def _assert_mutation_fails_closed(self, res: dict[str, Any], needle: str, loosened: Optional[str] = None,
                                      common_dir: Optional[str] = None) -> None:
        """``loosened``: the gate a read-only gate-loosening check must still name (else nothing loosened);
        ``common_dir``: the shared git common-dir surface setup mutated (restored and reported second)."""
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
        common = [e for e in res["public_errors"] if "shared git common-dir" in e]
        if common_dir is None:
            self.assertEqual(common, [])
        else:
            self.assertEqual(common, [res["public_errors"][1]])
            self.assertIn(f"checkout: {common_dir};", common[0])
            self.assertIn("the pre-run snapshot was restored", common[0])
        self.assertEqual(res["public_errors"][1 + len(common):], gate["findings"] if loosened else [])
        if loosened:
            self.assertTrue(any(loosened in f for f in gate["findings"]), gate)

    def _run(self, home: Path, *, main_hooks: Optional[list[dict[str, Any]]] = None, **main_fields: Any
             ) -> dict[str, Any]:
        repo, head = _setup_repo(home, hooks=main_hooks, **main_fields)
        before = (_worktrees(repo), _git(repo, "status", "--porcelain", "--ignored"), _common_state(repo))
        res = _phase_3a(repo, head)
        self.assertEqual(before, (_worktrees(repo), _git(repo, "status", "--porcelain", "--ignored"),
                                  _common_state(repo)),
                         "the worktree is removed and the registered checkout (and its git common-dir) untouched")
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
            self._assert_mutation_fails_closed(res, ".factonio/cache/", common_dir="info/exclude")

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
                self._assert_mutation_fails_closed(self._run(home, setup_command=setup), needles[name],
                                                   common_dir="config" if name == "filemode-off" else None)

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


def _git_dir_py(body: str, *, exit_code: int = 0) -> list[str]:
    """A setup / hook argv binding ``g`` to the shared git common-dir (as the linked worktree sees it), running
    ``body`` and exiting ``exit_code``."""
    return _py("import os, pathlib, subprocess, sys; g = pathlib.Path(subprocess.check_output(['git', 'rev-parse', "
               "'--git-common-dir'], text=True).strip()).resolve(); " + body + f"; sys.exit({exit_code})")


_HUSKY = "subprocess.check_call(['git', 'config', 'core.hooksPath', '.husky/_'])"
_EXCLUDE = "(g / 'info').mkdir(exist_ok=True); open(g / 'info' / 'exclude', 'a').write('dist/\\n')"
_ATTRIBUTES = "(g / 'info').mkdir(exist_ok=True); (g / 'info' / 'attributes').write_text('*.py filter=evil\\n')"
_PRE_COMMIT = ("(g / 'hooks').mkdir(exist_ok=True); p = g / 'hooks' / 'pre-commit'; p.write_text('#!/bin/sh\\n'); "
               "p.chmod(0o755)")


def _no_root(test: Any) -> Any:
    """`chmod 000` does not stop root: skip permission tests there (and off POSIX)."""
    return unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "needs a non-root POSIX user")(test)


class _CommonDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self._home_cm = isolated_hermes_home()
        self.home = self._home_cm.__enter__()
        self.tmp = self.home / "phase3a-tmp"
        self.tmp.mkdir()
        patcher = mock.patch.object(tempfile, "tempdir", str(self.tmp))
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self._home_cm.__exit__(None, None, None)

    def _phase(self, repo: Path, head: str, *, identity: bool = False) -> dict[str, Any]:
        """Phase 3a on ``head`` asserting the worktree, its temp dir and the common-dir are all back as before."""
        before = (_worktrees(repo), _git(repo, "status", "--porcelain", "--ignored"), _common_state(repo,
                                                                                                    identity=identity))
        res = _phase_3a(repo, head)
        self.assertEqual(before, (_worktrees(repo), _git(repo, "status", "--porcelain", "--ignored"),
                                  _common_state(repo, identity=identity)))
        self.assertEqual(list(self.tmp.iterdir()), [], "no leftover temp worktree directory")
        self.assertNotIn("prunable", _worktrees(repo))
        public = json.dumps([res["public_errors"], res["gate_loosening"]["findings"], res["formal_spec"]["errors"]])
        self.assertNotIn("factonio-phase3a-wt-", public)
        self.assertNotIn(str(self.tmp), public)
        return res

    def _assert_common_error(self, res: dict[str, Any], source: str, surfaces: str, *, restored: bool = True) -> str:
        errors = [e for e in res["public_errors"] if "shared git common-dir" in e]
        self.assertEqual(len(errors), 1, res["public_errors"])
        self.assertTrue(errors[0].startswith(f"{source} mutated the shared git common-dir"), errors[0])
        self.assertIn(f"checkout: {surfaces};", errors[0])
        self.assertIn("the pre-run snapshot was restored" if restored else "restoring the pre-run snapshot failed",
                      errors[0])
        self.assertEqual((res["local_layer_a"]["status"], res["local_layer_a"]["ok"]), ("fail", False))
        return errors[0]


class TestSharedGitCommonDirGuard(_CommonDirCase):
    """Phase 3a snapshots the registered checkout's shared git `config`, `info/` and `hooks/` before any repository
    command, restores whatever a command changed there and fails closed naming the surface."""

    def _setup_fails(self, body: str, surfaces: str, *, exit_code: int = 0) -> dict[str, Any]:
        top = Path(tempfile.mkdtemp(prefix="repo-", dir=self.home))
        marker = top / "hook_ran"
        hook = {"name": "marker", "kind": "static_check", "command": _py(f"open({str(marker)!r}, 'w').write('x')")}
        repo, head = _setup_repo(top, hooks=[hook], setup_command=_git_dir_py(body, exit_code=exit_code))
        res = self._phase(repo, head)
        self.assertFalse(marker.exists(), "no Doctor, hook or CQS runs after setup mutated the common-dir")
        self.assertEqual((res["hook_results"], res["required_hooks"]), ([], []))
        self.assertEqual({k: res["setup"][k] for k in ("ran", "status", "ok", "exit_code")},
                         {"ran": True, "status": "fail", "ok": False, "exit_code": exit_code})
        self._assert_common_error(res, "setup_command", surfaces)
        return res

    def test_setup_common_dir_mutations_are_restored_and_fail_fast(self):
        cases = {"husky core.hooksPath": (_HUSKY, "config"), "info/exclude": (_EXCLUDE, "info/exclude"),
                 "info/attributes": (_ATTRIBUTES, "info/attributes"), "hooks/pre-commit": (_PRE_COMMIT,
                                                                                           "hooks/pre-commit"),
                 "config deleted": ("(g / 'config').unlink()", "config"),
                 "config replaced by a directory": ("(g / 'config').unlink(); (g / 'config').mkdir(); "
                                                    "(g / 'config' / 'x').write_text('1')", "config"),
                 "config replaced by a symlink": ("(g / 'config').rename(g / 'config.bak'); "
                                                  "(g / 'config').symlink_to(g / 'config.bak')", "config"),
                 "hooks replaced by a file": ("import shutil; shutil.rmtree(g / 'hooks'); "
                                              "(g / 'hooks').write_text('x')", "hooks/")}
        for label, (body, surfaces) in cases.items():
            with self.subTest(label):
                res = self._setup_fails(body, surfaces)
                self.assertTrue(res["public_errors"][0].startswith("setup_command mutated the shared git common-dir"))
                self.assertIn("failed closed before Doctor, hooks and CQS", res["public_errors"][0])

    @_no_root
    def test_setup_chmod_000_config_and_hooks_are_restored(self):
        self._setup_fails("(g / 'config').chmod(0)", "config")
        self._setup_fails("(g / 'hooks').chmod(0)", "hooks/")

    def test_absent_info_and_hooks_created_by_setup_are_removed(self):
        repo, head = _setup_repo(self.home, setup_command=_git_dir_py(_EXCLUDE + "; " + _PRE_COMMIT))
        import shutil

        for name in ("info", "hooks"):
            shutil.rmtree(repo / ".git" / name)
        res = self._phase(repo, head)
        self.assertFalse((repo / ".git" / "info").exists() or (repo / ".git" / "hooks").exists())
        self._assert_common_error(res, "setup_command", "hooks/pre-commit, info/exclude")

    def test_nonzero_setup_that_mutated_config_keeps_its_exit_code(self):
        res = self._setup_fails(_HUSKY, "config", exit_code=7)
        self.assertIn("setup_command exited with code 7", res["public_errors"][0])
        self.assertIn("shared git common-dir", res["public_errors"][1])

    def test_doctor_and_hook_mutations_are_restored_after_the_run(self):
        repo, head = _setup_repo(self.home / "hook", hooks=[
            {"name": "husky", "kind": "static_check", "command": _git_dir_py(_HUSKY + "; " + _PRE_COMMIT)}])
        res = self._phase(repo, head)
        self._assert_common_error(res, "Doctor, hooks or CQS", "config, hooks/pre-commit")
        self.assertEqual(res["setup"]["status"], "skipped")
        repo, _ = _setup_repo(self.home / "doctor")
        phases = json.loads(_manifest(repo).read_text(encoding="utf-8"))["phases"]
        doctor = f"{PY} -c \"import subprocess; subprocess.check_call(['git', 'config', 'x.y', 'z'])\""
        head = _feat_commit(repo, phases={**phases, "doctor": [*phases.get("doctor", []), doctor]})
        self._assert_common_error(self._phase(repo, head), "Doctor, hooks or CQS", "config")

    def test_clean_runs_write_nothing_to_the_common_dir(self):
        repo, head = _setup_repo(self.home / "a", setup_command=_py("pass"))
        res = self._phase(repo, head, identity=True)
        self.assertEqual((res["setup"]["status"], res["local_layer_a"]["status"], res["public_errors"]),
                         ("pass", "pass", []))
        repo, head = _setup_repo(self.home / "b")
        import shutil

        for name in ("info", "hooks"):
            shutil.rmtree(repo / ".git" / name)
        res = self._phase(repo, head, identity=True)
        self.assertEqual((res["setup"]["status"], res["local_layer_a"]["status"]), ("skipped", "pass"))
        self.assertFalse((repo / ".git" / "info").exists() or (repo / ".git" / "hooks").exists())

    def test_unsnapshottable_common_dir_fails_closed_before_any_command(self):
        marker = self.home / "setup_ran"
        for label in ("hooks symlink", "info file"):
            with self.subTest(label):
                repo, head = _setup_repo(self.home / label.replace(" ", "-"),
                                         setup_command=_py(f"open({str(marker)!r}, 'w').write('x')"))
                git = repo / ".git"
                import shutil

                if label == "hooks symlink":
                    (git / "hooks").rename(git / "hooks.real")
                    (git / "hooks").symlink_to(git / "hooks.real")
                else:
                    shutil.rmtree(git / "info")
                    (git / "info").write_text("x")
                res = self._phase(repo, head)
                self.assertFalse(marker.exists())
                self.assertEqual((res["local_layer_a"]["status"], res["local_layer_a"]["ok"]), ("fail", False))
                self.assertEqual(len(res["public_errors"]), 1)
                self.assertIn("could not resolve or safely snapshot the shared git common-dir",
                              res["public_errors"][0])

    def test_unencodable_and_path_printing_commands_never_leak(self):
        body = ("(g / 'hooks' / os.fsdecode(b'bad\\xff\\x01name')).write_text('x'); "
                "(g / 'info' / 'holdout-scenario-01').write_text('x'); print(os.getcwd(), file=sys.stderr)")
        repo, head = _setup_repo(self.home, setup_command=_git_dir_py(body, exit_code=4))
        res = self._phase(repo, head)
        self.assertIn("[worktree]", res["public_errors"][0])
        err = self._assert_common_error(res, "setup_command", "hooks/, info/")
        self.assertNotIn("holdout", err)
        json.dumps(res, allow_nan=False).encode("utf-8")


class TestUnreadableHarness(_CommonDirCase):
    """`chmod 000` on `.factonio/`, its files or the worktree never raises: setup keeps its exit code and gate
    loosening fails closed with barrier-safe findings; read-only surfaces fail closed too."""

    SETUP_CASES: tuple[tuple[str, str], ...] = (
        ("chmod 000 .factonio", "os.chmod('.factonio', 0)"),
        ("chmod 400 .factonio", "os.chmod('.factonio', 0o400)"),
        ("chmod 000 harness.json", "os.chmod('.factonio/harness.json', 0)"),
        ("chmod 000 verify.md", "os.chmod('.factonio/verify.md', 0)"),
        ("chmod 000 worktree", "os.chmod('.', 0)"),
    )

    @_no_root
    def test_setup_making_the_harness_unreadable_fails_closed(self):
        for label, body in self.SETUP_CASES:
            for code in (0, 3):
                with self.subTest(label, exit_code=code):
                    repo, head = _setup_repo(self.home / f"{label.replace(' ', '-')}-{code}",
                                             setup_command=_py(f"import os, sys; {body}; sys.exit({code})"))
                    res = self._phase(repo, head)
                    self.assertEqual({k: res["setup"][k] for k in ("ran", "status", "ok", "exit_code")},
                                     {"ran": True, "status": "fail", "ok": False, "exit_code": code})
                    self.assertEqual(res["local_layer_a"]["status"], "fail")
                    self.assertTrue(res["gate_loosening"]["loosened"], res["gate_loosening"])
                    self.assertTrue(res["gate_loosening"]["findings"])

    @_no_root
    def test_hook_making_the_harness_unreadable_or_breaking_git_fails_closed(self):
        cases = (("chmod 000 .factonio", "os.chmod('.factonio', 0)"),
                 ("chmod 000 harness.json", "os.chmod('.factonio/harness.json', 0)"),
                 ("chmod 000 worktree", "os.chmod('.', 0)"),
                 ("delete .git", "os.remove('.git')"))
        for label, body in cases:
            for code in (0, 5):
                with self.subTest(label, exit_code=code):
                    hook = {"name": "breaker", "kind": "static_check",
                            "command": _py(f"import os, sys; {body}; sys.exit({code})")}
                    repo, head = _setup_repo(self.home / f"{label.replace(' ', '-')}-{code}", hooks=[hook])
                    res = self._phase(repo, head)
                    self.assertEqual(res["local_layer_a"]["status"], "fail")
                    self.assertTrue(res["gate_loosening"]["loosened"], res["gate_loosening"])

    def test_os_error_while_comparing_after_setup_is_a_fixed_finding(self):
        repo, head = _setup_repo(self.home, setup_command=_py("open('svc/core.py', 'w').write('X = 9\\n')"))
        boom = OSError(13, "Permission denied", str(self.tmp / "factonio-phase3a-wt-secret" / "wt"))
        with mock.patch("factonio.harness.detect_harness_gate_loosening", side_effect=boom):
            res = self._phase(repo, head)
        gate = res["gate_loosening"]
        self.assertTrue(gate["loosened"])
        self.assertEqual(gate["findings"], [
            "Gate loosening: could not compare .factonio/ against refs/heads/main after setup_command broke git "
            "metadata or made .factonio/ unreadable",
            f"Gate loosening: could not compare .factonio/ against {head} after setup_command broke git metadata "
            "or made .factonio/ unreadable"])

    def test_os_error_in_the_post_execution_recheck_fails_closed(self):
        from factonio.harness import check as harness_check, check_harness
        from factonio.harness.check import POST_EXECUTION_GATE_ERROR

        repo, _ = _setup_repo(self.home)
        real = harness_check.detect_harness_gate_loosening
        calls = iter([real, OSError(13, "denied", str(repo))])

        def flaky(root: Any, base_ref: Any = None) -> dict[str, Any]:
            step = next(calls)
            if isinstance(step, OSError):
                raise step
            return step(root, base_ref)

        with mock.patch("factonio.harness.check.detect_harness_gate_loosening", side_effect=flaky):
            chk = check_harness(str(repo), run_hooks=True, base_ref="HEAD")
        self.assertFalse(chk["valid"])
        self.assertTrue(chk["gate_loosening"]["loosened"])
        self.assertIn(POST_EXECUTION_GATE_ERROR, chk["errors"])
        self.assertNotIn(str(repo), POST_EXECUTION_GATE_ERROR)

    @_no_root
    def test_read_only_surfaces_fail_closed_on_an_unreadable_harness(self):
        from factonio.harness import audit_harness, check_harness, discover_harness, summarize_harness_readonly

        for label, target, mode in ((".factonio 000", ".factonio", 0), (".factonio 400", ".factonio", 0o400),
                                    ("harness.json 000", ".factonio/harness.json", 0),
                                    ("verify.md 000", ".factonio/verify.md", 0)):
            with self.subTest(label):
                repo, _ = _setup_repo(self.home / label.replace(" ", "-").replace(".", ""))
                path = repo / target
                original = stat.S_IMODE(os.lstat(path).st_mode)
                os.chmod(path, mode)
                try:
                    info = discover_harness(repo)
                    chk = check_harness(str(repo))
                    audit = audit_harness(str(repo), record_trail=False)
                    summary = summarize_harness_readonly(repo)
                finally:
                    os.chmod(path, original)
                self.assertTrue(info["unreadable"])
                self.assertTrue(info["manifest_error"].startswith(".factonio/"), info["manifest_error"])
                self.assertFalse(chk["valid"])
                self.assertTrue(chk["errors"] and all(str(repo) not in e for e in chk["errors"]), chk["errors"])
                self.assertTrue(audit["drifted"])
                self.assertTrue(summary["has_manifest_error"])
                self.assertFalse(discover_harness(repo)["unreadable"])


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
