"""Owner approval of a declared ``hook_batches`` plan (`harness/approval.py`, `runtime.run_harness_hooks`): its digest
identity, and refusal before any hook runs when the plan about to run is not the approved one or not yet supported.

Approvals here are in-memory records judged by the real matching, so the suite never grants one and runs anywhere."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import shlex
import sys
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import approval as ha
from factonio.harness import check as hc
from factonio.harness import runtime as hr

PHASES: dict[str, list[str]] = {"launch": [], "doctor": [], "drive": [], "evidence": [], "cleanup": []}
SPLIT = [["lint"], ["unit", "pixels"]]


def _manifest(**fields: Any) -> dict[str, Any]:
    """A valid schema-v4 manifest (once ``hook_batches`` is absent); ``unit`` and ``pixels`` run the same command."""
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

    def __init__(self, home: Path) -> None:
        self.root, self.marks = home / "svc", home / "marks"
        (self.root / ".factonio").mkdir(parents=True)
        self.marks.mkdir()
        self.md = "".join(f"## {name}\n\n" for name in ("Launch", "Doctor", "Drive", "Evidence", "Cleanup"))
        (self.root / ".factonio" / "verify.md").write_text(self.md, encoding="utf-8")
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
        self.grants.append(_grant(manifest, self.md))

    def ran(self) -> list[str]:
        return sorted(p.name for p in self.marks.iterdir())


@contextlib.contextmanager
def _checkout() -> Iterator[_Checkout]:
    with isolated_hermes_home() as home:
        checkout = _Checkout(home)
        with mock.patch.object(ha, "load_approval_record",
                               side_effect=lambda _key, digest: ha.select_grant(checkout.grants, digest)):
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
            self.assertFalse(ha.approvals_store_path().exists())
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
        self.assertEqual(_digest(manifest), hashlib.sha256(expected).hexdigest())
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
                    def enforce() -> dict[str, Any]:
                        return ha.enforce_harness_approval("/unused", approval=_held(approved), hooks=approved["hooks"],
                                                           batch_plan=_plan(live))
                    if approved is live:
                        self.assertTrue(enforce()["approved"])
                    else:
                        with self.assertRaisesRegex(ha.HarnessApprovalError, "hook_batches plan changed"):
                            enforce()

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

    def test_a_direct_run_refuses_an_unapproved_flat_plan_and_an_approved_batched_one(self) -> None:
        with _checkout() as repo:
            flat = repo.write(repo.manifest())
            with self.assertRaises(ha.HarnessApprovalError):
                hr.run_harness_hooks(repo.root)
            for fields in ({"hook_batches": SPLIT}, {"hook_batches": None}, {"hook_batches": "lint"},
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

    def test_check_reports_a_batched_manifest_and_runs_nothing_even_when_granted(self) -> None:
        with _checkout() as repo:
            repo.grant(repo.write(repo.manifest(hook_batches=SPLIT)))
            res = hc.check_harness(str(repo.root), run_hooks=True)
            self.assertEqual((res["ok"], res["hook_results"], repo.ran()), (False, None, []))
            self.assertTrue(any("hook_batches" in e for e in res["manifest_errors"]), res["manifest_errors"])

    def test_check_refuses_a_plan_written_after_its_discovery(self) -> None:
        with _checkout() as repo:
            flat = repo.write(repo.manifest())
            repo.grant(flat)
            real_discover = hc.discover_harness

            def discover_then_batch(root: Any) -> dict[str, Any]:
                info = real_discover(root)
                repo.write(repo.manifest(hook_batches=SPLIT))
                return info

            with mock.patch.object(hc, "discover_harness", side_effect=discover_then_batch):
                res = hc.check_harness(str(repo.root), run_hooks=True)
            self.assertEqual((res["ok"], res["hook_results"], repo.ran()), (False, None, []))
            self.assertTrue(any("hook_batches" in e for e in res["errors"]), res["errors"])
            repo.write(flat)
            self.assertTrue(hc.check_harness(str(repo.root), run_hooks=True)["hook_results"]["ok"])


if __name__ == "__main__":
    unittest.main()
