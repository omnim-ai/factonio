"""Schema-v4 ``hook_batches``: owner approval of the declared plan (`harness/approval.py`), its schedule rules
(`schema_parts/hook_batches.py`), ordered execution with the stop after a failed required batch
(`runtime.run_harness_hooks`), and the evidence `harness check`, Mechanical Checks and Mechanical Verification report.

Approvals here are in-memory records judged by the real matching, so the suite never grants one and runs anywhere."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import itertools
import json
import shlex
import sys
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _make_repo, _write, harness_cli

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.ports import EnvRunnerError
from factonio.harness import approval as ha
from factonio.harness import check as hc
from factonio.harness import runtime as hr
from factonio.harness import schema as hs
from factonio.verification.formal import evaluate_verification_fast_path

PHASES: dict[str, list[str]] = {"launch": [], "doctor": [], "drive": [], "evidence": [], "cleanup": []}
SPLIT = [["lint"], ["unit", "pixels"]]


def _manifest(**fields: Any) -> dict[str, Any]:
    """A valid schema-v4 manifest; ``unit`` and ``pixels`` run the same command."""
    return {"schema_version": 4, "phases": PHASES, "feature_map": [], "hooks": [
        {"name": "lint", "kind": "static_check", "command": "make lint"},
        {"name": "unit", "kind": "custom", "command": "make test"},
        {"name": "pixels", "kind": "custom", "command": "make test", "optional": True}], **fields}


def _edited(manifest: dict[str, Any], index: int, **fields: Any) -> dict[str, Any]:
    out = copy.deepcopy(manifest)
    out["hooks"][index].update(fields)
    return out


def _digest(manifest: dict[str, Any]) -> str:
    return ha.compute_harness_command_digest(manifest)[0]


def _grant(manifest: dict[str, Any], md: str | None = None) -> dict[str, Any]:
    digest, commands = ha.compute_harness_command_digest(manifest, md)
    return json.loads(json.dumps({"digest": digest, "commands": commands}))  # as the store returns it


def _held(manifest: dict[str, Any]) -> dict[str, Any]:
    """The approved verdict a caller holds for ``manifest``."""
    grant = _grant(manifest)
    return {"approved": True, "approval_key": "repo:svc", "live_digest": grant["digest"],
            "approved_digest": grant["digest"], "commands": grant["commands"], "error": None}


def _plan(manifest: dict[str, Any]) -> dict[str, Any]:
    return ha.hook_batch_plan(manifest, manifest["hooks"])


class _Checkout:
    """A Harness checkout whose hooks each drop a marker outside it, plus the grants the approval store returns."""

    MD = "".join(f"## {name}\n\n" for name in ("Launch", "Doctor", "Drive", "Evidence", "Cleanup"))

    def __init__(self, home: Path) -> None:
        self.root, self.marks = home / "svc", home / "marks"
        (self.root / ".factonio").mkdir(parents=True)
        self.marks.mkdir()
        (self.root / ".factonio" / "verify.md").write_text(self.MD, encoding="utf-8")
        self.grants: list[dict[str, Any]] = []

    def manifest(self, **fields: Any) -> dict[str, Any]:
        out = _manifest(**fields)
        for hook in out["hooks"]:
            hook["command"] = f"touch {shlex.quote(str(self.marks / hook['name']))}"
        return out

    def write(self, manifest: dict[str, Any]) -> dict[str, Any]:
        (self.root / ".factonio" / "harness.json").write_text(json.dumps(manifest), encoding="utf-8")
        return manifest

    def grant(self, manifest: dict[str, Any]) -> None:
        self.grants.append(_grant(manifest, self.MD))

    def ran(self) -> list[str]:
        return sorted(p.name for p in self.marks.iterdir())


@contextlib.contextmanager
def _checkout() -> Iterator[_Checkout]:
    with isolated_hermes_home(fresh=True) as home:
        checkout = _Checkout(home)
        with mock.patch.object(ha, "load_approval_record",
                               side_effect=lambda _key, digest, _commands: ha.select_grant(checkout.grants, digest)):
            yield checkout


class TestBatchApproval(unittest.TestCase):
    def test_status_shows_the_declared_plan_and_grants_nothing(self) -> None:
        with _checkout() as repo:
            digests = set()
            for batches in (SPLIT, SPLIT[::-1]):
                repo.write(repo.manifest(hook_batches=batches))
                status = ha.get_harness_approval_status(str(repo.root))
                self.assertEqual((status["commands"]["hook_batches"], status["approved"]), (batches, False))
                digests.add(status["live_digest"])
            self.assertEqual(len(digests), 2)
            self.assertFalse(ha.ledger.ledger_path().exists())
            self.assertEqual(repo.ran(), [])

    def test_every_plan_edit_moves_the_digest(self) -> None:
        batched = _manifest(hook_batches=SPLIT)
        plans = {
            "batched": batched,
            "no batches": _manifest(),
            "null": _manifest(hook_batches=None),
            "reordered": _manifest(hook_batches=SPLIT[::-1]),
            "reordered members": _manifest(hook_batches=[["lint"], ["pixels", "unit"]]),
            "regrouped": _manifest(hook_batches=[["lint", "unit"], ["pixels"]]),
            "batch dropped": _manifest(hook_batches=SPLIT[:1]),
            "batch added": _manifest(hook_batches=[*SPLIT, ["lint"]]),
            "names swapped": _edited(_edited(batched, 0, name="unit"), 1, name="lint"),
            "same-command names swapped": _edited(_edited(batched, 1, name="pixels"), 2, name="unit"),
            "now optional": _edited(batched, 0, optional=True),
            "now required": _edited(batched, 2, optional=False),
        }
        command_lists = {json.dumps(ha.extract_harness_commands(m)["hooks"]) for m in plans.values()}
        self.assertEqual(len(command_lists), 1)  # no edit is visible in the command list alone
        digests = {name: _digest(manifest) for name, manifest in plans.items()}
        self.assertEqual(len(set(digests.values())), len(plans), digests)

    def test_neutral_edits_keep_a_batched_digest(self) -> None:
        batched = _manifest(hook_batches=SPLIT)
        for fields in ({"exclusive": True}, {"optional": False}, {"timeout": 5}, {"command": " make lint "}):
            with self.subTest(fields=fields):
                self.assertEqual(_digest(_edited(batched, 0, **fields)), _digest(batched))

    def test_a_manifest_without_batches_keeps_its_exact_digest_input(self) -> None:
        manifest = _manifest(schema_version=2)
        sources = {"schema_version": 1, "setup_command": None, "doctor": [], "mutation_proofs": [],
                   "hooks": ["make lint", "make test", "make test"], "sensitivity_probes": [],
                   "read_only_probe_commands": []}
        expected = json.dumps(sources, sort_keys=True, separators=(",", ":")).encode("ascii")
        from tests._harness_fixtures import old_digest
        self.assertEqual(old_digest(ha.compute_harness_command_digest(manifest)), hashlib.sha256(expected).hexdigest())
        self.assertEqual(_digest(_edited(manifest, 0, name="renamed", optional=True)), _digest(manifest))

    def test_the_plan_is_never_an_executable_command(self) -> None:
        self.assertEqual(ha.flatten_commands(ha.extract_harness_commands(_manifest(hook_batches=SPLIT))),
                         ha.flatten_commands(ha.extract_harness_commands(_manifest())))

    def test_a_grant_covers_only_its_own_plan_and_a_restored_plan_matches_again(self) -> None:
        first, second = _manifest(hook_batches=SPLIT), _manifest(hook_batches=SPLIT[::-1])
        for grants, plan, approved in (([first], first, True), ([first], second, False),
                                       ([first, second], first, True), ([_manifest()], first, False),
                                       ([first], _manifest(), False)):
            record = ha.select_grant([_grant(g) for g in grants], _digest(plan))
            with self.subTest(grants=len(grants), plan=plan.get("hook_batches")):
                self.assertIs(ha.evaluate_approval_match(_digest(plan), record, hooks=plan["hooks"])[0], approved)

    def test_a_held_verdict_refuses_any_other_plan(self) -> None:
        batched = _manifest(hook_batches=SPLIT)
        plans = [batched, _manifest(), _manifest(hook_batches=SPLIT[::-1]), _manifest(hook_batches=None)]
        for approved in plans:
            for live in plans:
                with self.subTest(approved=approved.get("hook_batches"), live=live.get("hook_batches")):
                    outcome = contextlib.nullcontext() if approved is live else self.assertRaisesRegex(
                        ha.HarnessApprovalError, "hook_batches plan changed")
                    with outcome:
                        verdict = ha.enforce_harness_approval("/unused", approval=_held(approved),
                                                              hooks=approved["hooks"], batch_plan=_plan(live))
                        self.assertTrue(verdict["approved"])

    def test_a_batched_verdict_covers_each_name_only_as_approved(self) -> None:
        batched = _manifest(hook_batches=SPLIT)
        lint, unit, pixels = batched["hooks"]
        for hooks, foreign in (([lint, unit, pixels], None), ([pixels], None),
                               ([{**lint, "command": "make test"}], "lint"), ([{**unit, "optional": True}], "unit"),
                               ([lint, {**pixels, "optional": False}], "pixels"), ([{**lint, "name": "new"}], "new")):
            with self.subTest(hooks=hooks):
                verdict = ha._recheck(_held(batched), {"hooks": hooks, "batch_plan": _plan(batched)})
                self.assertIs(verdict["approved"], foreign is None)
                if foreign is not None:
                    self.assertIn(f"hook(s) {foreign!r} differ from the approved hook_batches plan", verdict["error"])
        flat = {"hooks": [{**lint, "name": "new", "optional": True}], "batch_plan": {}}
        self.assertTrue(ha._recheck(_held(_manifest()), flat)["approved"])  # unbatched approvals bind commands only

    def test_a_plan_added_or_dropped_after_approval_runs_no_hook(self) -> None:
        with _checkout() as repo:
            flat, batched = repo.manifest(), repo.manifest(hook_batches=SPLIT)
            for approved, live in ((batched, flat), (flat, batched)):
                repo.write(live)
                for hooks in (None, approved["hooks"]):
                    with self.subTest(live=live.get("hook_batches"), explicit=hooks is not None):
                        with self.assertRaisesRegex(ValueError, "hook_batches"):
                            hr.run_harness_hooks(repo.root, hooks=hooks, approval=_held(approved))
                        self.assertEqual(repo.ran(), [])
            repo.write(flat)
            self.assertTrue(hr.run_harness_hooks(repo.root, approval=_held(flat))["ok"])
            self.assertEqual(repo.ran(), ["lint", "pixels", "unit"])

    def test_a_direct_run_refuses_an_unapproved_plan_and_an_approved_invalid_one(self) -> None:
        with _checkout() as repo:
            flat = repo.write(repo.manifest())
            for plan in (repo.manifest(hook_batches=SPLIT), flat):
                repo.write(plan)
                with self.assertRaises(ha.HarnessApprovalError):
                    hr.run_harness_hooks(repo.root)
            for fields in ({"hook_batches": SPLIT[:1]}, {"hook_batches": None}, {"hook_batches": "lint"},
                           *({"hook_batches": SPLIT, "schema_version": v} for v in (2, 3, 5, "4"))):
                batched = repo.write(repo.manifest(**fields))
                repo.grant(batched)
                for hooks in (None, batched["hooks"]):
                    with self.subTest(fields=fields, explicit=hooks is not None), self.assertRaises(ValueError):
                        hr.run_harness_hooks(repo.root, hooks=hooks)
                self.assertEqual(repo.ran(), [])
            repo.write(flat)
            repo.grant(flat)
            self.assertTrue(hr.run_harness_hooks(repo.root)["ok"])
            self.assertEqual(repo.ran(), ["lint", "pixels", "unit"])

    def test_a_direct_run_uses_the_hooks_of_the_plan_it_discovered(self) -> None:
        """The flipped ``optional`` leaves an unbatched digest unchanged, so only one shared discovery keeps it out."""
        with _checkout() as repo:
            manifest = repo.write(repo.manifest())
            repo.grant(manifest)
            real_discover = hr.discover_harness

            def discover_then_edit(root: Any) -> dict[str, Any]:
                info = real_discover(root)
                repo.write(_edited(manifest, 0, optional=True))
                return info

            with mock.patch.object(hr, "discover_harness", side_effect=discover_then_edit):
                res = hr.run_harness_hooks(repo.root)
            self.assertEqual([r["optional"] for r in res["results"]], [False, False, True])

    def test_check_reports_an_invalid_schedule_and_runs_nothing_even_when_granted(self) -> None:
        with _checkout() as repo:
            repo.grant(repo.write(repo.manifest(hook_batches=SPLIT[1:])))
            res = hc.check_harness(str(repo.root), run_hooks=True)
            self.assertEqual((res["ok"], res["hook_results"], repo.ran()), (False, None, []))
            self.assertTrue(any("hook_batches" in e for e in res["manifest_errors"]), res["manifest_errors"])

    def test_check_refuses_a_plan_written_after_its_discovery(self) -> None:
        with _checkout() as repo:
            flat, split = repo.manifest(), repo.manifest(hook_batches=SPLIT)
            swapped = repo.manifest(hook_batches=SPLIT[::-1])
            repo.grant(flat)
            repo.grant(split)
            real_discover = hc.discover_harness
            for approved, late in ((flat, split), (split, flat), (split, swapped)):
                def discover_then_replan(root: Any, late: dict[str, Any] = late) -> dict[str, Any]:
                    info = real_discover(root)
                    repo.write(late)
                    return info

                repo.write(approved)
                with self.subTest(late=late.get("hook_batches")), \
                        mock.patch.object(hc, "discover_harness", side_effect=discover_then_replan):
                    res = hc.check_harness(str(repo.root), run_hooks=True)
                    self.assertEqual((res["ok"], res["hook_results"], repo.ran()), (False, None, []))
                    self.assertTrue(any("hook_batches" in e for e in res["errors"]), res["errors"])
            for approved in (flat, split):
                repo.write(approved)
                self.assertTrue(hc.check_harness(str(repo.root), run_hooks=True)["hook_results"]["ok"])


def _named(*names: str, optional: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    return [{"name": name, "optional": name in optional} for name in names]


class TestBatchSchedule(unittest.TestCase):
    """The pure schedule rules (`schema_parts/hook_batches.py`)."""

    def test_a_schedule_names_every_declared_hook_exactly_once(self) -> None:
        hooks = _named("a", "b", "c", optional=("c",))
        for good in ([["a", "b", "c"]], [["c"], ["b", "a"]], [["a"], ["b"], ["c"]]):
            self.assertEqual(hs.validate_hook_batches(good, hooks), good)
        for bad, why in ((None, "non-empty list"), ("a", "non-empty list"), ({}, "non-empty list"), ([], "non-empty list"),
                         (["a", "b", "c"], "non-empty list"), ([["a", "b", "c"], []], "non-empty list"),
                         ([["a", "b", "c"], None], "non-empty list"), ('[["a","b","c"]]', "non-empty list"),
                         ([["a", "b", 1]], "names must be"), ([["a", "b", None]], "names must be"),
                         ([["a", "b", ["c"]]], "names must be"), ([["a", "b", ""]], "names must be"),
                         ([["a", "b", " c"]], "names must be"), ([["a", "b", "c\n"]], "names must be"),
                         ([["a", "b", "c"], ["d"]], "names undeclared hook(s) 'd'"),
                         ([["a", "b"], ["C"]], "names undeclared hook(s) 'C'"),
                         ([["a", "b"], ["c", "a"]], "repeats hook(s) 'a'"), ([["a", "a", "b", "c"]], "repeats hook(s) 'a'"),
                         ([["b"]], "omits declared hook(s) 'a', 'c'")):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                hs.validate_hook_batches(bad, hooks)
            self.assertTrue(str(caught.exception).startswith("hook_batches "), caught.exception)
            self.assertIn(why, str(caught.exception))

    def test_a_schedule_needs_explicit_hooks_with_canonical_names(self) -> None:
        for hooks in (None, {}, json.dumps(_named("a")), ["a"], [{}], [{"name": None}], [{"name": 1}], [{"name": ""}],
                      [{"name": "a "}], [*_named("a"), {"name": " b"}]):
            with self.subTest(hooks=hooks), self.assertRaisesRegex(ValueError, "requires an explicit `hooks` array"):
                hs.validate_hook_batches([["a"]], hooks)

    def test_only_schema_v4_accepts_the_field(self) -> None:
        self.assertEqual(hs.validate_manifest(_manifest(hook_batches=SPLIT)), [])
        self.assertEqual(hs.migrate_manifest(_manifest(hook_batches=SPLIT)), _manifest(hook_batches=SPLIT))
        for version in (1, 2, 3, 5, "4", None):
            with self.subTest(version=version):
                self.assertTrue(hs.validate_manifest(_manifest(hook_batches=SPLIT, schema_version=version)))
        for version in (2, 3):
            errors = hs.validate_manifest(_manifest(hook_batches=SPLIT, schema_version=version), allow_legacy_v2=True)
            self.assertEqual(errors, [f"harness.json `hook_batches` requires schema_version 4 ({hs.MIGRATE_HINT})"])

    def test_groups_project_the_schedule_onto_the_selected_hooks(self) -> None:
        batches = [["c"], ["b", "a"], ["d"]]
        self.assertEqual(hs.hook_batch_groups(batches, _named("a", "b", "c", "d")), [(2,), (0, 1), (3,)])
        self.assertEqual(hs.hook_batch_groups(batches, _named("a", "d")), [(0,), (1,)])
        self.assertEqual(hs.hook_batch_groups(batches, []), [])
        self.assertEqual(hs.hook_batch_groups(None, _named("a", "b")), [(0, 1)])

    def test_only_a_required_hook_without_a_pass_stops_the_later_groups(self) -> None:
        hooks, groups = _named("a", "b", "c", "d", optional=("b", "d")), [(1, 2), (3,), (0,)]
        for passed, skipped in (({1: True, 2: True}, []), ({1: False, 2: True}, []), ({1: True, 2: False}, ["a", "d"]),
                                ({1: False, 2: False}, ["a", "d"]), ({1: True, 2: 1}, ["a", "d"])):
            with self.subTest(passed=passed):
                results = {index: {"ok": ok} for index, ok in passed.items()}
                self.assertEqual(hs.skipped_hooks(groups, 0, hooks, results), skipped)
        self.assertEqual(hs.skipped_hooks(groups, 2, hooks, {0: {"ok": False}}), [])

    def test_a_selection_holds_only_declared_hooks_in_declaration_order(self) -> None:
        a, b, c = declared = _named("a", "b", "c")
        self.assertEqual(hs.declared_selection(declared, [c, a]), [a, c])
        for foreign in ({**b, "optional": True}, {"name": "new", "optional": False}):
            with self.subTest(foreign=foreign), self.assertRaisesRegex(ValueError, repr(foreign["name"])):
                hs.declared_selection(declared, [a, foreign])


# Appends `+name` on start and `-name` on end to one log, so line order is execution order; `partner` must start first.
EVENT_HOOK = """import os, pathlib, sys, time
log, name, partner, code, report = sys.argv[1:6]
def note(text):
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    os.write(fd, (text + chr(10)).encode())
    os.close(fd)
note("+" + name)
deadline = time.monotonic() + 20
met = partner == "-"
while not met and time.monotonic() < deadline:
    met = "+" + partner in pathlib.Path(log).read_text().splitlines()
    time.sleep(0.01)
if report != "-":
    out = pathlib.Path(report)
    out.parent.mkdir(exist_ok=True)
    out.write_text("<testsuite><testcase name='t'><failure message='f'/></testcase></testsuite>")
if code == "hang":
    time.sleep(60)
if code == "flaky":
    code = pathlib.Path(log).read_text().splitlines().count("+" + name) - 1
note("-" + name)
sys.exit(int(code) if met else 9)
"""


class _Batched:
    """A committed git checkout whose hooks log their start and end; `plan` writes a manifest and grants it."""

    def __init__(self, home: Path, grants: list[dict[str, Any]]) -> None:
        self.root, self.log, self.script, self.grants = _make_repo(home), home / "events", home / "event.py", grants
        self.script.write_text(EVENT_HOOK, encoding="utf-8")
        _write(self.root, ".factonio/verify.md", _Checkout.MD)

    def hook(self, name: str, code: Any = 0, *, partner: str = "", report: str = "", **fields: Any) -> dict[str, Any]:
        command = [sys.executable, str(self.script), str(self.log), name, partner or "-", str(code), report or "-"]
        return {"name": name, "kind": "custom", "command": command, **fields,
                **({"report": {"parser": "junit", "path": report}} if report else {})}

    def plan(self, hooks: list[dict[str, Any]], batches: Any = None, *, grant: bool = True, **fields: Any
             ) -> dict[str, Any]:
        manifest = {"schema_version": 4, "phases": PHASES, "feature_map": [], "hooks": hooks,
                    **({} if batches is None else {"hook_batches": batches}), **fields}
        _write(self.root, ".factonio/harness.json", json.dumps(manifest))
        if grant:
            self.grants.append(_grant(manifest, _Checkout.MD))
        return manifest

    def run(self, **kwargs: Any) -> tuple[dict[str, Any], list[str]]:
        return hr.run_harness_hooks(self.root, **kwargs), self.events()

    def events(self) -> list[str]:
        """The execution log since the last call."""
        lines = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        self.log.unlink(missing_ok=True)
        return lines


@contextlib.contextmanager
def _batched() -> Iterator[_Batched]:
    with isolated_hermes_home(stores=True) as home, mock.patch("os.cpu_count", return_value=4):
        grants: list[dict[str, Any]] = []
        with mock.patch.object(ha, "load_approval_record", side_effect=lambda _key, digest, _commands: ha.select_grant(grants, digest)):
            yield _Batched(home, grants)


def _spans(*names: str) -> list[str]:
    return [f"{edge}{name}" for name in names for edge in "+-"]


def _names(res: dict[str, Any]) -> list[str]:
    return [r["name"] for r in res["results"]]


class TestBatchExecution(unittest.TestCase):
    def test_serial_batches_run_in_order_and_each_in_declaration_order(self) -> None:
        with _batched() as repo:
            repo.plan([repo.hook(n) for n in ("a", "b", "c", "d")], [["d", "b"], ["c", "a"]])
            res, events = repo.run()
            self.assertEqual(events, _spans("b", "d", "a", "c"))
            self.assertEqual((res["ok"], _names(res), res["skipped"], res["ran"], res["passed"]),
                             (True, ["a", "b", "c", "d"], [], 4, 4))

    def test_parallel_batches_wait_for_the_whole_previous_batch_and_overlap_inside_one(self) -> None:
        with _batched() as repo:
            hooks = [repo.hook("unit", partner="api"), repo.hook("lint", partner="types"), repo.hook("api", partner="unit"),
                     repo.hook("types", partner="lint"), repo.hook("solo-2", exclusive=True),
                     repo.hook("solo-1", exclusive=True)]
            repo.plan(hooks, [["types", "lint", "solo-1"], ["unit", "solo-2", "api"]])
            res, events = repo.run(parallel_hooks=True)
            self.assertTrue(res["ok"], res)  # each partnered pair passes only when both run at once
            self.assertEqual(events[:2], _spans("solo-1"))
            self.assertEqual(set(events[2:6]), set(_spans("lint", "types")))
            self.assertEqual(events[6:8], _spans("solo-2"))
            self.assertEqual(set(events[8:]), set(_spans("unit", "api")))

    def test_a_required_failure_finishes_its_batch_and_skips_every_later_one(self) -> None:
        with _batched() as repo:
            repo.plan([repo.hook("late-solo", exclusive=True), repo.hook("peer"), repo.hook("solo", 3, exclusive=True),
                       repo.hook("late-optional", optional=True), repo.hook("peer-2", 4), repo.hook("last")],
                      [["solo", "peer", "peer-2"], ["last", "late-optional"], ["late-solo"]])
            for parallel in (False, True):
                with self.subTest(parallel=parallel):
                    res, events = repo.run(parallel_hooks=parallel)
                    self.assertEqual(sorted(events), sorted(_spans("solo", "peer", "peer-2")))
                    self.assertEqual((res["ok"], res["failed_required"], res["skipped"]),
                                     (False, ["solo", "peer-2"], ["late-solo", "late-optional", "last"]))
                    self.assertEqual((_names(res), res["ran"], res["passed"]), (["peer", "solo", "peer-2"], 3, 1))

    def test_only_a_required_verdict_stops_whatever_made_it_fail(self) -> None:
        with _batched() as repo:
            failing = {"exit": repo.hook("x", 1), "report": repo.hook("x", 0, report="out/x.xml"),
                       "flaky": {**repo.hook("x", "flaky"), "flake_runs": 2}, "timeout": repo.hook("x", "hang", timeout=1)}
            for (why, hook), optional in itertools.product(failing.items(), (False, True)):
                with self.subTest(why=why, optional=optional):
                    repo.plan([{**hook, "optional": optional}, repo.hook("next")], [["x"], ["next"]])
                    res, events = repo.run()
                    self.assertIs(res["results"][0]["ok"], False)
                    self.assertEqual("+next" in events, optional)
                    self.assertEqual((res["ok"], res["failed_required"], res["skipped"]),
                                     (True, [], []) if optional else (False, ["x"], ["next"]))
                    self.assertEqual(any("Optional hook 'x'" in w for w in res["warnings"]), optional)

    def test_a_failure_in_the_last_batch_skips_nothing(self) -> None:
        with _batched() as repo:
            repo.plan([repo.hook("a"), repo.hook("b", 1)], [["a"], ["b"]])
            res, _ = repo.run()
            self.assertEqual((res["ok"], res["failed_required"], res["skipped"], res["ran"]), (False, ["b"], [], 2))

    def test_without_a_schedule_a_required_failure_stops_nothing(self) -> None:
        with _batched() as repo:
            repo.plan([repo.hook("a", 1), repo.hook("b"), repo.hook("solo", exclusive=True)])
            for parallel, order in ((False, ("a", "b", "solo")), (True, ("solo", "a", "b"))):
                with self.subTest(parallel=parallel):
                    res, events = repo.run(parallel_hooks=parallel)
                    self.assertEqual((set(events), events[:2]), (set(_spans(*order)), _spans(*order)[:2] if not parallel
                                                                 else _spans("solo")))
                    self.assertEqual((res["ok"], res["failed_required"], res["ran"], res["passed"]), (False, ["a"], 3, 2))
                    self.assertNotIn("skipped", res)

    def test_a_filtered_run_keeps_the_schedule_and_never_reports_filtered_hooks(self) -> None:
        with _batched() as repo:
            hooks = [repo.hook("late", kind="architecture"), repo.hook("lint", kind="static_check"),
                     repo.hook("arch", 1, kind="architecture"), repo.hook("unit")]
            batches = [["lint"], ["arch"], ["unit"], ["late"]]
            repo.plan(hooks, batches)
            for selection, order, skipped in (({"kinds": ["architecture"]}, ("arch",), ["late"]),
                                              ({"kinds": ["static_check", "custom"]}, ("lint", "unit"), []),
                                              ({"hooks": [hooks[3], hooks[1]]}, ("lint", "unit"), []),
                                              ({"hooks": [hooks[0], hooks[3]]}, ("unit", "late"), []),
                                              ({"kinds": ["mutation"]}, (), [])):
                with self.subTest(selection=selection):
                    res, events = repo.run(**selection)
                    self.assertEqual((events, res["skipped"]), (_spans(*order), skipped))
                    self.assertEqual(_names(res), [h["name"] for h in hooks if h["name"] in order])
            for bad in ([{**hooks[1], "timeout": 5}], [{**hooks[1], "name": "new"}], [hooks[1], hooks[1]]):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    hr.run_harness_hooks(repo.root, hooks=bad)
            repo.plan(hooks, batches[:3])
            for selection in ({"kinds": ["static_check"]}, {"hooks": [hooks[1]]}):
                with self.subTest(partial=selection), self.assertRaisesRegex(ValueError, "omits declared hook"):
                    hr.run_harness_hooks(repo.root, **selection)
            self.assertEqual(repo.events(), [])

    def test_progress_plans_every_selected_hook_and_reports_only_dispatched_ones(self) -> None:
        with _batched() as repo:
            repo.plan([repo.hook("late"), repo.hook("bad", 1), repo.hook("peer")], [["bad", "peer"], ["late"]])
            for parallel in (False, True):
                seen: list[dict[str, Any]] = []
                repo.run(parallel_hooks=parallel, progress_cb=seen.append)
                with self.subTest(parallel=parallel):
                    self.assertEqual([[h["name"] for h in e["hooks"]] for e in seen if e["event"] == "hooks_planned"],
                                     [["late", "bad", "peer"]])
                    for event in ("hook_started", "hook_finished"):
                        self.assertEqual(sorted(e["name"] for e in seen if e["event"] == event), ["bad", "peer"])

    def test_a_runner_failure_aborts_without_starting_a_later_batch(self) -> None:
        with _batched() as repo:
            repo.plan([repo.hook("a"), repo.hook("b"), repo.hook("c"), repo.hook("d")], [["a"], ["b", "c"], ["d"]])
            real = hr._execute_hook

            def execute(hook: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
                if hook["name"] == "b":
                    raise EnvRunnerError("runner died")
                return real(hook, *args, **kwargs)

            with mock.patch.object(hr, "_execute_hook", execute):
                res, events = repo.run()
            self.assertEqual((events, _names(res), res["ok"]), (_spans("a"), ["a"], False))
            self.assertEqual((res["error"], res["skipped"]), (hr.SESSION_FAILED_ERROR.format("runner died"), []))


class TestBatchEvidence(unittest.TestCase):
    def test_check_refuses_an_invalid_schedule_before_any_command(self) -> None:
        with _batched() as repo:
            hooks = [repo.hook("lint"), repo.hook("unit", optional=True)]
            fields = {"phases": {**PHASES, "doctor": [f"touch {shlex.quote(str(repo.log))}"]},
                      "setup_steps": [{"cwd": ".", "argv": ["touch", str(repo.log)]}]}
            run = harness_cli()
            args = ("harness", "check", str(repo.root), "--run-doctor", "--run-hooks", "--run-read-only-probes", "--json")
            good = [["lint"], ["unit"]]
            cases: list[dict[str, Any]] = [
                *({"hook_batches": bad} for bad in ([["lint"]], [["lint"], ["unit", "lint"]], [[]], [["lint", 1]])),
                {"hook_batches": good, "schema_version": 3}, {"hook_batches": good, "hooks": None},
                {"hook_batches": good, "hooks": json.dumps(hooks)},
                {"hook_batches": good, "hooks": [{**hooks[0], "name": "lint "}, hooks[1]]}]
            for case in cases:
                with self.subTest(case=case):
                    repo.plan(case.pop("hooks", hooks), **{**fields, **case})
                    code, out, _ = run(*args)
                    res = json.loads(out)
                    self.assertEqual((code, res["valid"], res["doctor"], res["hook_results"], repo.events()),
                                     (1, False, None, None, []))
                    self.assertTrue(any("hook_batches" in e for e in res["manifest_errors"]), res["manifest_errors"])
            repo.plan(hooks, good, **fields)
            code, out, _ = run(*args)
            self.assertEqual((code, repo.events()), (0, _spans("lint", "unit")), out)

    def test_validation_needs_no_approval_and_execution_does(self) -> None:
        with _batched() as repo:
            repo.plan([repo.hook("a"), repo.hook("b")], [["b"], ["a"]], grant=False)
            run = harness_cli()
            code, out, _ = run("harness", "check", str(repo.root), "--json")
            self.assertEqual((code, json.loads(out)["manifest_errors"]), (0, []), out)
            code, out, _ = run("harness", "check", str(repo.root), "--run-hooks", "--parallel-hooks", "--json")
            res = json.loads(out)
            self.assertEqual((code, res["hook_results"], repo.events()), (1, None, []))
            self.assertTrue(any("not approved" in e for e in res["errors"]), res["errors"])

    def test_forced_regeneration_keeps_the_schedule_or_writes_nothing(self) -> None:
        with _batched() as repo:
            batches = [["b"], ["a"]]
            repo.plan([repo.hook("a"), repo.hook("b")], batches)
            path, run = repo.root / ".factonio" / "harness.json", harness_cli()
            for args in (("--dry-run",), ()):
                before = path.read_bytes()
                code, out, _ = run("harness", "init", str(repo.root), "--force", "--json", *args)
                self.assertEqual((code, json.loads(out)["manifest"]["hook_batches"]), (0, batches), out)
                self.assertEqual(path.read_bytes() == before, bool(args))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["hook_batches"], batches)
            self.assertEqual(hc.check_harness(str(repo.root))["errors"], [])
            from factonio.harness import bootstrap_verify_harness

            before = path.read_bytes()
            for dry_run in (True, False):
                with self.subTest(dry_run=dry_run), self.assertRaisesRegex(ValueError, "names undeclared hook"):
                    bootstrap_verify_harness(str(repo.root), force=True, dry_run=dry_run, hooks=[repo.hook("a")])
            repo.plan([repo.hook("a"), repo.hook("b")], [["a"]])
            invalid = path.read_bytes()
            with self.assertRaisesRegex(ValueError, "omits declared hook"):
                bootstrap_verify_harness(str(repo.root), force=True)
            self.assertEqual(path.read_bytes(), invalid)
            self.assertNotEqual(before, invalid)

    def _stopped(self, repo: _Batched) -> None:
        repo.plan([repo.hook("late-optional", optional=True), repo.hook("arch", kind="architecture"),
                   repo.hook("lint", 3, kind="static_check"), repo.hook("props", kind="property_test"),
                   repo.hook("early-optional", 5, optional=True)],
                  [["lint", "arch", "early-optional"], ["props"], ["late-optional"]])

    def test_check_names_failed_and_not_run_hooks_apart(self) -> None:
        with _batched() as repo:
            self._stopped(repo)
            run = harness_cli()
            code, out, _ = run("harness", "check", str(repo.root), "--run-hooks", "--json")
            res = json.loads(out)
            hooks = res["hook_results"]
            self.assertEqual((code, res["valid"], hooks["ok"], hooks["failed_required"], hooks["skipped"]),
                             (1, False, False, ["lint"], ["late-optional", "props"]))
            self.assertEqual((_names(hooks), hooks["ran"], hooks["passed"]), (["arch", "lint", "early-optional"], 3, 1))
            not_run = "Hook(s) not run after the failed batch: 'late-optional', 'props'"
            self.assertEqual(res["errors"], ["Required hook 'lint' failed", not_run])
            self.assertTrue(any("Optional hook 'early-optional'" in w for w in res["warnings"]), res["warnings"])
            code, out, _ = run("harness", "check", str(repo.root), "--run-hooks")
            self.assertEqual(code, 1)
            self.assertIn("  Error: Required hook 'lint' failed\n", out)
            self.assertIn(f"  Error: {not_run}\n", out)
            self.assertNotIn("] props", out)

    def test_mechanical_checks_keep_the_inventory_and_refuse_the_fast_path(self) -> None:
        from factonio.harness import run_mechanical_checks

        with _batched() as repo:
            self._stopped(repo)
            stopped = run_mechanical_checks(str(repo.root))
            self.assertEqual((stopped["ok"], stopped["hooks_ok"]), (False, False))
            self.assertEqual([h["name"] for h in stopped["required_hooks"]], ["arch", "lint", "props"])
            self.assertEqual({r["name"]: r["ok"] for r in stopped["hook_results"]}, {"arch": True, "lint": False})
            self.assertTrue(any("not run" in e and "'props'" in e for e in stopped["errors"]), stopped["errors"])
            repo.plan([repo.hook("arch", kind="architecture"), repo.hook("props", kind="property_test")],
                      [["props"], ["arch"]])
            passed = run_mechanical_checks(str(repo.root))
            self.assertTrue(passed["ok"], passed)
            for res, mode in ((stopped, "full"), (passed, "fast_path")):
                verdict = evaluate_verification_fast_path(
                    enabled=True, changed_files=["svc/core.py"], pure_core_globs=["svc/core.py"],
                    **{k: res[k] for k in ("required_hooks", "hook_results", "mechanical_checks_result")})
                self.assertEqual(verdict["diff_mode"], mode, verdict)
            # The skipped requirement alone refuses the fast path, whatever the executed results say.
            verdict = evaluate_verification_fast_path(
                enabled=True, changed_files=["svc/core.py"], pure_core_globs=["svc/core.py"],
                required_hooks=passed["required_hooks"], hook_results=passed["hook_results"][:1],
                mechanical_checks_result=passed["mechanical_checks_result"])
            self.assertEqual((verdict["diff_mode"], verdict["diff_escalation_reasons"][0]),
                             ("full", "1 required hook(s) without a passing result: props"))

    def test_mechanical_verification_reports_the_stop_of_the_committed_plan(self) -> None:
        from factonio.harness import run_mechanical_verify_local

        with _batched() as repo:
            for stops in (True, False):
                if stops:
                    self._stopped(repo)
                else:
                    repo.plan([repo.hook("arch"), repo.hook("lint", 3, optional=True), repo.hook("props")],
                              [["lint"], ["props"], ["arch"]])
                head = _commit_all(repo.root, f"stops={stops}")
                res = run_mechanical_verify_local(str(repo.root), head_sha=head, base_ref=head)
                events = repo.events()
                with self.subTest(stops=stops):
                    self.assertEqual(res["mechanical_checks"]["status"], "fail" if stops else "pass", res)
                    self.assertEqual([h["name"] for h in res["required_hooks"]],
                                     ["arch", "lint", "props"] if stops else ["arch", "props"])
                    self.assertEqual([(h["name"], h["ok"]) for h in res["hook_results"]],
                                     [("arch", True), ("lint", False)] if stops else [("arch", True), ("props", True)])
                    self.assertEqual([h["name"] for h in res["optional_hook_results"]],
                                     ["early-optional"] if stops else ["lint"])
                    self.assertEqual("+props" in events, not stops)
                    errors = "\n".join(res["public_errors"])
                    self.assertEqual("Required hook 'lint' failed" in errors, stops)
                    self.assertEqual("not run after the failed batch: 'late-optional', 'props'" in errors, stops)

    def test_a_loosened_later_requirement_blocks_every_batch_and_a_regrouping_does_not(self) -> None:
        with _batched() as repo:
            lint, unit = repo.hook("lint"), repo.hook("unit")
            repo.plan([lint, unit], [["lint"], ["unit"]])
            base = _commit_all(repo.root, "harness")
            for hooks, batches in (([lint], [["lint"]]), ([lint, {**unit, "optional": True}], [["lint"], ["unit"]])):
                with self.subTest(hooks=hooks):
                    repo.plan(hooks, batches)
                    res = hc.check_harness(str(repo.root), run_hooks=True, base_ref=base)
                    self.assertEqual((res["ok"], res["gate_loosening"]["loosened"], res["hook_results"], repo.events()),
                                     (False, True, None, []))
            for batches in ([["unit"], ["lint"]], [["lint", "unit"]], None):
                with self.subTest(batches=batches):
                    repo.plan([lint, unit], batches)
                    res = hc.check_harness(str(repo.root), run_hooks=True, base_ref=base)
                    self.assertEqual((res["ok"], res["gate_loosening"]["loosened"], sorted(repo.events())),
                                     (True, False, sorted(_spans("lint", "unit"))), res["errors"])
            self.assertEqual(_git(repo.root, "rev-parse", "HEAD"), base)


if __name__ == "__main__":
    unittest.main()
