"""A Mechanical Verification stopped before every required hook ran never shows Harness or Formal as passed: real runs
through `run_mechanical_verify`, read back live, settled and as an earlier round. Desktop draws exactly the served
fields checked here (its own rows: `v2-rail-history.test.tsx`)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _formal, _git, _harnessed_repo
from tests._mechanical_verify import WORKSTREAM, _receipt, _register_repo
from tests.test_harness_resource_slots import write_resources
from tests.test_mechanical_verify_live_progress import _Observer, _planned, _snap
from tests.test_v2_retry_history import _iso, _two_rounds, _unit
from tests.test_v2_workstreams import SHA, T0

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness.runtime_parts import resource_slots as core  # noqa: E402
from factonio.harness.runtime_parts import resource_store as store  # noqa: E402
from factonio.trail import live_progress as lp  # noqa: E402

LINT = {"name": "lint", "kind": "static_check", "command": "true", "batch": 1}
BROWSER = {"name": "browser", "kind": "custom", "command": "true", "batch": 2, "resources": {"browser": 1}}
LATER = {"name": "later", "kind": "custom", "command": "true", "batch": 3}


def _public(receipt: dict[str, Any]) -> dict[str, Any]:
    """The public summary of one stored receipt, retargeted to the fixture Unit's PR #7 at round 1's head."""
    from factonio.trail import log_decision, mechanical_verify_from_trail

    log_decision(lp_decision(), workstream="shown", repo_slug="acme-api", phase="verify", evidence=receipt,
                 result=receipt["status"], why="fixture")
    [summary] = mechanical_verify_from_trail(["shown"])["shown"]
    return {**summary, "repo": "acme/api", "repo_slug": "acme-api", "target_mode": "pr", "pr_number": 7, "branch": None,
            "head_sha": SHA}


def lp_decision() -> str:
    from factonio.foundation.vocabulary import MECHANICAL_VERIFY_DECISION

    return MECHANICAL_VERIFY_DECISION


class TestStoppedRunsNeverReadPassed(unittest.TestCase):
    def run_plan(self, home: Path, hooks: list[dict[str, Any]], *, formal: dict[str, Any] | None = None,
                 broken: bool = False) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """``(receipt, live entries)`` of a real verification of a v5 plan of ``hooks`` plus an in-sync formal hook."""
        from factonio.orchestrator import run_mechanical_verify

        write_resources(home, "        resources:\n          browser: 1\n")
        repo = _harnessed_repo(home)
        if formal is not None:
            hooks = [*hooks, {**_formal("model", ["svc/cli.py"], _git(repo, "rev-parse", "HEAD")), **formal}]
        path = repo / ".factonio" / "harness.json"
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "schema_version": 5,
                                    "hooks": hooks}, indent=2) + "\n", encoding="utf-8")
        head = _commit_all(repo, "plan")
        _git(repo, "branch", "feat")
        _register_repo(repo)
        if broken:
            store.resources_db_path().parent.mkdir(parents=True, exist_ok=True)
            store.resources_db_path().write_bytes(b"broken" * 100)
        observer = _Observer()
        res = run_mechanical_verify("acme/svc", WORKSTREAM, branch="feat", base_branch="main", head_sha=head,
                                    run_mechanical_checks_fn=observer)
        return res["receipt"], [entry for [entry] in observer.seen]

    def shown(self, receipt: dict[str, Any]) -> dict[str, Any]:
        """What the rail gets for ``receipt``: ``(state, passed, total, formal)`` as the current run, as an earlier
        round and as a replaced run, which must agree, and the current run's check rows."""
        public = _public(receipt)
        [old, newer] = [{**public, "decision_id": d, "ts": _iso(T0 + at)} for d, at in (("d1", 200), ("d2", 400))]
        rounds = _unit(_two_rounds(), receipts=[old, newer], meta={"mechanical_verifications": [newer]})["rounds"]
        current = _unit(_two_rounds()[:1], receipts=[newer], meta={"mechanical_verifications": [newer]})

        def cells(m: dict[str, Any]) -> tuple[Any, ...]:
            return m["state"], m["harness_passed"], m["harness_total"], m["formal"]

        past = rounds[0]["mechanical"]
        now = cells(current["rounds"][0]["mechanical"])
        self.assertEqual((cells(past), [cells(m) for m in past["earlier_runs"]]), (now, [now]))
        return {"cells": now, "rows": {c["name"]: c["state"] for c in current["checks"]},
                "counts": (public["counts"]["harness_passed"], public["counts"]["harness_total"])}

    def test_a_store_failure_after_a_passing_lint_shows_one_of_three_and_no_pass(self):
        with isolated_hermes_home() as home:
            receipt, live = self.run_plan(home, [LINT, BROWSER, LATER], broken=True)
            self.assertEqual((receipt["status"], [h["name"] for h in receipt["hook_results"]], receipt["not_run_hooks"]),
                             ("fail", ["lint"], ["browser", "later"]))  # the evidence itself gains no completion
            self.assertEqual(self.shown(receipt), {
                "cells": ("fail", 1, 3, "skipped"), "counts": (1, 3),
                "rows": {"lint": "pass", "browser": "skipped", "later": "skipped", "Formal": "skipped"}})
            self.assertEqual((live[-1]["mechanical_checks"], live[-1]["counts"]["harness_passed"],
                              live[-1]["counts"]["harness_total"]), ("running", 1, 3))

    def test_a_lint_failure_that_only_skips_an_in_sync_formal_hook_never_shows_formal_passed(self):
        with isolated_hermes_home() as home:
            receipt, live = self.run_plan(home, [{**LINT, "command": "false"}], formal={"batch": 2})
            self.assertEqual((receipt["not_run_hooks"], receipt["formal_spec"]["in_sync"],
                              receipt["formal_spec"]["status"]), (["model"], True, "skipped"))
            shown = self.shown(receipt)
            self.assertEqual((shown["cells"], shown["rows"]),
                             (("fail", 0, 1, "skipped"), {"lint": "fail", "model": "skipped", "Formal": "skipped"}))
            self.assertNotIn("pass", {entry["formal_spec"] for entry in live})
            # a receipt an earlier version stored from the sync alone is read by its evidence too
            stored = {**receipt, "formal_spec": {**receipt["formal_spec"], "status": "pass"}}
            self.assertEqual(self.shown(stored)["cells"], ("fail", 0, 1, "skipped"))

    def test_a_formal_command_that_ran_and_failed_reads_rejected(self):
        with isolated_hermes_home() as home:
            receipt, live = self.run_plan(home, [LINT], formal={"batch": 2, "command": "false"})
            self.assertEqual(self.shown(receipt)["cells"], ("fail", 1, 1, "fail"))
            self.assertEqual(live[-1]["formal_spec"], "fail")

    def test_an_unfinished_required_hook_counts_whatever_spelling_declares_it(self):
        browser = {k: v for k, v in BROWSER.items() if k != "kind"}  # runs as `custom`
        for hook, optional in ((browser, False), ({**browser, "name": " browser "}, False), ({**browser, "optional": True}, True)):
            with self.subTest(hook=hook), isolated_hermes_home() as home:
                receipt, live = self.run_plan(home, [LINT, hook], broken=True)
                required = [{"name": "lint", "kind": "static_check", "optional": False}]
                required += [] if optional else [{"name": "browser", "kind": "custom", "optional": False}]
                self.assertEqual((receipt["status"], receipt["required_hooks"], receipt["not_run_hooks"]),
                                 ("fail", required, ["browser"]))
                total = len(required)
                self.assertEqual(self.shown(receipt), {
                    "cells": ("fail", 1, total, "skipped"), "counts": (1, total),
                    "rows": {"lint": "pass", "browser": "skipped", "Formal": "skipped"}})
                self.assertEqual((live[-1]["counts"]["harness_passed"], live[-1]["counts"]["harness_total"]), (1, total))

    def test_a_padded_formal_name_keeps_what_its_command_did(self):
        padded = {"name": " model ", "batch": 2}
        for lint, formal, stored, live_state in (
                ("true", padded, "pass", "pass"), ("true", {**padded, "command": "false"}, "fail", "fail"),
                ("false", padded, "skipped", None),
                ("true", {**padded, "command": "false", "optional": True}, "pass", "fail")):
            with self.subTest(lint=lint, formal=formal), isolated_hermes_home() as home:
                receipt, live = self.run_plan(home, [{**LINT, "command": lint}], formal=formal)
                self.assertEqual((receipt["formal_spec"]["status"], receipt["formal_spec"]["hook_count"]), (stored, 1))
                self.assertEqual(self.shown(receipt)["cells"][3], stored)
                if live_state is not None:
                    self.assertEqual(live[-1]["formal_spec"], live_state)
                self.assertEqual([h["name"] for h in receipt["required_hooks"]],
                                 ["lint"] if formal.get("optional") else ["lint", "model"])

    def test_control_a_complete_run_still_shows_both_passed(self):
        with isolated_hermes_home() as home:
            receipt, live = self.run_plan(home, [LINT, BROWSER, {**LATER, "command": "false", "optional": True}],
                                          formal={"batch": 3})
            self.assertEqual((receipt["status"], "not_run_hooks" in receipt), ("pass", False))
            shown = self.shown(receipt)
            self.assertEqual((shown["cells"], shown["counts"]), (("pass", 2, 2, "pass"), (3, 3)))
            self.assertEqual(shown["rows"], {"lint": "pass", "browser": "pass", "model": "pass", "later": "fail",
                                             "Formal": "pass"})
            self.assertEqual(live[-1]["formal_spec"], "pass")


class TestUnfinishedHookEntries(unittest.TestCase):
    def test_every_declared_hook_is_listed_once_and_malformed_names_are_ignored(self):
        required = [{"name": "arch", "kind": "architecture", "optional": False},
                    {"name": "props", "kind": "property_test", "optional": False}]
        receipt = {**_receipt(required_hooks=required, hook_results=[{"name": "arch", "kind": "architecture", "ok": True}]),
                   "not_run_hooks": ["props", "opt", "opt", 7, "/etc/passwd", ["x"]]}
        self.assertEqual([(h["name"], h["kind"], h["optional"], h["status"]) for h in lp._public_hooks(receipt)],
                         [("arch", "architecture", False, "pass"), ("props", "property_test", False, "pending"),
                          ("opt", None, True, "pending")])
        self.assertEqual(lp._public_hooks({"required_hooks": "x", "hook_results": None, "not_run_hooks": {}}), [])


class TestLongWaitReasons(unittest.TestCase):
    """Every legal resource name and count keeps its wait reason, and the live-wait window, through to the rail."""

    BIG = 2 ** 63 - 1  # the largest count the store holds

    def waits(self, name: str) -> list[core.Wait]:
        labels = tuple(str(i) for i in range(12))
        return [core.Wait(name, 1, None), core.Wait(name, self.BIG, labels), core.Wait(name, 1, None, False),
                core.Wait(name, 2, labels, True, self.BIG), core.Wait(name, 2, labels, retiring=self.BIG),
                core.Wait(name, 1, labels), core.Wait(name, 9, labels, free=8)]

    def test_each_reason_reaches_the_check_row_whole_and_keeps_the_run_live(self):
        from tests import test_v2_workstreams as tw

        messages = [core.wait_message(w) for name in ("b", "browser", "b" * 58, "B_9" + "x" * 61) for w in self.waits(name)]
        self.assertGreater(max(map(len, messages)), 200)
        for message in [*messages, store.LOCK_WAIT_MESSAGE]:
            with self.subTest(message=message):
                snap = lp.apply_progress_event(_snap(), _planned(("e2e", "custom", False, 60)), _iso(T0))
                snap = lp.apply_progress_event(snap, {"event": "hook_waiting", "name": "e2e", "message": message}, _iso(T0))
                normal = lp.normalize_live_snapshot(snap)
                self.assertEqual((normal["hooks"][0]["waiting_message"], lp.max_stale_s(normal)), (message, lp.MAX_STALE_S))
                live = {**lp.live_gate_entry(normal), "repo": "acme/api", "repo_slug": "acme-api"}
                cards = tw.TestRepoScopedUnits()._two_repo_cards()
                units = tw._by_key(tw.ws.project_workstream(tw._facts(cards, meta={"mechanical_verifications": [live]})))
                [check] = [c for c in units["pr:acme/api#7"]["checks"] if c["name"] == "e2e"]
                self.assertEqual((check["state"], check["status_text"]), ("pending", message))

    def test_a_real_long_named_claim_reports_it_and_other_text_is_still_refused(self):
        name = "b" * 64
        with isolated_hermes_home(), mock.patch.object(store, "POLL_INTERVAL_S", 0):
            claim = store.Reservation({name: self.BIG}, "e2e", "svc")
            [event] = claim.poll(lambda: {name: ("0",)})
            claim.close()
        self.assertEqual(lp.waiting_message_or_none(event["message"]), event["message"])
        for bad in (event["message"].replace(name, name + "b"), event["message"] + "x" * lp.WAITING_MESSAGE_MAX,
                    "Waiting for " + "x" * 200, "Waiting for browser", "Waiting for /etc resource: x",
                    "Waiting for browser resource: a\nb", "Waiting for browser resource: ", " " + event["message"],
                    "Waiting for browser resource: see holdout/s1.md", "rm -rf /", None, 7):
            with self.subTest(bad=bad):
                self.assertIsNone(lp.waiting_message_or_none(bad))


if __name__ == "__main__":
    unittest.main()
