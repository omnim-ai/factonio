"""Schema-v5 ordered hook batches (`harness/schema_parts/batches.py`): strict ``batch`` validation of the complete
schedule before anything runs, real ordered execution that stops after a completed required failure (overlap within a
batch proven by a bounded rendezvous, order by markers), truthful ``not_run`` evidence on check, Mechanical Checks and
pinned Mechanical Verification, the owner approval binding and the committed-base Gate Loosening rule.

Run the focused filter with ``python3 -m unittest discover -s tests -p 'test_harness*.py' -k HookBatch -v``."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import (
    _commit_all, _harnessed_repo, _make_repo, approval_stub, approve_test_repo, harness_cli,
)

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.ports import EnvRunnerError  # noqa: E402
from factonio.harness import approval as ha  # noqa: E402
from factonio.harness import runtime as hr  # noqa: E402
from factonio.harness import schema as hs  # noqa: E402
from tests.test_harness_v3_and_migrate import PHASES, SARIF_REPORT  # noqa: E402

# Drops `<me>.start`, appends `me` to `order`, then (with a partner) waits up to 10 s for the partner's start marker:
# two partnered hooks both pass only when they overlap. Exits argv[4] (3 when the partner never started).
HOOK = """import pathlib, sys, time
logs, me, partner, code = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3], int(sys.argv[4])
(logs / (me + ".start")).write_text(repr(time.time()))
with open(logs / "order", "a") as fh:
    fh.write(me + "\\n")
deadline = time.time() + 10
while partner != "-" and not (logs / (partner + ".start")).exists() and time.time() < deadline:
    time.sleep(0.02)
time.sleep(float(sys.argv[5]) if len(sys.argv) > 5 else 0.05)
(logs / (me + ".end")).write_text(repr(time.time()))
sys.exit(code if partner == "-" or (logs / (partner + ".start")).exists() else 3)
"""


def _manifest(hooks: list[dict[str, Any]], version: int = 5, **kw: Any) -> dict[str, Any]:
    return {"schema_version": version, "phases": dict(PHASES), "feature_map": [{"id": "a", "paths": ["x"]}],
            "hooks": hooks, **kw}


def _plain(name: str, batch: Any = None, **kw: Any) -> dict[str, Any]:
    return {"name": name, "kind": "custom", "command": f"run {name}", **({} if batch is None else {"batch": batch}),
            **kw}


class _Logs:
    """Real hook commands writing timestamps and an order log below ``home/logs`` (outside the checkout)."""

    def __init__(self, home: Path) -> None:
        self.dir = home / "logs"
        self.dir.mkdir()
        self.script = home / "hook.py"
        self.script.write_text(HOOK, encoding="utf-8")

    def hook(self, name: str, batch: Optional[int], *, partner: str = "-", code: int = 0, sleep: float = 0.05,
             **kw: Any) -> dict[str, Any]:
        command = [sys.executable, str(self.script), str(self.dir), name, partner, str(code), str(sleep)]
        return {"name": name, "kind": "custom", "command": command, **({} if batch is None else {"batch": batch}),
                **kw}

    def span(self, name: str) -> tuple[float, float]:
        return float((self.dir / f"{name}.start").read_text()), float((self.dir / f"{name}.end").read_text())

    def started(self) -> list[str]:
        order = self.dir / "order"
        return order.read_text().split() if order.exists() else []


def _v5_repo(home: Path, hooks: list[dict[str, Any]], *, commit: bool = True) -> Path:
    """`_harnessed_repo` rewritten to a schema-v5 manifest declaring ``hooks`` (committed unless not ``commit``)."""
    repo = _harnessed_repo(home)
    path = repo / ".factonio" / "harness.json"
    data = {**json.loads(path.read_text(encoding="utf-8")), "schema_version": 5, "hooks": hooks}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if commit:
        _commit_all(repo, "v5 schedule")
    return repo


def _set_hooks(repo: Path, hooks: list[dict[str, Any]], **fields: Any) -> dict[str, Any]:
    path = repo / ".factonio" / "harness.json"
    data = {**json.loads(path.read_text(encoding="utf-8")), "hooks": hooks, **fields}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


class TestHookBatchSchema(unittest.TestCase):
    """The complete schedule validates at input: positive JSON integers forming 1..N, all or nothing, schema v5."""

    def test_a_dense_schedule_validates_in_any_declaration_order_and_one_batch_is_enough(self) -> None:
        for hooks in ([_plain("db", 2), _plain("lint", 1), _plain("pw", 2)], [_plain("only", 1)],
                      [_plain("a", 1), _plain("b", 1)], [_plain("c", 3), _plain("b", 2), _plain("a", 1)]):
            with self.subTest(hooks=[(h["name"], h["batch"]) for h in hooks]):
                self.assertEqual(hs.validate_manifest(_manifest(hooks)), [])
                self.assertEqual([h["batch"] for h in hs.validate_hooks(hooks)], [h["batch"] for h in hooks])
        self.assertEqual(hs.validate_manifest(_manifest([])), [])

    def test_invalid_batch_values_are_rejected_not_coerced(self) -> None:
        for value in (None, True, False, "1", 1.0, 1.5, 0, -1, [1], {"n": 1}, float("nan")):
            with self.subTest(value=value):
                hook = {**_plain("lint"), "batch": value}
                errors = hs.validate_manifest(_manifest([hook]))
                self.assertTrue(any("hooks[0] (lint).batch must be a positive JSON integer" in e for e in errors),
                                errors)
                with self.assertRaisesRegex(ValueError, r"batch must be a positive JSON integer"):
                    hs.validate_hooks([hook])
        self.assertNotIn("x" * 50, str(hs.validate_manifest(_manifest([_plain("lint", "x" * 5000)]))))

    def test_partial_gapped_and_offset_schedules_name_the_problem(self) -> None:
        cases = {
            "partial": ([_plain("lint", 1), _plain("db")], r"partial batch schedule: hook\(s\) 'db' declare no"),
            "gap": ([_plain("lint", 1), _plain("db", 3)], r"hook 'db' follows batch 1, but no hook declares batch 2"),
            "offset": ([_plain("lint", 2), _plain("db", 3)], r"hook 'lint' follows batch 0, but no hook declares "
                                                             r"batch 1"),
        }
        for label, (hooks, pattern) in cases.items():
            with self.subTest(label), self.assertRaisesRegex(ValueError, pattern):
                hs.validate_hooks(hooks)
            self.assertTrue(any("hooks invalid" in e for e in hs.validate_manifest(_manifest(hooks))))
        # a subset of a validated plan (its required hooks) may skip numbers, never mix batched and unbatched
        self.assertEqual(len(hs.validate_hooks([_plain("lint", 1), _plain("db", 3)], subset=True)), 2)
        with self.assertRaisesRegex(ValueError, "partial batch schedule"):
            hs.validate_hooks([_plain("lint", 1), _plain("db")], subset=True)

    def test_batch_needs_schema_v5_and_v5_batches_are_all_or_none(self) -> None:
        hooks = [_plain("lint", 1)]
        for version in (3, 4):
            with self.subTest(version=version):
                self.assertIn("harness.json hooks[0].batch requires a schema_version 5 harness.json",
                              hs.validate_manifest(_manifest(hooks, version)))
        # no batch at all is a valid flat v5 plan (verify.md hooks included); a partial one is rejected
        self.assertEqual(hs.validate_manifest(_manifest([_plain("lint"), _plain("db")])), [])
        self.assertEqual(hs.validate_manifest({k: v for k, v in _manifest([]).items() if k != "hooks"}), [])
        partial = hs.validate_manifest(_manifest([_plain("lint", 1), _plain("db")]))
        self.assertTrue(any("partial batch schedule: hook(s) 'db' declare no `batch`" in e for e in partial), partial)
        self.assertEqual(hs.validate_manifest(_manifest([_plain("lint")], 4)), [])  # v4 unchanged
        self.assertIn("harness.json schema_version must be 3, 4 or 5; got 6",
                      hs.validate_manifest(_manifest(hooks, 6)))

    def test_oversized_batch_numbers_are_validation_errors_never_a_traceback(self) -> None:
        from factonio.harness import audit_harness, check_harness

        huge = 10 ** 400
        self.assertEqual(hs.lost_batch_prerequisites([_plain("lint", 1), _plain("suite", 2)],
                                                     [_plain("lint", huge), _plain("suite", 2)]), [("lint", "suite")])
        self.assertEqual(hs.lost_batch_prerequisites([_plain("lint", huge), _plain("suite", huge + 1)],
                                                     [_plain("lint", 1), _plain("suite", 1)]), [("lint", "suite")])
        with self.assertRaisesRegex(ValueError, r"at most batches 1\.\.2\)$"):
            hs.validate_hooks([_plain("lint", huge), _plain("suite", 2)])
        with self.assertRaises(ValueError) as ctx:
            hs.validate_hooks([_plain("lint", -huge)])
        self.assertTrue(str(ctx.exception).endswith("got a large negative integer"), ctx.exception)
        with isolated_hermes_home() as home:
            logs = _Logs(home)
            repo = _v5_repo(home, [logs.hook("lint", 1), logs.hook("suite", 2)])
            for label, value in (("oversized", huge), ("gap", 3)):
                with self.subTest(label):
                    _set_hooks(repo, [logs.hook("lint", value), logs.hook("suite", 2)])
                    with approval_stub():
                        res = check_harness(str(repo), run_doctor=True, run_hooks=True, base_ref="HEAD")
                    self.assertEqual((res["ok"], res["doctor"], res["hook_results"]), (False, None, None))
                    self.assertTrue(any("without gaps" in e for e in res["manifest_errors"]), res["manifest_errors"])
                    audit = audit_harness(str(repo), base_ref="HEAD", record_trail=False)
                    self.assertEqual((audit["drifted"], audit["manifest_errors"]), (True, res["manifest_errors"]))
            self.assertEqual(logs.started(), [])

    def test_hooks_are_matched_by_one_shared_first_declaration_wins_helper(self) -> None:
        from factonio.harness import reports
        from factonio.harness.schema_parts import batches

        first, dup = {"name": " lint ", "batch": 1}, {"name": "lint", "batch": 2}
        self.assertEqual(hs.hooks_by_name([first, "junk", {"name": "  "}, None, dup, {"name": "db"}]),
                         {"lint": first, "db": {"name": "db"}})
        self.assertIs(reports.hooks_by_name, hs.hooks_by_name)
        self.assertIs(batches.hooks_by_name, hs.hooks_by_name)

    def test_v5_keeps_every_v4_capability(self) -> None:
        hooks = [_plain("o11y", 1, kind="o11y_check"), {**_plain("lint", 1, kind="static_check"),
                                                       "report": SARIF_REPORT}]
        waivers = [{"gap": "mutation", "reason": "later"}]
        self.assertEqual(hs.validate_manifest(_manifest(hooks, gap_waivers=waivers, stack=["python"])), [])
        self.assertTrue(hs.is_v3_plus_manifest(_manifest(hooks)))

    def test_duplicate_names_unknown_keys_and_conflicting_batch_keys_fail_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicate hook name 'lint'"):
            hs.validate_hooks([_plain("lint", 1), _plain("lint", 2)])
        with self.assertRaisesRegex(ValueError, "unknown key"):
            hs.validate_hooks([_plain("lint", 1, batches=1)])
        text = '[{"name": "lint", "kind": "custom", "command": "x", "batch": 1, "batch": 2}]'
        with self.assertRaisesRegex(ValueError, "declares `batch` more than once"):
            hs.validate_hooks(text)
        self.assertEqual(hs.validate_hooks('[{"name": "lint", "kind": "custom", "command": "x", "batch": 1}]')[0]
                         ["batch"], 1)
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            (repo / ".factonio").mkdir()
            (repo / ".factonio" / "harness.json").write_text(json.dumps(_manifest([])).replace(
                '"hooks": []', '"hooks": [' + text[1:-1] + "]"), encoding="utf-8")
            info = hr.discover_harness(repo)
            self.assertIn("declares `batch` more than once", info["manifest_error"])

    def test_migrate_never_downgrades_v5_and_keeps_v3_v4_defaults(self) -> None:
        v5 = _manifest([_plain("lint", 1), _plain("db", 2)])
        self.assertEqual(hs.migrate_manifest(v5), v5)
        self.assertEqual(hs.migrate_manifest(_manifest([_plain("lint")], 3))["schema_version"], 4)
        self.assertEqual(hs.migrate_manifest(_manifest([_plain("lint")], 4))["schema_version"], 4)
        run = harness_cli()
        with isolated_hermes_home() as home:
            repo = _v5_repo(home, [_plain("lint", 1), _plain("db", 2)])
            before = (repo / ".factonio" / "harness.json").read_bytes()
            summary = hr.summarize_harness_readonly(repo)
            self.assertEqual((summary["has_manifest_error"], summary["required_hooks"]), (False, 2))
            for extra in (("--dry-run",), ()):
                code, out, _ = run("harness", "migrate", str(repo), "--json", *extra)
                res = json.loads(out)
                self.assertEqual((code, res["already_current"], res["schema_version"], res["written"]),
                                 (0, True, 5, False), res)
            self.assertEqual((repo / ".factonio" / "harness.json").read_bytes(), before)

    def test_verify_md_never_renders_or_parses_a_batch(self) -> None:
        from factonio.harness.markdown import md_v5_key_errors, parse_md_hooks, render_verify_md

        manifest = _manifest([_plain("lint", 1), _plain("db", 2, optional=True)], repo="r")
        text = render_verify_md(manifest)
        self.assertIn("(schema_version 5)", text)
        self.assertIn("- **lint** (`custom`, required): `run lint`\n", text)
        self.assertNotIn("batch", text)
        hooks = text.split("## Hooks", 1)[1]
        self.assertEqual(md_v5_key_errors(hooks), [])
        # a hand-written Markdown schedule is never parsed (so never normalized): it is refused instead
        body = "- **lint** (`custom`, required): `true` [batch: `1`]\n- **suite** (`custom`): `true`\n"
        self.assertEqual([sorted(h) for h in parse_md_hooks(body)], [["command", "kind", "name", "optional"]] * 2)
        self.assertEqual(md_v5_key_errors(body),
                         ["hook 'lint' declares `batch`; declare batches in .factonio/harness.json hooks"])
        # only a metadata key counts: `batch:` text inside a backticked value or in prose is never a declaration
        values = ('- **a** (`custom`): `true` [report: `{"reason":"Known flaky batch: investigate"}`]\n'
                  "- **b** (`custom`): `true` nightly, batch: not a schedule\n"
                  "- **c** (`custom`): `true` [covers: `batch: x`, `y`; report: `batch: `]\n")
        self.assertEqual(md_v5_key_errors(values), [])
        self.assertEqual(md_v5_key_errors(values.replace("investigate\"}`]", "investigate\"}`; batch: `1`]")),
                         ["hook 'a' declares `batch`; declare batches in .factonio/harness.json hooks"])

    def test_init_writes_v5_for_batched_hooks_keeps_it_on_force_and_refuses_a_broken_schedule(self) -> None:
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            res = bootstrap_verify_harness(str(repo), hooks=[_plain("lint", 1), _plain("db", 2)])
            self.assertEqual((res["written"], res["manifest"]["schema_version"]), (True, 5), res)
            again = bootstrap_verify_harness(str(repo), force=True)
            self.assertEqual((again["manifest"]["schema_version"], again["preserved_hooks"]), (5, True))
            self.assertEqual([(h["name"], h["batch"]) for h in again["manifest"]["hooks"]], [("lint", 1), ("db", 2)])
            with self.assertRaisesRegex(ValueError, "partial batch schedule"):
                bootstrap_verify_harness(str(repo), force=True, hooks=[_plain("lint", 1), _plain("db")])
            flat = bootstrap_verify_harness(str(repo), force=True, dry_run=True, hooks=[_plain("lint")])
            self.assertEqual((flat["manifest"]["schema_version"], flat["manifest"]["hooks"]),
                             (5, hs.validate_hooks([_plain("lint")])))  # a flat v5 plan, never downgraded
            path = repo / ".factonio" / "harness.json"
            _set_hooks(repo, [_plain("lint", 1), _plain("db", 3)])
            for raw in (None, '"batch": 2, "batch": 1', '"batch": 1, "batch": 1'):  # gapped, conflicting, equal
                if raw is not None:
                    _set_hooks(repo, [_plain("lint", 1), _plain("db", 2)])
                    path.write_text(path.read_text(encoding="utf-8").replace('"batch": 1', raw), encoding="utf-8")
                before = path.read_bytes()
                explicit = [] if raw is None else [{"hooks": [_plain("lint", 1)]}]  # explicit hooks replace a gap
                for kw in ({}, {"dry_run": True}, *explicit):
                    with self.subTest(raw=raw, kw=kw), \
                            self.assertRaisesRegex(ValueError, "Refusing to regenerate over an invalid batch schedule"):
                        bootstrap_verify_harness(str(repo), force=True, **kw)
                    self.assertEqual(path.read_bytes(), before)
            fresh = _make_repo(home, "plain")
            self.assertEqual(bootstrap_verify_harness(str(fresh), hooks=[_plain("lint")])["manifest"]
                             ["schema_version"], 4)

    def test_force_refuses_v5_hooks_it_cannot_decode_and_keeps_every_byte(self) -> None:
        from factonio.harness import bootstrap_verify_harness
        from factonio.harness.prove_parts.bootstrap_steps import prior_hooks

        hooks = [{**_plain("browser", 1), "resources": {"browser": 1}}]
        text = json.dumps(hooks)

        def tree(repo: Path) -> dict[str, bytes]:
            return {str(p): p.read_bytes() for p in (repo / ".factonio").rglob("*") if p.is_file()}

        def rewrite(repo: Path, change: Any) -> None:
            path = repo / ".factonio" / "harness.json"
            path.write_text(change(json.loads(path.read_text(encoding="utf-8"))), encoding="utf-8")

        with isolated_hermes_home() as home:
            repo = _v5_repo(home, hooks)
            for label, value in (("json-string", text), ("native", hooks)):  # controls: kept whole
                rewrite(repo, lambda m, v=value: json.dumps({**m, "hooks": v}))
                for kw in ({"dry_run": True}, {}):
                    with self.subTest(label, kw=kw):
                        res = bootstrap_verify_harness(str(repo), force=True, **kw)
                        self.assertEqual([(h["name"], h["batch"], h["resources"]) for h in res["manifest"]["hooks"]],
                                         [("browser", 1, {"browser": 1})])
            broken = {
                "truncated string": lambda m: json.dumps({**m, "hooks": text[:-1]}),
                "truncated flat v5 string": lambda m: json.dumps({**m, "hooks": json.dumps([_plain("lint")])[:-1]}),
                "not a list": lambda m: json.dumps({**m, "hooks": hooks[0]}),
                "claims under v4": lambda m: json.dumps({**m, "schema_version": 4, "hooks": text[:-1]}),
                "truncated file": lambda m: json.dumps({**m, "hooks": text})[:-1],
            }
            good = (repo / ".factonio" / "harness.json").read_bytes()
            for label, change in broken.items():
                (repo / ".factonio" / "harness.json").write_bytes(good)
                rewrite(repo, change)
                before = tree(repo)
                for kw in ({"dry_run": True}, {}, {"hooks": [_plain("lint", 1)]}):
                    with self.subTest(label, kw=kw):
                        with self.assertRaisesRegex(ValueError, "Refusing to regenerate over an invalid batch schedule"):
                            bootstrap_verify_harness(str(repo), force=True, **kw)
                        self.assertEqual(tree(repo), before)
            (repo / ".factonio" / "harness.json").write_bytes(good)
            rewrite(repo, broken["truncated string"])
            with self.assertRaisesRegex(ValueError, "Refusing to regenerate"):  # never read as "no prior hooks"
                prior_hooks(repo, repo / ".factonio" / "harness.json")
            legacy = {
                "absent v5 hooks": lambda m: json.dumps({k: v for k, v in m.items() if k != "hooks"}),
                "undecodable v4 hooks": lambda m: json.dumps({**m, "schema_version": 4,
                                                             "hooks": json.dumps([_plain("lint")])[:-1]}),
                "not JSON": lambda m: "{not json",
            }
            for label, change in legacy.items():  # nothing schema v5 to lose: --force still repairs
                (repo / ".factonio" / "harness.json").write_bytes(good)
                rewrite(repo, change)
                with self.subTest(label):
                    self.assertTrue(bootstrap_verify_harness(str(repo), force=True)["written"])


class TestHookBatchSchedule(unittest.TestCase):
    """The pure schedule decisions every surface shares."""

    def test_groups_ascend_by_number_and_keep_declaration_order_inside(self) -> None:
        hooks = [_plain("db", 2), _plain("lint", 1), _plain("pw", 2), _plain("fmt", 1), _plain("e2e", 3)]
        self.assertEqual(hs.batch_groups(hooks), [(1, 3), (0, 2), (4,)])
        self.assertEqual(hs.batch_groups([_plain("a"), _plain("b")]), [(0, 1)])
        self.assertEqual(hs.batch_groups([]), [])
        self.assertEqual(hs.batch_groups([hooks[0], hooks[4]]), [(0,), (1,)])  # a filtered subset: no empty group
        self.assertEqual(hr.hook_schedule([*hooks[:2], {**hooks[2], "exclusive": True}], True, (0, 2)), [(2,), (0,)])
        self.assertEqual(hr.hook_schedule(hooks, False, (2, 0)), [(2,), (0,)])

    def test_a_completed_required_failure_stops_and_names_every_later_hook_in_order(self) -> None:
        self.assertTrue(hs.stops_after([{"ok": True, "optional": False}, {"ok": False, "optional": False}]))
        self.assertFalse(hs.stops_after([{"ok": False, "optional": True}, {"ok": True, "optional": False}]))
        self.assertTrue(hs.stops_after([{"ok": None}]))
        self.assertFalse(hs.stops_after([]))
        hooks = [_plain("z", 3), _plain("a", 1), _plain("m", 2), _plain("b", 3)]
        self.assertEqual(hs.blocked_names(hooks, hs.batch_groups(hooks)[1:]), ["z", "m", "b"])


class TestHookBatchExecution(unittest.TestCase):
    """Real commands: each batch is joined before the next starts and a required failure stops later batches."""

    def _run(self, repo: Path, **kw: Any) -> dict[str, Any]:
        from factonio.harness import run_harness_hooks

        with approval_stub(), mock.patch.object(hr.os, "cpu_count", return_value=8):
            return run_harness_hooks(repo, **kw)

    def test_suites_wait_for_lint_then_overlap(self) -> None:
        with isolated_hermes_home() as home:
            logs = _Logs(home)
            hooks = [logs.hook("db", 2, partner="pw"), logs.hook("pw", 2, partner="db"), logs.hook("lint", 1, sleep=0.3)]
            res = self._run(_v5_repo(home, hooks), parallel_hooks=True)
            self.assertEqual((res["ok"], res["ran"], res["passed"]), (True, 3, 3), res)
            self.assertNotIn("not_run", res)
            self.assertEqual([r["name"] for r in res["results"]], ["db", "pw", "lint"])  # manifest order
            lint_end = logs.span("lint")[1]
            self.assertLessEqual(lint_end, min(logs.span("db")[0], logs.span("pw")[0]))
            self.assertEqual(logs.started()[0], "lint")

    def test_an_exclusive_required_failure_still_runs_its_peer_and_blocks_later_batches(self) -> None:
        for parallel in (True, False):
            with self.subTest(parallel=parallel), isolated_hermes_home() as home:
                logs = _Logs(home)
                hooks = [logs.hook("late", 3), logs.hook("peer", 1), logs.hook("mid-opt", 2, optional=True),
                         logs.hook("excl", 1, code=1, exclusive=True), logs.hook("mid", 2)]
                res = self._run(_v5_repo(home, hooks), parallel_hooks=parallel)
                self.assertEqual(res["ok"], False)
                self.assertEqual((res["ran"], res["passed"], res["failed_required"]), (2, 1, ["excl"]))
                self.assertEqual([r["name"] for r in res["results"]], ["peer", "excl"])
                self.assertEqual(res["not_run"], ["late", "mid-opt", "mid"])
                self.assertEqual(sorted(logs.started()), ["excl", "peer"])
                if parallel:  # the exclusive hook runs alone first inside its batch
                    self.assertEqual(logs.started(), ["excl", "peer"])

    def test_serial_runs_keep_declaration_order_inside_ascending_batches(self) -> None:
        with isolated_hermes_home() as home:
            logs = _Logs(home)
            hooks = [logs.hook("c", 2), logs.hook("a", 1), logs.hook("d", 2), logs.hook("b", 1), logs.hook("e", 3)]
            with mock.patch.dict(hr.os.environ, {hr.PARALLEL_HOOKS_ENV: ""}):
                res = self._run(_v5_repo(home, hooks))
            self.assertTrue(res["ok"], res)
            self.assertEqual(logs.started(), ["a", "b", "c", "d", "e"])

    def test_optional_failures_stay_visible_without_blocking(self) -> None:
        with isolated_hermes_home() as home:
            logs = _Logs(home)
            hooks = [logs.hook("opt", 1, code=1, optional=True), logs.hook("lint", 1), logs.hook("suite", 2)]
            res = self._run(_v5_repo(home, hooks), parallel_hooks=True)
            self.assertEqual((res["ok"], res["ran"], res["passed"], res["failed_required"]), (True, 3, 2, []), res)
            self.assertNotIn("not_run", res)
            self.assertTrue(any("Optional hook 'opt'" in w for w in res["warnings"]), res["warnings"])

    def test_timeout_failed_report_and_flaky_outcome_each_stop_later_batches(self) -> None:
        with isolated_hermes_home() as home:
            logs = _Logs(home)
            flaky = ("import os, sys; p = 'flaky-state'; first = not os.path.exists(p); open(p, 'a').close(); "
                     "sys.exit(1 if first else 0)")
            cases = {
                "timeout": {**logs.hook("gate", 1, sleep=5), "timeout": 1},
                "report": {"name": "gate", "kind": "static_check", "command": [sys.executable, "-c", "pass"],
                           "report": SARIF_REPORT, "batch": 1},
                "flaky": {"name": "gate", "kind": "custom", "command": [sys.executable, "-c", flaky], "flake_runs": 2,
                          "batch": 1},
            }
            repo = _v5_repo(home, [logs.hook("after", 2)])
            for label, gate in cases.items():
                with self.subTest(label):
                    (repo / "flaky-state").unlink(missing_ok=True)
                    _set_hooks(repo, [gate, logs.hook("after", 2)])
                    res = self._run(repo)
                    self.assertEqual((res["ok"], res["failed_required"], res["not_run"]), (False, ["gate"], ["after"]),
                                     res)
                    self.assertEqual(res["ran"], 1)
            self.assertNotIn("after", logs.started())

    def test_a_runner_abort_stays_an_error_and_is_never_relabelled_as_a_batch_stop(self) -> None:
        real, started = hr._execute_hook, []

        def execute(entry: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
            started.append(entry["name"])
            if entry["name"] == "lint":
                raise EnvRunnerError("runner died")
            return real(entry, *args, **kwargs)

        with isolated_hermes_home() as home:
            logs = _Logs(home)
            repo = _v5_repo(home, [logs.hook("lint", 1), logs.hook("suite", 2)])
            with mock.patch.object(hr, "_execute_hook", execute):
                res = self._run(repo)
        self.assertEqual((started, res["ok"], res["results"]), (["lint"], False, []))
        self.assertEqual(res["error"], hr.SESSION_FAILED_ERROR.format("runner died"))
        # every unfinished hook is accounted for (spec acceptance 10), under the runner error, never as a batch stop
        self.assertEqual((res["not_run"], res["failed_required"]), (["lint", "suite"], []))
        self.assertEqual(hr.not_run_reason(res), "the hook run stopped on an error")

    def test_kind_filters_project_onto_the_validated_plan(self) -> None:
        with isolated_hermes_home() as home:
            logs = _Logs(home)
            hooks = [{**logs.hook("lint", 1, code=1), "kind": "static_check"}, logs.hook("unit", 2),
                     {**logs.hook("types", 3), "kind": "static_check"}]
            repo = _v5_repo(home, hooks)
            res = self._run(repo, kinds=["static_check"])
            self.assertEqual(([r["name"] for r in res["results"]], res["not_run"]), (["lint"], ["types"]))
            self.assertEqual(self._run(repo, kinds=["custom"])["results"][0]["name"], "unit")
            _set_hooks(repo, [*hooks[:2], {**hooks[2], "batch": 4}])  # a gap outside the filter still blocks it
            with self.assertRaisesRegex(ValueError, "no hook declares batch 3"):
                self._run(repo, kinds=["custom"])

    def test_unbatched_v4_keeps_running_after_a_required_failure(self) -> None:
        with isolated_hermes_home() as home:
            logs = _Logs(home)
            repo = _v5_repo(home, [{**logs.hook("lint", None, code=1), "exclusive": True}, logs.hook("suite", None)])
            _set_hooks(repo, json.loads((repo / ".factonio" / "harness.json").read_text())["hooks"],
                       schema_version=4)
            res = self._run(repo, parallel_hooks=True)
            self.assertEqual((res["ok"], res["ran"], res["failed_required"]), (False, 2, ["lint"]))
            self.assertNotIn("not_run", res)
            self.assertEqual(set(res), {"ok", "ran", "passed", "failed_required", "warnings", "results"})

    def test_an_invalid_schedule_runs_no_setup_doctor_or_hook(self) -> None:
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            logs = _Logs(home)
            repo = _v5_repo(home, [logs.hook("lint", 1), logs.hook("suite", None)])
            marker = home / "doctor-ran"
            data = _set_hooks(repo, json.loads((repo / ".factonio" / "harness.json").read_text())["hooks"],
                              setup_steps=[{"cwd": ".", "argv": ["touch", str(home / "setup-ran")]}])
            data["phases"]["doctor"] = [f"touch {marker}"]
            (repo / ".factonio" / "harness.json").write_text(json.dumps(data), encoding="utf-8")
            _commit_all(repo, "broken schedule")
            with approval_stub():
                res = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertFalse(res["ok"])
            self.assertTrue(any("partial batch schedule" in e for e in res["manifest_errors"]), res["manifest_errors"])
            self.assertEqual((res["doctor"], res["hook_results"]), (None, None))
            self.assertFalse(marker.exists() or (home / "setup-ran").exists() or logs.started())


class TestHookBatchEvidence(unittest.TestCase):
    """Completed results and blocked names stay apart on every surface; missing evidence never passes."""

    HOOKS = staticmethod(lambda logs: [logs.hook("db", 2), logs.hook("lint", 1, code=1), logs.hook("pw", 2),
                                       logs.hook("opt", 1, code=1, optional=True)])

    def test_check_json_and_text_label_blocked_hooks_separately(self) -> None:
        from factonio.harness import check_harness

        run = harness_cli()
        with isolated_hermes_home() as home:
            logs = _Logs(home)
            repo = _v5_repo(home, self.HOOKS(logs))
            with approval_stub():
                res = check_harness(str(repo), run_hooks=True, parallel_hooks=True)
                code, out, _ = run("harness", "check", str(repo), "--run-hooks")
                jcode, jout, _ = run("harness", "check", str(repo), "--run-hooks", "--json")
            hooks = res["hook_results"]
            self.assertEqual((res["ok"], hooks["ran"], hooks["passed"], hooks["failed_required"], hooks["not_run"]),
                             (False, 2, 0, ["lint"], ["db", "pw"]))
            self.assertEqual([r["name"] for r in hooks["results"]], ["lint", "opt"])
            self.assertIn("Required hook 'lint' failed", res["errors"])
            self.assertTrue(any("Optional hook 'opt'" in w for w in res["warnings"]))
            self.assertEqual((jcode, json.loads(jout)["hook_results"]["not_run"]), (1, ["db", "pw"]))
            self.assertEqual(code, 1)
            self.assertIn("  Hooks: [FAIL] lint (exit 1)", out)
            self.assertIn("  Hooks: [NOT RUN] db (a required hook failed in an earlier batch)", out)
            self.assertIn("  Hooks: [NOT RUN] pw (a required hook failed in an earlier batch)", out)
            self.assertNotIn("[FAIL] db", out)

    def test_mechanical_checks_keep_every_required_hook_and_name_the_blocked_ones(self) -> None:
        from factonio.harness import run_mechanical_checks

        with isolated_hermes_home() as home:
            logs = _Logs(home)
            repo = _v5_repo(home, self.HOOKS(logs))
            with approval_stub():
                res = run_mechanical_checks(str(repo))
            self.assertEqual((res["ok"], res["hooks_ok"], res["not_run_hooks"]), (False, False, ["db", "pw"]))
            self.assertEqual([h["name"] for h in res["required_hooks"]], ["db", "lint", "pw"])
            self.assertEqual([(h["name"], h["ok"]) for h in res["hook_results"]], [("lint", False)])
            self.assertEqual([(h["name"], h["ok"]) for h in res["optional_hook_results"]], [("opt", False)])

    def test_mechanical_checks_keep_a_batched_optional_failure_visible_without_blocking(self) -> None:
        from factonio.harness import run_mechanical_checks

        run = harness_cli()
        with isolated_hermes_home() as home:
            logs = _Logs(home)
            repo = _v5_repo(home, [logs.hook("opt", 1, code=1, optional=True), logs.hook("lint", 1),
                                   logs.hook("suite", 2)])
            with approval_stub():
                res = run_mechanical_checks(str(repo))
                self.assertEqual(sorted(logs.started()), ["lint", "opt", "suite"])
                code, out, _ = run("harness", "run-mechanical-checks", str(repo))
            self.assertEqual((res["ok"], res["errors"]), (True, []), res)
            self.assertEqual([(h["name"], h["ok"]) for h in res["hook_results"]], [("lint", True), ("suite", True)])
            self.assertEqual([(h["name"], h["ok"], h["kind"]) for h in res["optional_hook_results"]],
                             [("opt", False, "custom")])
            self.assertNotIn("not_run_hooks", res)
            self.assertEqual(code, 0, out)
            self.assertIn("  Optional: [FAIL] opt (display-only, never blocks)", out)

    def test_the_saved_receipt_keeps_the_blocked_names_additively(self) -> None:
        from factonio.orchestrator.mechanical_verify import mv_receipt

        head = "a" * 40
        t = {"target_mode": "local", "full_repo": "acme/svc", "head_sha": head, "pr": None, "branch": "b",
             "base_branch": "main", "unit": None}
        ci = {"status": "pass", "ok": True, "ran": True}
        fields = {"harness_present": True, "mechanical_checks": {"ran": True, "ok": False, "status": "fail"},
                  "required_hooks": [{"name": n, "kind": "custom", "optional": False} for n in ("db", "lint")],
                  "hook_results": [{"name": "lint", "ok": False}], "public_errors": ["Required hook 'lint' failed"]}
        receipt = mv_receipt(t, ci, {**fields, "not_run_hooks": ["db", "opt", "db", "", 7]})
        self.assertEqual((receipt["status"], receipt["not_run_hooks"]), ("fail", ["db", "opt"]))
        self.assertEqual([h["name"] for h in receipt["hook_results"]], ["lint"])  # never fabricated outcomes
        self.assertEqual(mv_receipt(t, ci, receipt)["not_run_hooks"], ["db", "opt"])  # survives re-evaluation
        for absent in ({}, {"not_run_hooks": []}, {"not_run_hooks": "db"}):
            with self.subTest(absent=absent):
                self.assertNotIn("not_run_hooks", mv_receipt(t, ci, {**fields, **absent}))

    def test_pinned_mechanical_verification_names_blocked_hooks_and_never_awards_a_fast_path(self) -> None:
        from factonio.harness import run_mechanical_verify_local
        from factonio.orchestrator.mechanical_verify import MV_RECEIPT_FIELDS
        from factonio.verification import formal as fv

        with isolated_hermes_home() as home:
            logs = _Logs(home)
            repo = _v5_repo(home, self.HOOKS(logs))
            head = str(hr.head_commit(repo))
            approve_test_repo(repo)
            mv = run_mechanical_verify_local(str(repo), head_sha=head, base_ref=head)
            self.assertEqual(mv["mechanical_checks"]["status"], "fail")
            self.assertEqual(mv["not_run_hooks"], ["db", "pw"])
            self.assertEqual([h["name"] for h in mv["required_hooks"]], ["db", "lint", "pw"])
            self.assertEqual([h["name"] for h in mv["hook_results"]], ["lint"])
            self.assertEqual([h["name"] for h in mv["optional_hook_results"]], ["opt"])
            from factonio.orchestrator.mechanical_verify import mv_receipt

            saved = mv_receipt({"target_mode": "local", "full_repo": "acme/svc", "head_sha": head, "pr": None,
                                "branch": "b", "base_branch": "main", "unit": None},
                               {"status": "pass", "ok": True, "ran": True}, mv)
            self.assertEqual((saved["status"], saved["not_run_hooks"]), ("fail", ["db", "pw"]))
            self.assertEqual([h["name"] for h in saved["optional_hook_results"]], ["opt"])
            self.assertIn("Not run (a required hook failed in an earlier batch): db, pw", mv["public_errors"])
            receipt = fv.build_mechanical_verify_evidence(
                target_mode="local", repo="acme/svc", head_sha=head, branch="b", base_branch="main",
                ci_gate={"status": "pass", "ok": True, "ran": True},
                **{k: mv[k] for k in MV_RECEIPT_FIELDS if k in mv})
            self.assertEqual(receipt["status"], "fail")
            self.assertIn("Not run (a required hook failed in an earlier batch): db, pw", receipt["public_errors"])
            self.assertEqual(fv.derive_fast_path_from_receipt(receipt, rigor="standard")["diff_mode"], "full")
            # even completed passing results alone cannot earn the fast path while required evidence is missing
            fast = fv.evaluate_verification_fast_path(
                enabled=True, required_hooks=mv["required_hooks"], hook_results=[{"name": "lint", "ok": True}],
                mechanical_checks_result={"ran": True, "ok": True}, holdout_scenarios=[], has_ui=False)
            self.assertEqual(fast["diff_mode"], "full")


class TestHookBatchFlatV5(unittest.TestCase):
    """Batches are all or none: a schema-v5 manifest without any ``batch`` is today's flat plan, digest and result."""

    def test_flat_v5_has_the_flat_v4_digest_and_reaches_the_same_approval_refusal(self) -> None:
        hooks = [{"name": n, "kind": "custom", "command": ["true"]} for n in ("lint", "db", "browser")]
        digests = {v: ha.compute_harness_command_digest(_manifest(hooks, v))[0] for v in (4, 5)}
        self.assertEqual(digests[4], digests[5])
        run = harness_cli()
        refusals = {}
        for version in (4, 5):
            with self.subTest(version=version), isolated_hermes_home() as home:
                repo = _v5_repo(home, hooks)
                if version == 4:
                    _set_hooks(repo, hooks, schema_version=4)
                    _commit_all(repo, "v4")
                code, out, _ = run("harness", "check", str(repo), "--run-hooks", "--parallel-hooks", "--json")
                res = json.loads(out)
                self.assertEqual((code, res["manifest_errors"], res["hook_results"]), (1, [], None), res)
                refusals[version] = [e for e in res["errors"] if "not approved" in e]
                self.assertEqual(len(refusals[version]), 1, res["errors"])
                self.assertEqual(len(res["errors"]), 1, res["errors"])
        prefixes = {v: r[0].split("live digest ", 1)[1][:12] for v, r in refusals.items()}
        self.assertEqual(prefixes[4], prefixes[5])  # both refusals name the same live digest

    def test_flat_v5_runs_every_hook_after_a_required_failure_with_the_v4_result_shape(self) -> None:
        from factonio.harness import run_harness_hooks, run_mechanical_checks

        shapes = {}
        for version in (4, 5):
            with self.subTest(version=version), isolated_hermes_home() as home:
                logs = _Logs(home)
                hooks = [logs.hook("lint", None, code=1), logs.hook("opt", None, code=1, optional=True),
                         logs.hook("suite", None)]
                repo = _v5_repo(home, hooks)
                if version == 4:
                    _set_hooks(repo, hooks, schema_version=4)
                    _commit_all(repo, "v4")
                with approval_stub():
                    res = run_harness_hooks(repo, parallel_hooks=True)
                    mc = run_mechanical_checks(str(repo))
                self.assertEqual((res["ok"], res["ran"], res["failed_required"]), (False, 3, ["lint"]), res)
                self.assertEqual(set(res), {"ok", "ran", "passed", "failed_required", "warnings", "results"})
                self.assertFalse({"not_run_hooks", "optional_hook_results"} & set(mc), mc)
                shapes[version] = (sorted(mc), [(h["name"], h["ok"]) for h in mc["hook_results"]])
        self.assertEqual(shapes[4], shapes[5])


class TestHookBatchMarkdownFallback(unittest.TestCase):
    """Batch schedules live only in harness.json: any ``batch:`` on a verify.md hook line is refused before setup,
    Doctor or any hook on every hook-reading surface, and init never regenerates it away; a flat verify.md fallback
    of a schema-v5 harness.json without ``hooks`` still runs."""

    PLANS = {"single": ("[batch: `1`]", ""), "repeated": ("[batch: `2`; batch: `1`]", "[batch: `2`]"),
             "equal-repeat": ("[batch: `1`; batch: `1`]", "[batch: `1`]"), "gap": ("[batch: `1`]", "[batch: `3`]"),
             "bad-type": ("[batch: `1`]", "[batch: `oops`]"), "valid": ("[batch: `1`]", "[batch: `2`]"),
             "schema-v4": ("[batch: `1`]", "[batch: `2`]"), "json-hooks": ("[batch: `1`]", "[batch: `2`]"),
             "flat": ("", "")}
    MARKERS = ("setup-ran", "doctor-ran", "lint-ran", "suite-ran")
    REFUSAL = "verify.md hook 'lint' declares `batch`; declare batches in .factonio/harness.json hooks"

    def _repo(self, home: Path, plan: str) -> Path:
        repo = _harnessed_repo(home)
        hp, mp = repo / ".factonio" / "harness.json", repo / ".factonio" / "verify.md"
        data = json.loads(hp.read_text(encoding="utf-8"))
        lint_cmd, suite_cmd = f"touch {home / 'lint-ran'}", f"touch {home / 'suite-ran'}"
        if plan == "json-hooks":  # harness.json's own (flat) hooks are the effective plan; verify.md still refused
            data["hooks"] = [{"name": n, "kind": "custom", "command": c} for n, c in (("lint", lint_cmd), ("suite", suite_cmd))]
        else:
            data.pop("hooks")
        touch = f"from pathlib import Path; Path({str(home / 'setup-ran')!r}).touch()"
        data.update(schema_version=4 if plan == "schema-v4" else 5, setup_steps=[{"cwd": ".", "argv": [sys.executable, "-c", touch]}])
        data["phases"]["doctor"] = [f"touch {home / 'doctor-ran'}"]
        hp.write_text(json.dumps(data), encoding="utf-8")
        lint, suite = self.PLANS[plan]
        mp.write_text(mp.read_text(encoding="utf-8").split("## Hooks", 1)[0] + "## Hooks\n\n"
                      f"- **lint** (`custom`, required): `{lint_cmd}` {lint}\n"
                      f"- **suite** (`custom`, required): `{suite_cmd}` {suite}\n", encoding="utf-8")
        _commit_all(repo, f"verify.md {plan} schedule")
        approve_test_repo(repo)  # the real owner approval of this exact digest, never a stubbed match
        return repo

    @staticmethod
    def _surfaces() -> dict[str, Any]:
        from factonio.harness import check_harness, run_mechanical_checks, run_mechanical_verify_local

        def mv(repo: Path) -> dict[str, Any]:
            head = str(hr.head_commit(repo))
            return run_mechanical_verify_local(str(repo), head_sha=head, base_ref=head)

        return {"check": lambda repo: check_harness(str(repo), run_doctor=True, run_hooks=True),
                "mechanical-checks": lambda repo: run_mechanical_checks(str(repo)), "mechanical-verification": mv}

    def _ran(self, home: Path) -> list[str]:
        return [m for m in self.MARKERS if (home / m).exists()]

    def test_a_verify_md_batch_runs_nothing_on_check_and_mechanical_surfaces(self) -> None:
        for surface, run in self._surfaces().items():
            for plan in sorted(set(self.PLANS) - {"flat"}):
                with self.subTest(surface=surface, plan=plan), isolated_hermes_home() as home:
                    res = run(self._repo(home, plan))
                    self.assertEqual(self._ran(home), [], res)
                    self.assertIs(res.get("ok", (res.get("mechanical_checks") or {}).get("ok")), False, res)
                    self.assertFalse(res.get("hook_results"), res)
                    errors = " ".join(map(str, res.get("manifest_errors") or res.get("errors")
                                          or res.get("public_errors") or []))
                    self.assertIn(self.REFUSAL, errors, res)

    def test_a_verify_md_batch_is_refused_by_the_hook_runner_and_selection(self) -> None:
        for plan in ("single", "repeated", "equal-repeat", "valid", "json-hooks"):
            with self.subTest(plan=plan), isolated_hermes_home() as home:
                repo = self._repo(home, plan)
                explicit = [{"name": "lint", "kind": "custom", "command": "true"}]
                calls = ((hr.run_harness_hooks, (repo,), {}), (hr.run_harness_hooks, (repo,), {"parallel_hooks": True}),
                         (hr.run_harness_hooks, (repo,), {"hooks": explicit}), (hr.selected_hooks, (repo, None, None), {}))
                for call, args, kw in calls:
                    with mock.patch.object(hr, "runner_session_scope", side_effect=AssertionError("runner opened")), \
                            self.assertRaisesRegex(ValueError, re.escape(self.REFUSAL)):
                        call(*args, **kw)
                self.assertEqual(self._ran(home), [])

    def test_a_verify_md_batch_or_claim_refuses_standalone_setup_though_the_approval_still_matches(self) -> None:
        with isolated_hermes_home() as home:
            repo = self._repo(home, "flat")
            steps = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))["setup_steps"]
            path = repo / ".factonio" / "verify.md"
            text = path.read_text(encoding="utf-8")
            lint = f"`touch {home / 'lint-ran'}` "
            for declared, key in (("[batch: `1`]", "batch"), ('[resources: `{"browser": 1}`]', "resources")):
                with self.subTest(declared=declared):
                    path.write_text(text.replace(lint, lint + declared), encoding="utf-8")
                    self.assertIs(ha.require_harness_approved(repo, setup_steps=steps)["approved"], True)
                    with mock.patch.object(hr, "runner_session_scope", side_effect=AssertionError("runner opened")):
                        res = hr.run_setup_steps(repo, steps, 30)
                    self.assertEqual((res["ok"], res["status"], self._ran(home)), (False, "fail", []), res)
                    self.assertIn(f"setup did not run: verify.md hooks are invalid (verify.md hook 'lint' declares `{key}`",
                                  res["error"])
            path.write_text(text, encoding="utf-8")
            res = hr.run_setup_steps(repo, steps, 30)
            self.assertEqual((res["ok"], res["error"], self._ran(home)), (True, None, ["setup-ran"]), res)

    def test_prove_red_never_runs_the_setup_of_a_base_with_an_invalid_plan(self) -> None:
        from factonio.harness import prove_red_before_green

        def prove(repo: Path) -> dict[str, Any]:
            base = str(hr.head_commit(repo))
            (repo / "fixed.txt").write_text("", encoding="utf-8")  # only the live checkout passes
            return prove_red_before_green(str(repo), base_ref=base, command="test -f fixed.txt")

        gapped = [_plain("lint", 1), _plain("suite", 3)]
        repeated = json.dumps(_plain("lint", 1))[:-1] + ', "batch": 1}'
        for label, plan, hooks, why in (("markdown", "valid", None, self.REFUSAL), ("gapped", "flat", gapped, "without gaps"),
                                        ("repeated", "flat", repeated, "more than once")):
            with self.subTest(label), isolated_hermes_home() as home:
                repo = self._repo(home, plan)
                if hooks is not None:
                    path = repo / ".factonio" / "harness.json"
                    raw = f"[{hooks}]" if isinstance(hooks, str) else json.dumps(hooks)
                    path.write_text(path.read_text(encoding="utf-8").rstrip()[:-1] + f', "hooks": {raw}}}', encoding="utf-8")
                    _commit_all(repo, label)
                with approval_stub():
                    try:
                        error = str(prove(repo)["errors"])
                    except ValueError as exc:  # a repeated key leaves no plan to report on
                        error = str(exc)
                self.assertIn("prove-red refuses a base harness with an invalid hook plan: ", error)
                self.assertIn(why, error)
                self.assertEqual(self._ran(home), [])
        with isolated_hermes_home() as home:
            res = prove(self._repo(home, "flat"))
            self.assertEqual((res["red_proven"], self._ran(home)), (True, ["setup-ran"]), res)

    def test_init_refuses_a_verify_md_batch_and_writes_nothing(self) -> None:
        from factonio.harness import bootstrap_verify_harness

        for plan in ("single", "repeated", "gap", "valid", "json-hooks"):
            with self.subTest(plan=plan), isolated_hermes_home() as home:
                repo = self._repo(home, plan)
                hdir = repo / ".factonio"
                before = {p.name: p.read_bytes() for p in hdir.iterdir() if p.is_file()}
                for kw in ({}, {"dry_run": True}, {"force": True}, {"force": True, "dry_run": True},
                           {"force": True, "hooks": [_plain("lint", 1)]}):
                    with self.assertRaisesRegex(ValueError, re.escape(self.REFUSAL)):
                        bootstrap_verify_harness(str(repo), **kw)
                    self.assertEqual({p.name: p.read_bytes() for p in hdir.iterdir() if p.is_file()}, before, kw)
                self.assertEqual(self._ran(home), [])

    def test_a_flat_verify_md_fallback_on_schema_v5_still_runs_everything(self) -> None:
        for surface, run in self._surfaces().items():
            with self.subTest(surface=surface), isolated_hermes_home() as home:
                res = run(self._repo(home, "flat"))
                self.assertEqual(self._ran(home), list(self.MARKERS), res)
        with isolated_hermes_home() as home:
            res = hr.run_harness_hooks(self._repo(home, "flat"))
            self.assertEqual((res["ok"], res["ran"], "not_run" in res), (True, 2, False), res)


class TestHookBatchCompletePlanPreflight(unittest.TestCase):
    """One complete-plan preflight (`harness_plan_errors`) guards Check, Mechanical Checks, Mechanical Verification,
    init and the hook runner: ``batch`` text inside a backticked metadata value is never a declaration, and the runner
    judges the original declaration (a JSON-string list's repeated key, a gapped schedule) before any selection."""

    REASON = "Known flaky batch: investigate"

    def _v4_report_repo(self, home: Path, *, md_sourced: bool, md_batch: bool = False) -> Path:
        """A flat schema-v4 harness whose JUnit hook quarantines a test with `REASON`, its verify.md rendered by
        `render_verify_md` (the hooks come from verify.md when ``md_sourced``); ``md_batch`` adds a real ``batch:``
        metadata key to that hook line."""
        from factonio.harness.markdown import render_verify_md

        repo = _harnessed_repo(home)
        rel = "out/junit.xml"
        code = f"mkdir -p out && printf '%s' '<testsuite><testcase name=\"a\"/></testsuite>' > {rel}"
        quarantine = {"test": "pkg.flaky", "owner": "team-core", "expires_at": "2027-01-31", "reason": self.REASON}
        hook = {"name": "props", "kind": "property_test", "command": code,
                "report": {"parser": "junit", "path": rel, "quarantined_tests": [quarantine]}}
        data = _set_hooks(repo, [hook], schema_version=4)
        text = render_verify_md(data)
        self.assertIn(self.REASON, text)
        if md_batch:
            text = text.replace("}]}`]\n", "}]}`; batch: `1`]\n", 1)
            self.assertIn("; batch: `1`]", text)
        (repo / ".factonio" / "verify.md").write_text(text, encoding="utf-8")
        if md_sourced:
            data.pop("hooks")
            (repo / ".factonio" / "harness.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        with (repo / ".gitignore").open("a", encoding="utf-8") as fh:
            fh.write("out/\n")
        _commit_all(repo, "flat v4 report harness")
        approve_test_repo(repo)
        return repo

    def test_a_backticked_report_reason_containing_batch_keeps_flat_v4_working_everywhere(self) -> None:
        from factonio.harness import bootstrap_verify_harness

        surfaces = TestHookBatchMarkdownFallback._surfaces()
        for md_sourced in (False, True):
            with self.subTest(md_sourced=md_sourced), isolated_hermes_home() as home:
                repo = self._v4_report_repo(home, md_sourced=md_sourced)
                for surface, run in surfaces.items():
                    res = run(repo)
                    self.assertIs(res.get("ok", (res.get("mechanical_checks") or {}).get("ok")), True,
                                  (surface, res))
                for parallel in (False, True):
                    res = hr.run_harness_hooks(repo, parallel_hooks=parallel)
                    self.assertEqual((res["ok"], res["ran"], res["passed"]), (True, 1, 1), res)
                before = (repo / ".factonio" / "harness.json").read_bytes()
                res = bootstrap_verify_harness(str(repo), force=True, dry_run=True)
                self.assertFalse(res["written"], res)
                self.assertEqual((repo / ".factonio" / "harness.json").read_bytes(), before)

    def test_a_real_batch_metadata_key_beside_that_report_is_still_refused(self) -> None:
        from factonio.harness import bootstrap_verify_harness, check_harness

        refusal = "verify.md hook 'props' declares `batch`"
        for md_sourced in (False, True):
            with self.subTest(md_sourced=md_sourced), isolated_hermes_home() as home:
                repo = self._v4_report_repo(home, md_sourced=md_sourced, md_batch=True)
                res = check_harness(str(repo), run_doctor=True, run_hooks=True)
                self.assertFalse(res["ok"], res)
                self.assertIn(refusal, " ".join(res["errors"]))
                self.assertFalse(res.get("hook_results"), res)
                with self.assertRaisesRegex(ValueError, re.escape(refusal)):
                    hr.run_harness_hooks(repo)
                with self.assertRaisesRegex(ValueError, re.escape(refusal)):
                    bootstrap_verify_harness(str(repo), force=True, dry_run=True)

    def _json_string_repo(self, home: Path, first: int, second: int) -> Path:
        """lint declares ``batch`` twice (``first`` then ``second``) inside a JSON-string ``hooks`` list."""
        repo = _v5_repo(home, [])
        lint, suite = (f"touch {home / n}" for n in ("lint-ran", "suite-ran"))
        raw = ('[{"name": "lint", "kind": "custom", "command": %s, "batch": %d, "batch": %d}, '
               '{"name": "suite", "kind": "custom", "command": %s, "batch": 2}]'
               % (json.dumps(lint), first, second, json.dumps(suite)))
        _set_hooks(repo, raw)  # type: ignore[arg-type]  # a JSON-string hooks list is a supported declaration
        _commit_all(repo, "json-string schedule")
        approve_test_repo(repo)  # the real owner approval of this exact digest, never a stubbed match
        return repo

    def test_the_runner_refuses_a_repeated_batch_in_a_json_string_hooks_list(self) -> None:
        from factonio.harness import check_harness

        for label, (first, second) in {"conflicting": (2, 1), "equal": (1, 1)}.items():
            with self.subTest(label), isolated_hermes_home() as home:
                repo = self._json_string_repo(home, first, second)
                self.assertFalse(check_harness(str(repo))["ok"])
                for kw in ({}, {"parallel_hooks": True}):
                    with mock.patch.object(hr, "runner_session_scope", side_effect=AssertionError("runner opened")), \
                            self.assertRaisesRegex(ValueError, "more than once"):
                        hr.run_harness_hooks(repo, **kw)
                with self.assertRaisesRegex(ValueError, "more than once"):
                    hr.selected_hooks(repo, None, None)
                self.assertFalse((home / "lint-ran").exists() or (home / "suite-ran").exists())

    def test_an_explicit_selection_never_runs_from_a_gapped_original_schedule(self) -> None:
        with isolated_hermes_home() as home:
            lint = {"name": "lint", "kind": "custom", "command": f"touch {home / 'lint-ran'}", "batch": 1}
            suite = {"name": "suite", "kind": "custom", "command": f"touch {home / 'suite-ran'}", "batch": 3}
            repo = _v5_repo(home, [lint, suite])
            approve_test_repo(repo)
            for kw in ({}, {"parallel_hooks": True}):
                for selection in ({"hooks": [lint]}, {"kinds": ["custom"]}, {}):
                    with self.subTest(**kw, selection=sorted(selection)), \
                            self.assertRaisesRegex(ValueError, "without gaps"):
                        hr.run_harness_hooks(repo, **selection, **kw)
            self.assertFalse((home / "lint-ran").exists() or (home / "suite-ran").exists())

    def test_valid_subsets_of_a_validated_plan_still_run(self) -> None:
        with isolated_hermes_home() as home:
            lint = {"name": "lint", "kind": "custom", "command": f"touch {home / 'lint-ran'}", "batch": 1}
            opt = {"name": "opt", "kind": "custom", "command": "true", "batch": 2, "optional": True}
            suite = {"name": "suite", "kind": "custom", "command": f"touch {home / 'suite-ran'}", "batch": 3}
            repo = _v5_repo(home, [lint, opt, suite])
            approve_test_repo(repo)
            for kw in ({}, {"parallel_hooks": True}):
                res = hr.run_harness_hooks(repo, hooks=[lint, suite], **kw)  # the required-only subset skips batch 2
                self.assertEqual((res["ok"], res["ran"]), (True, 2), res)
            self.assertTrue((home / "lint-ran").exists() and (home / "suite-ran").exists())


class TestHookBatchApproval(unittest.TestCase):
    """The owner digest binds the ordered schedule; copies and held approvals cannot move a hook between batches."""

    def test_the_digest_binds_the_schedule_and_stays_byte_identical_without_one(self) -> None:
        flat = _manifest([_plain("lint"), _plain("db")], 4)
        digest, commands = ha.compute_harness_command_digest(flat)
        self.assertNotIn("hook_batches", commands)
        legacy = json.dumps({"schema_version": ha.APPROVAL_SCHEMA_VERSION, **commands}, sort_keys=True,
                            separators=(",", ":"), ensure_ascii=True)
        import hashlib

        self.assertEqual(digest, hashlib.sha256(legacy.encode("ascii")).hexdigest())
        base = _manifest([_plain("lint", 1), _plain("db", 2), _plain("pw", 2)])
        seen = {digest, ha.compute_harness_command_digest(base)[0]}
        variants = ([_plain("lint", 1), _plain("db", 2), _plain("pw", 3)], [_plain("lint", 1), _plain("db", 1),
                    _plain("pw", 2)], [_plain("lint", 1), _plain("pw", 2), _plain("db", 2)],
                    [_plain("lint", 1), _plain("db", 2, optional=True), _plain("pw", 2)])
        for hooks in variants:
            seen.add(ha.compute_harness_command_digest(_manifest(hooks))[0])
        self.assertEqual(len(seen), 2 + len(variants))
        self.assertEqual(ha.extract_harness_commands(base)["hook_batches"][1],
                         {"hook": "db", "command": "run db", "optional": False, "batch": 2})

    def test_stale_approvals_and_reassigned_copies_are_refused_while_subsets_pass(self) -> None:
        manifest = _manifest([_plain("lint", 1), _plain("db", 2, optional=True), _plain("pw", 3)])
        digest, commands = ha.compute_harness_command_digest(manifest)
        record = {"digest": digest, "commands": commands}
        lint, db, pw = hs.validate_hooks(manifest["hooks"])
        ok = ha.evaluate_approval_match
        self.assertEqual(ok(digest, record, hooks=[lint, db, pw]), (True, None))
        self.assertEqual(ok(digest, record, hooks=[lint, pw]), (True, None))  # the required-only proof subset
        for label, hooks in {"reassigned": [{**pw, "batch": 1}], "omitted": [{k: v for k, v in pw.items()
                                                                           if k != "batch"}],
                             "substituted": [{**pw, "name": "lint"}], "requiredness": [{**db, "optional": False}]
                             }.items():
            with self.subTest(label):
                approved, reason = ok(digest, record, hooks=hooks)
                self.assertFalse(approved)
                self.assertIn("do not match the approved batch schedule", reason or "")
        flat_digest, flat_commands = ha.compute_harness_command_digest(_manifest([_plain("lint")], 4))
        approved, reason = ok(flat_digest, {"digest": flat_digest, "commands": flat_commands},
                              hooks=[{**lint, "command": "run lint"}])
        self.assertFalse(approved)  # a batched copy never runs on an unscheduled approval
        moved = ha.compute_harness_command_digest(_manifest([_plain("lint", 1), _plain("db", 2, optional=True),
                                                             _plain("pw", 2)]))[0]
        self.assertIn("commands changed", ok(moved, record)[1] or "")

    def test_a_held_approval_refuses_a_reassigned_copy(self) -> None:
        with isolated_hermes_home() as home:
            repo = _v5_repo(home, [_plain("lint", 1, command="true"), _plain("suite", 2, command="true")])
            approve_test_repo(repo)
            verdict = ha.require_harness_approved(repo, hooks=hs.validate_hooks(
                json.loads((repo / ".factonio" / "harness.json").read_text())["hooks"]))
            self.assertTrue(verdict["approved"], verdict)
            moved = [{**_plain("suite", 1, command="true"), "optional": False}]
            with self.assertRaisesRegex(ha.HarnessApprovalError, "approved batch schedule"):
                ha.enforce_harness_approval(repo, approval=verdict, hooks=moved)
            ha.enforce_harness_approval(repo, approval=verdict, hooks=[{**moved[0], "batch": 2}])

    def test_an_edited_schedule_runs_nothing_until_reapproved_and_workers_cannot_approve(self) -> None:
        from factonio.harness import approve_harness, check_harness

        with isolated_hermes_home() as home:
            logs = _Logs(home)
            hooks = [logs.hook("lint", 1), logs.hook("db", 2), logs.hook("pw", 2)]
            repo = _v5_repo(home, hooks)
            approve_test_repo(repo)
            self.assertTrue(check_harness(str(repo), run_hooks=True)["ok"])
            _set_hooks(repo, [*hooks[:2], {**hooks[2], "batch": 3}])
            _commit_all(repo, "split suites")
            stale = check_harness(str(repo), run_hooks=True)
            self.assertFalse(stale["ok"])
            self.assertIsNone(stale["hook_results"])
            self.assertTrue(any("not approved" in e for e in stale["errors"]), stale["errors"])
            before = len(logs.started())
            with mock.patch.dict(hr.os.environ, {"HERMES_KANBAN_TASK": "t_worker"}), \
                    self.assertRaises(ha.HarnessOwnerOnlyError):
                approve_harness(str(repo))
            approve_test_repo(repo)
            again = check_harness(str(repo), run_hooks=True)
            self.assertEqual((again["ok"], again["hook_results"]["ran"]), (True, 3), again)
            self.assertEqual(logs.started()[before:], ["lint", "db", "pw"])


class TestHookBatchGateLoosening(unittest.TestCase):
    """Committed-base comparison by hook name: a lost required prerequisite is Gate Loosening, never approved away."""

    def _lost(self, base: list[dict[str, Any]], live: list[dict[str, Any]]) -> list[tuple[str, str]]:
        return hs.lost_batch_prerequisites(base, live)

    def test_lost_pairs_and_harmless_changes(self) -> None:
        req = _plain
        base = [req("lint", 1), req("db", 2), req("pw", 2)]
        cases = {
            "merge lint into the suites' batch": ([req("lint", 1), req("db", 1), req("pw", 2)], [("lint", "db")]),
            "lint first in the file but merged": ([req("lint", 1), req("db", 1), req("pw", 1)],
                                                   [("lint", "db"), ("lint", "pw")]),
            "split suites, lint still first": ([req("lint", 1), req("db", 2), req("pw", 3)], []),
            "lint later but still before both": ([req("x", 1), req("lint", 2), req("db", 3), req("pw", 3)], []),
            "lint downgraded": ([req("lint", 1, optional=True), req("db", 2), req("pw", 2)],
                                [("lint", "db"), ("lint", "pw")]),
            "lint removed": ([req("db", 1), req("pw", 1)], [("lint", "db"), ("lint", "pw")]),
            "schedule dropped": ([_plain("lint"), _plain("db"), _plain("pw")], [("lint", "db"), ("lint", "pw")]),
            "successor removed": ([req("lint", 1), req("db", 2)], []),
            "barrier added": ([req("lint", 1), req("db", 2), req("pw", 3), req("new", 4)], []),
            "successor now optional": ([req("lint", 1), req("db", 1, optional=True), req("pw", 2)], [("lint", "db")]),
        }
        for label, (live, want) in cases.items():
            with self.subTest(label):
                self.assertEqual(self._lost(base, live), want)
        optional_only = [req("opt", 1, optional=True), req("db", 2)]
        self.assertEqual(self._lost(optional_only, [req("opt", 1, optional=True), req("db", 1)]), [])
        self.assertEqual(self._lost([_plain("lint"), _plain("db")], [req("db", 1), req("lint", 2)]), [])
        # the worst lost predecessor of each successor is named, earliest declared first among equals
        self.assertEqual(self._lost([req("a", 1), req("b", 1), req("c", 2)], [req("a", 2), req("b", 2), req("c", 2)]),
                         [("a", "c")])
        self.assertEqual(self._lost([req("a", 1), req("b", 2), req("c", 3)], [req("a", 1), req("b", 3), req("c", 2)]),
                         [("b", "c")])

    def test_committed_base_findings_block_execution_and_keep_independent_gates(self) -> None:
        from factonio.harness import check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            logs = _Logs(home)
            hooks = [logs.hook("lint", 1), logs.hook("db", 2), logs.hook("pw", 2)]
            repo = _v5_repo(home, hooks)
            base = hr.head_commit(repo)
            # lint joins db's batch: loosened even when it stays first in that batch and exclusive
            _set_hooks(repo, [{**hooks[0], "batch": 1, "exclusive": True}, {**hooks[1], "batch": 1}, hooks[2]])
            gate = detect_harness_gate_loosening(repo, base)
            self.assertTrue(gate["loosened"])
            self.assertEqual(gate["findings"], [f"Gate loosening: required hook 'lint' no longer has to pass before "
                                                f"hook 'db' can start (batch order at {base[:12]})"])
            with approval_stub():
                res = check_harness(str(repo), run_hooks=True, base_ref=base)
            self.assertEqual((res["ok"], res["hook_results"]), (False, None))
            self.assertEqual(logs.started(), [])
            approve_test_repo(repo)  # approval alone never overrides the lost prerequisite
            self.assertIsNone(check_harness(str(repo), run_hooks=True, base_ref=base)["hook_results"])
            _set_hooks(repo, [{**hooks[0], "command": "true", "optional": True}, {**hooks[1], "batch": 1},
                              {**hooks[2], "batch": 1}])
            findings = detect_harness_gate_loosening(repo, base)["findings"]
            self.assertIn("Gate loosening: required hook 'lint' was downgraded to optional (required at "
                          f"{base[:12]})", findings)
            self.assertTrue(any("'lint'" in f and "command" in f for f in findings), findings)
            self.assertTrue(any("no longer has to pass before hook 'db'" in f for f in findings), findings)
            _set_hooks(repo, [hooks[0], {**hooks[1], "batch": 2}, {**hooks[2], "batch": 3}])
            self.assertEqual(detect_harness_gate_loosening(repo, base)["findings"], [])


if __name__ == "__main__":
    unittest.main()
