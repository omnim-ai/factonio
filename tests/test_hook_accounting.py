"""Required hook accounting (`foundation/hook_accounting.py`) and what it changes at each surface: the live snapshot,
the Mechanical Verification receipt after a stop or runner failure, public error lines and recorded evidence."""

from __future__ import annotations

import contextlib
import itertools
import json
import shutil
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._harness_fixtures import _commit_all, _git
from tests._mechanical_verify import _receipt
from tests.test_harness_batches import _batched, _Batched
from tests.test_mechanical_verify_live_progress import NOW, _iso, _planned, _snap

from factonio.foundation import hook_accounting as ha
from factonio.foundation.ports import EnvRunnerError
from factonio.harness import mechanical_checks as mc
from factonio.harness import mechanical_verify as mv
from factonio.harness import public_evidence as pe
from factonio.harness import runtime as hr

R = "[redacted]"
FORMAL, CUSTOM = "formal_spec", "custom"


def _need(kind: Optional[str], name: Optional[str] = R, optional: bool = False) -> dict[str, Any]:
    return {"name": name, "kind": kind, "optional": optional}


def _done(ok: bool, kind: Optional[str] = None, name: Optional[str] = R) -> dict[str, Any]:
    return {"name": name, "ok": ok, **({} if kind is None else {"kind": kind})}


def _readings(hooks: list[dict[str, Any]], results: list[dict[str, Any]]) -> Iterator[list[tuple[Any, bool]]]:
    """Every way the ``results`` of one label could belong to distinct ``hooks``: the ``(hook, passed)`` pairs."""
    for chosen in itertools.permutations(range(len(hooks)), len(results)):
        if all(r.get("kind") in (None, hooks[i]["kind"]) for i, r in zip(chosen, results, strict=True)):
            yield [(hooks[i], r["ok"]) for i, r in zip(chosen, results, strict=True)]


class TestTally(unittest.TestCase):
    def test_credit_is_what_holds_under_every_reading_of_shared_labels(self) -> None:
        declared = [_need(FORMAL), _need(CUSTOM), _need(CUSTOM, optional=True)]
        recorded = [_done(ok, kind) for ok in (True, False) for kind in (None, FORMAL, CUSTOM)]
        checked = 0
        for size in (1, 2, 3):
            for hooks in itertools.combinations_with_replacement(declared, size):
                for count in range(1, size + 1):
                    for results in itertools.product(recorded, repeat=count):
                        readings = list(_readings(list(hooks), list(results)))
                        if not readings:
                            continue
                        checked += 1
                        tally = ha.tally_hooks(list(hooks), list(results))
                        required = [[(h, ok) for h, ok in r if not h["optional"]] for r in readings]
                        harness = [[ok for h, ok in r if h["kind"] != FORMAL] for r in required]
                        formal = [[ok for h, ok in r if h["kind"] == FORMAL] for r in required]
                        with self.subTest(hooks=hooks, results=results):
                            self.assertLessEqual(tally.passed, min(sum(ok for _, ok in r) for r in required))
                            self.assertLessEqual(tally.harness_passed, min(map(sum, harness)))
                            self.assertFalse(tally.formal_failed and any(all(r) for r in formal))
                            if not any(h["optional"] for h in hooks):  # nothing certain is lost either
                                self.assertEqual(tally.passed, min(sum(ok for _, ok in r) for r in required))
                                self.assertEqual(tally.harness_passed, min(map(sum, harness)))
        self.assertGreater(checked, 500)

    def test_order_never_changes_a_total(self) -> None:
        hooks = [_need(FORMAL), _need(CUSTOM), _need(CUSTOM), _need(CUSTOM, None), _need("static_check", "lint")]
        results = [_done(True, FORMAL), _done(False, CUSTOM), _done(True, CUSTOM), _done(True, "static_check", "lint")]
        seen = {ha.tally_hooks(list(h), list(r))[:-1] for h in itertools.permutations(hooks)
                for r in itertools.permutations(results)}
        self.assertEqual(seen, {(3, 5, 2, 4, False, False)})

    def test_a_result_never_earns_more_than_its_own_requirement(self) -> None:
        lint = _need("static_check", "lint")
        for results, passed in (([_done(True, "static_check", "lint")] * 3, 1),
                                ([_done(True, None, "lint"), _done(False, None, "lint")], 0),
                                ([_done(True, CUSTOM, "lint")], 0)):
            with self.subTest(results=results):
                self.assertEqual(ha.tally_hooks([lint], results)[:2], (passed, 1))
        self.assertEqual(ha.tally_hooks([_need(CUSTOM), _need(CUSTOM, optional=True)], [_done(True, CUSTOM)])[:2], (0, 1))
        for results, counts in (([_done(True, FORMAL, "m")] * 2, (1, 1, 0, 0)),
                                ([_done(True, FORMAL, "m"), _done(False, FORMAL, "m")], (0, 1, 0, 0)),
                                ([_done(True, CUSTOM, "m")] * 2, (0, 1, 0, 0))):
            self.assertEqual(ha.tally_hooks([_need(FORMAL, "m")], results)[:4], counts)

    def test_a_recorded_result_the_inventory_omits_is_one_more_requirement(self) -> None:
        lint, model, hidden = _need(CUSTOM, "lint"), _need(FORMAL), _need(CUSTOM, None)
        ok, bad, listed = _done(True, CUSTOM, "test"), _done(False, CUSTOM, "test"), _done(True, CUSTOM, "lint")
        for hooks, results, counts in (
            ([lint], [listed, bad], (1, 2, 1, 2)), ([lint], [listed, ok], (2, 2, 2, 2)),
            ([lint], [listed, ok, ok], (2, 2, 2, 2)), ([lint], [listed, ok, bad], (1, 2, 1, 2)),
            ([lint], [ok], (1, 2, 1, 2)), ([lint, _need(CUSTOM, "test")], [listed, bad], (1, 2, 1, 2)),
            ([lint], [listed, _done(False, None, "test")], (1, 2, 1, 2)),
            ([lint, _need(CUSTOM, "x", optional=True)], [listed, bad], (1, 2, 1, 2)),
            ([lint, _need(CUSTOM, None, optional=True)], [listed, bad], (1, 2, 1, 2)),
            # Withheld labels: one result per hook, whatever its label hides.
            ([lint], [listed, _done(False, CUSTOM)], (1, 2, 1, 2)), ([lint], [listed, _done(False, CUSTOM, None)], (1, 2, 1, 2)),
            ([_need(CUSTOM)], [_done(True, CUSTOM), _done(False, CUSTOM)], (1, 2, 1, 2)),
            ([model], [_done(True, FORMAL), _done(False, CUSTOM)], (1, 2, 0, 1)),
            ([model], [_done(True), _done(False)], (1, 2, 0, 1)),
            # A withheld requirement without a result may be the unlisted one: counted once, its outcome kept.
            ([lint, hidden], [listed, ok], (2, 2, 2, 2)), ([lint, hidden], [listed, bad], (1, 2, 1, 2)),
            ([hidden], [listed, _done(True, CUSTOM)], (2, 2, 2, 2)),
            ([hidden, _need(FORMAL, None)], [listed, _done(True, FORMAL, "m")], (2, 2, 1, 1)),
            ([hidden, _need(FORMAL, None)], [_done(True, CUSTOM), _done(True, FORMAL)], (2, 2, 1, 1)),
            ([_need(FORMAL, None)], [_done(True, None, "m")], (1, 1, 0, 0)),
            ([_need(FORMAL, " m ")], [_done(True, None, "m")], (1, 1, 0, 0)),
            ([lint, _need(FORMAL, " m ")], [_done(False, None, "lint"), _done(True, None, "m")], (1, 2, 0, 1)),
            ([lint, _need(FORMAL, None)], [_done(False, None, "lint"), _done(True, None, "m")], (1, 2, 0, 1)),
            ([lint, _need(FORMAL, None)], [_done(True, None, "lint"), _done(False, None, "m")], (1, 2, 1, 1)),
            ([_need(FORMAL, None)], [_done(True, None, "a"), _done(False)], (1, 2, 0, 1)),
            ([_need(FORMAL, None)], [_done(True, None, "a"), _done(True)], (2, 2, 1, 1)),
            ([lint, hidden], [listed, _done(True, CUSTOM, None), bad], (2, 3, 2, 3)),
            ([lint, _need(FORMAL, None)], [listed, bad], (1, 3, 1, 2)),
        ):
            for order in itertools.permutations(results):
                with self.subTest(hooks=hooks, results=order):
                    self.assertEqual(ha.tally_hooks(hooks, list(order))[:4], counts)

    def _check_older_run(self, hooks: tuple[Any, ...], oks: tuple[Any, ...], with_kind: bool) -> None:
        names = [f"h{i}" if label == "" else label for i, (label, *_) in enumerate(hooks)]
        inventory = [_need(kind, None if padded else name)
                     for name, (_, kind, typed, padded) in zip(names, hooks, strict=True) if typed]
        ran = [(name, kind, ok) for name, (_, kind, *_), ok in zip(names, hooks, oks, strict=True) if ok is not None]
        known = len(inventory) + sum(ok is not None and not hook[2] for ok, hook in zip(oks, hooks, strict=True))
        passed = sum(ok for _, kind, ok in ran if kind != FORMAL)
        tally = ha.tally_hooks(inventory, [_done(ok, kind if with_kind else None, name) for name, kind, ok in ran])
        self.assertEqual(tally.passed, oks.count(True))
        self.assertLessEqual(tally.total, known)
        self.assertLessEqual(tally.harness_passed, min(passed, tally.harness_total))
        if False in oks:
            self.assertLess(tally.passed, tally.total)
        if with_kind:
            self.assertEqual(tally.harness_passed, passed)
            self.assertIs(tally.formal_failed, any(kind == FORMAL and not ok for _, kind, ok in ran))
        if None not in oks:
            self.assertEqual((tally.total, tally.harness_total), (known, sum(kind != FORMAL for _, kind, *_ in hooks)))
        if all(oks):
            self.assertEqual(ha.recorded_formal("pass", tally), "pass")
        # Exact unless the receipt cannot tell which hook of a withheld label never ran.
        if not any(padded for *_, padded in hooks) and not {R, None} & {*names}:
            self.assertEqual(tally.total, known)

    def test_every_older_run_keeps_its_proven_results_and_never_completes_over_a_failure(self) -> None:
        """Older receipts of every small manifest: a kindless hook missing from the inventory, a padded name withheld
        there only, untyped results and an early stop."""
        shapes = [(label, kind, typed, padded) for label in (R, None, "")
                  for kind, typed in ((CUSTOM, True), (CUSTOM, False), (FORMAL, True))
                  for padded in ((False,) if label is None else (False, True))]
        for size in (1, 2, 3):
            for hooks in itertools.combinations_with_replacement(shapes, size):
                if not any(typed for _, _, typed, _ in hooks):
                    continue
                for oks, with_kind in itertools.product(itertools.product((True, False, None), repeat=size), (True, False)):
                    with self.subTest(hooks=hooks, oks=oks, with_kind=with_kind):
                        self._check_older_run(hooks, oks, with_kind)

    def test_older_evidence_without_an_inventory_or_kinds_stays_countable(self) -> None:
        for missing in (None, [], "x"):
            tally = ha.tally_hooks(missing, [_done(True, None, "a"), _done(False, None, "b"), None])
            self.assertEqual(tally[:4], (1, 3, 1, 3))
        tally = ha.tally_hooks([_need(FORMAL, "m"), _need(CUSTOM, "a")], [_done(True, None, "m"), _done(True, None, "a")])
        self.assertEqual((tally[:4], [r.kind for r in tally.rows]), ((2, 2, 1, 1), [FORMAL, CUSTOM]))
        self.assertEqual(ha.tally_hooks([None], [])[:2], (0, 1))

    def test_a_typed_result_settles_which_requirement_an_untyped_one_met(self) -> None:
        optional = _need(CUSTOM, optional=True)
        for hooks, results, passed, kinds in (
            ([_need(FORMAL), _need(CUSTOM)], [_done(True)], 1, [None]),
            ([_need(FORMAL), _need(CUSTOM)], [_done(True, FORMAL), _done(True)], 2, [FORMAL, CUSTOM]),
            ([_need(FORMAL), optional], [_done(True, CUSTOM), _done(True)], 1, [CUSTOM, FORMAL]),
            ([_need(FORMAL), optional], [_done(True)], 0, [None]),
            ([_need(None)], [_done(True, CUSTOM)], 1, [CUSTOM]),
            ([_need(CUSTOM)], [_done(True, "bogus")], 1, [CUSTOM]),
        ):
            with self.subTest(hooks=hooks, results=results):
                tally = ha.tally_hooks(hooks, results)
                self.assertEqual((tally.passed, tally.total), (passed, sum(not h["optional"] for h in hooks)))
                self.assertEqual([r.kind for r in tally.rows], kinds)

    def test_a_row_is_optional_only_when_every_hook_it_can_be_is_and_repeats_are_marked(self) -> None:
        required, optional = _need(CUSTOM), _need(CUSTOM, optional=True)
        for hooks, shown in (([optional], True), ([required, optional], False), ([required], False),
                             ([_need(FORMAL), optional], True)):
            with self.subTest(hooks=hooks):
                self.assertIs(ha.tally_hooks([*hooks, _need(CUSTOM, "lint")], [_done(True, CUSTOM)]).rows[0].optional, shown)
        self.assertEqual([r.repeated for r in ha.tally_hooks([required], [_done(True, CUSTOM)] * 2).rows], [False, True])
        self.assertEqual([r.repeated for r in ha.tally_hooks([required], [_done(True, CUSTOM, "gone")]).rows], [False])

    def test_formal_outcome_needs_every_required_hook_to_pass(self) -> None:
        for hooks, status in (
            ([], "skipped"), ([(False, "pass")], "pass"), ([(False, None)], "pending"), ([(False, "skipped")], "skipped"),
            ([(False, "pass"), (False, "skipped")], "skipped"), ([(False, "skipped"), (False, "fail")], "fail"),
            ([(False, "skipped"), (False, "running")], "pending"), ([(False, "pass"), (True, "fail")], "pass"),
            ([(True, "pass")], "pass"), ([(True, "fail")], "skipped"), ([(True, None), (True, "pass")], "skipped"),
        ):
            for order in itertools.permutations(hooks):
                with self.subTest(hooks=order):
                    self.assertEqual(ha.formal_outcome(order), status)

    def test_a_recorded_status_yields_only_to_its_own_contrary_evidence(self) -> None:
        model, lint = _need(FORMAL, "m"), _need(CUSTOM, "lint")
        for status, hooks, results, served in (
            ("pass", [model], [_done(False, FORMAL, "m")], "fail"), ("skipped", [model], [_done(False, None, "m")], "fail"),
            ("pass", [model, lint], [_done(True, CUSTOM, "lint")], None), ("pass", [model, lint], [], "pass"),
            ("pass", [model], [_done(True, None, "m")], "pass"), ("pass", [lint], [_done(True, CUSTOM, "lint")], "pass"),
            ("skipped", [model, lint], [_done(False, CUSTOM, "lint")], "skipped"),
            ("fail", [model], [_done(True, FORMAL, "m")], "fail"), (None, [model], [_done(False, FORMAL, "m")], None),
            ("pass", [_need(FORMAL), _need(CUSTOM)], [_done(True)], "pass"),
            ("pass", [_need(FORMAL), _need(CUSTOM)], [_done(False)], None),
            # Every result of a public name is one hook's, which passed only when none failed.
            ("pass", [model], [_done(False, FORMAL, "m"), _done(True, FORMAL, "m")], "fail"),
            ("pass", [model], [_done(True, FORMAL, "m"), _done(False, None, "m")], "fail"),
            ("pass", [model], [_done(True, FORMAL, "m")] * 2, "pass"),
            ("pass", [_need(FORMAL)], [_done(False, FORMAL), _done(True, FORMAL)], "fail"),
        ):
            with self.subTest(status=status, hooks=hooks, results=results):
                for order in itertools.permutations(results):
                    self.assertEqual(ha.recorded_formal(status, ha.tally_hooks(hooks, list(order))), served)


class TestLiveSnapshot(unittest.TestCase):
    def test_withheld_and_redacted_hooks_keep_their_own_progress_and_never_their_names(self) -> None:
        from factonio.projections.unit_history import mechanical_run
        from factonio.trail.live_progress import (
            apply_progress_event, live_gate_entry, normalize_live_snapshot, planned_names,
        )

        plan = _planned(
            ("threshold-output", FORMAL, False, 60), ("threshold-outliers", CUSTOM, False, 60),
            ("threshold-outcome", CUSTOM, True, 60), ("browser/e2e", CUSTOM, False, 60), ("lint", CUSTOM, False, 60))
        names = planned_names(plan) or []
        snap = apply_progress_event(_snap(), plan, _iso(NOW))
        for name, ok in (("threshold-outcome", True), ("browser/e2e", True), ("threshold-output", True),
                         ("threshold-outliers", False)):
            snap = apply_progress_event(snap, {"event": "hook_started", "name": name}, _iso(NOW), names)
            snap = apply_progress_event(snap, {"event": "hook_finished", "name": name, "ok": ok, "duration_s": 1},
                                        _iso(NOW), names)
        self.assertEqual(normalize_live_snapshot(snap), snap)
        clean = normalize_live_snapshot(snap)
        assert clean is not None
        entry = live_gate_entry(clean)
        self.assertNotIn("browser", json.dumps([clean, entry]))
        self.assertEqual([(h["name"], h["kind"], h["status"]) for h in entry["hooks"]],
                         [("threshold-output", FORMAL, "pass"), ("threshold-outliers", CUSTOM, "fail"),
                          ("threshold-outcome", CUSTOM, "pass"), ("lint", CUSTOM, "pending")])
        self.assertEqual((entry["counts"]["harness_passed"], entry["counts"]["harness_total"]), (2, 4))
        run = mechanical_run(entry)
        self.assertEqual((run["harness_passed"], run["harness_total"], run["formal"]), (1, 3, "pass"))

    def test_an_optional_formal_failure_never_fails_the_live_group(self) -> None:
        from factonio.trail.live_progress import apply_progress_event

        for required, state in ((True, "pass"), (False, "skipped")):
            hooks = [("extra", FORMAL, True, 60), *([("model", FORMAL, False, 60)] if required else [])]
            snap = apply_progress_event(_snap(), _planned(*hooks), _iso(NOW))
            for name, *_ in hooks:
                snap = apply_progress_event(snap, {"event": "hook_finished", "name": name, "ok": name == "model"}, _iso(NOW))
            self.assertEqual(snap["check_groups"]["formal"]["state"], state)


class TestLiveClaims(unittest.TestCase):
    def _live(self, plan: dict[str, Any], *finished: tuple[str, bool]) -> dict[str, Any]:
        from factonio.trail.live_progress import (
            apply_progress_event, live_gate_entry, normalize_live_snapshot, planned_names,
        )

        snap, names = apply_progress_event(_snap(), plan, _iso(NOW)), planned_names(plan) or []
        for name, ok in finished:
            snap = apply_progress_event(snap, {"event": "hook_finished", "name": name, "ok": ok}, _iso(NOW), names)
        clean = normalize_live_snapshot(json.loads(json.dumps(snap)))
        assert clean is not None
        return live_gate_entry(clean)

    def test_a_passing_model_is_a_live_formal_pass_only_while_in_sync(self) -> None:
        plan = _planned(("model", FORMAL, False, 60), ("wait", CUSTOM, False, 60))
        for in_sync, shown in ((True, ("pass", True)), (False, ("fail", False)), (None, ("pass", False))):
            with self.subTest(in_sync=in_sync):
                entry = self._live({**plan, "formal_in_sync": in_sync}, ("model", True))
                self.assertEqual((entry["formal_spec"], entry["formal_in_sync"]), shown)
                self.assertIsNone(entry["check_group_durations"]["formal"])  # none was reported

    def test_the_harness_reports_whether_the_model_is_in_sync_before_it_runs(self) -> None:
        for stale in (False, True):
            with self.subTest(stale=stale), _batched() as repo:
                model, seen = _model(repo), list[dict[str, Any]]()
                if stale:
                    (repo.root / "svc" / "cli.py").write_text("print(321)\n", encoding="utf-8")
                repo.plan([model])
                head = _commit_all(repo.root, "plan")
                res = mv.run_mechanical_verify_local(str(repo.root), head_sha=head, base_ref=head, progress_cb=seen.append)
                self.assertIs(seen[0]["formal_in_sync"], not stale)
                self.assertEqual((res["formal_spec"]["status"], res["formal_spec"]["in_sync"]),
                                 ("fail", False) if stale else ("pass", True))
                self.assertEqual(self._live(seen[0], ("model", True))["formal_spec"], res["formal_spec"]["status"])

    def test_a_failed_model_fails_the_live_group_before_the_others_end(self) -> None:
        plan = _planned(("first", FORMAL, False, 60), ("last", FORMAL, False, 60))
        self.assertEqual(self._live(plan, ("first", False))["formal_spec"], "fail")
        self.assertEqual(self._live(plan, ("first", True))["formal_spec"], "running")

    def test_a_long_plan_never_hides_unfinished_required_work(self) -> None:
        from factonio.projections.unit_history import mechanical_run
        from factonio.trail.live_progress import MAX_LIVE_HOOKS

        def counts(entry: dict[str, Any]) -> tuple[int, ...]:
            run = mechanical_run(entry)
            return (entry["counts"]["harness_passed"], entry["counts"]["harness_total"], run["harness_passed"],
                    run["harness_total"])

        extra = [(f"extra{i}", CUSTOM, True, 60) for i in range(MAX_LIVE_HOOKS - 1)]
        entry = self._live(_planned(("lint", CUSTOM, False, 60), *extra, ("wait", CUSTOM, False, 60)), ("lint", True))
        self.assertEqual((counts(entry), len(entry["hooks"])), ((1, 2, 1, 2), MAX_LIVE_HOOKS))
        self.assertEqual([entry["hooks"][i]["name"] for i in (0, 1, -1)], ["lint", "extra0", "wait"])
        many = [(f"h{i}", CUSTOM, False, 60) for i in range(MAX_LIVE_HOOKS)]
        entry = self._live(_planned(*many, ("late", CUSTOM, False, 60), ("model", FORMAL, False, 60)),
                           *((name, True) for name, *_ in many), ("late", True), ("model", True))
        self.assertEqual(counts(entry), (MAX_LIVE_HOOKS + 2, MAX_LIVE_HOOKS + 2, MAX_LIVE_HOOKS + 1, MAX_LIVE_HOOKS + 1))
        self.assertEqual((entry["formal_spec"], len(entry["hooks"])), ("pass", MAX_LIVE_HOOKS))

    def test_a_required_hook_beyond_the_listed_ones_is_credited_only_with_what_it_did(self) -> None:
        from factonio.projections.unit_history import mechanical_run
        from factonio.trail.live_progress import MAX_LIVE_HOOKS

        many = [(f"h{i}", CUSTOM, False, 60) for i in range(MAX_LIVE_HOOKS)]
        plan = _planned(*many, ("extra", CUSTOM, True, 60), ("private/late", CUSTOM, False, 60), ("model", FORMAL, False, 60))
        for finished, passed, formal in (
            ((), 0, "queued"), ((("private/late", True),), 1, "queued"), ((("private/late", True),) * 2, 1, "queued"),
            ((("private/late", False), ("model", True)), 0, "pass"), ((("private/late", True), ("model", False)), 1, "fail"),
            ((("extra", True), ("unknown", True)), 0, "queued"),
        ):
            with self.subTest(finished=finished):
                entry = self._live(plan, *finished)
                run = mechanical_run(entry)
                self.assertEqual((run["harness_passed"], run["harness_total"], entry["formal_spec"]),
                                 (passed, MAX_LIVE_HOOKS + 1, formal))
                self.assertEqual((entry["counts"]["harness_total"], len(entry["hooks"])), (MAX_LIVE_HOOKS + 2, MAX_LIVE_HOOKS))
                self.assertNotIn("late", json.dumps(entry))

    def test_a_running_unlisted_hook_keeps_the_snapshot_fresh_for_its_own_timeout(self) -> None:
        from factonio.trail.live_progress import MAX_LIVE_HOOKS, STALE_GRACE_S, apply_progress_event, max_stale_s, planned_names

        plan = _planned(*((f"h{i}", CUSTOM, False, 60) for i in range(MAX_LIVE_HOOKS)), ("late", CUSTOM, False, 900))
        snap, names = apply_progress_event(_snap(), plan, _iso(NOW)), planned_names(plan) or []
        for event in ({"event": "hook_started", "name": "late"}, {"event": "hook_finished", "name": "h0", "ok": True}):
            snap = apply_progress_event(snap, event, _iso(NOW), names)
        self.assertEqual(max_stale_s(snap), 900 + STALE_GRACE_S)

    def test_malformed_live_facts_fail_closed(self) -> None:
        from factonio.trail.live_progress import normalize_live_snapshot

        good = _snap()
        older = {k: v for k, v in good.items() if k not in ("formal_in_sync", "unlisted_required")}
        self.assertEqual(normalize_live_snapshot(older), good)
        for bad in ({"formal_in_sync": 1}, {"unlisted_required": None}, {"unlisted_required": {"harness": 1}},
                    {"unlisted_required": {"harness": -1, "formal": 0}}, {"unlisted_required": {"harness": True, "formal": 0}},
                    {"unlisted_required": [None]}, {"unlisted_required": [{**_need(CUSTOM, None), "status": "done"}]},
                    {"unlisted_required": [{**_need(CUSTOM, "lint"), "status": "pass"}]},
                    {"unlisted_required": [{**_need(CUSTOM, None, optional=True), "status": "pass"}]}):
            self.assertIsNone(normalize_live_snapshot({**good, **bad}), bad)


def _run(repo: _Batched, hooks: list[dict[str, Any]], batches: Any = None, **fields: Any) -> dict[str, Any]:
    repo.plan(hooks, batches, **fields)
    head = _commit_all(repo.root, "plan")
    return mv.run_mechanical_verify_local(str(repo.root), head_sha=head, base_ref=head)


def _model(repo: _Batched, name: str = "model", code: Any = 0, **fields: Any) -> dict[str, Any]:
    return repo.hook(name, code, kind=FORMAL, covers=["svc/cli.py"], sync_commit=_git(repo.root, "rev-parse", "HEAD"),
                     bounds="3 states", mutation_proof={"command": "false"}, **fields)


def _dying(name: str) -> Any:
    real = hr._execute_hook

    def execute(hook: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
        if hook["name"] == name:
            raise EnvRunnerError("runner died")
        return real(hook, *args, **kwargs)

    return mock.patch.object(hr, "_execute_hook", execute)


def failing_teardown(then: Callable[[Path], object] = lambda _work: None) -> Any:
    """Every runner session runs ``then`` on its checkout and fails once its checks are done."""
    real = mv.open_runner_session

    @contextlib.contextmanager
    def leaking(work: Path, *args: Any, **kwargs: Any) -> Iterator[Any]:
        with real(work, *args, **kwargs) as session:
            yield session
        then(work)
        raise EnvRunnerError("container still running")

    return mock.patch.object(mv, "open_runner_session", leaking)


class TestReceiptEvidence(unittest.TestCase):
    def test_a_runner_failure_keeps_finished_results_failures_and_timings(self) -> None:
        with _batched() as repo, _dying("late"):
            res = _run(repo, [_model(repo), repo.hook("bad", 3), repo.hook("late"), repo.hook("never")])
            self.assertEqual([(h["name"], h["ok"]) for h in res["hook_results"]], [("model", True), ("bad", False)])
            self.assertEqual((res["formal_spec"]["status"], len(res["required_hooks"])), ("pass", 4))
            self.assertEqual(res["formal_spec"]["duration_s"], res["hook_results"][0]["duration_s"])
            self.assertEqual((res["mechanical_checks"]["status"], res["mechanical_checks"]["hooks_ok"]), ("fail", False))
            errors = "\n".join(res["public_errors"])
            for line in ("Required hook 'bad' failed", "Required hook 'bad' exited 3", "runner died"):
                self.assertIn(line, errors)
            self.assertNotIn("+never", repo.events())

    def test_a_model_the_runner_failure_interrupted_is_neither_passed_nor_skipped(self) -> None:
        with _batched() as repo, _dying("model"):
            res = _run(repo, [repo.hook("lint"), _model(repo)])
            self.assertEqual((res["formal_spec"]["status"], res["mechanical_checks"]["status"]), ("pending", "fail"))

    def test_a_failed_teardown_fails_the_run_and_keeps_every_outcome(self) -> None:
        with _batched() as repo, failing_teardown():
            res = _run(repo, [_model(repo), repo.hook("lint")])
            self.assertEqual((res["formal_spec"]["status"], [h["ok"] for h in res["hook_results"]]), ("pass", [True, True]))
            self.assertEqual((res["mechanical_checks"]["status"], res["mechanical_checks"]["ok"]), ("fail", False))
            self.assertEqual(res["public_errors"],
                             ["Harness runtime session failed (container still running) after the checks ran"])
            self.assertEqual(res["gate_loosening"], {"checked": True, "loosened": False, "findings": []})

    def test_what_a_failed_teardown_loosened_is_reported_beside_the_finished_checks(self) -> None:
        removed = "Gate loosening: .factonio/harness.json committed at the base was removed"
        for then, finding in ((lambda work: (work / ".factonio/harness.json").unlink(), removed),
                              (lambda work: shutil.rmtree(work / ".git"), "after the runtime session closed")):
            with self.subTest(finding=finding), _batched() as repo, failing_teardown(then):
                res = _run(repo, [_model(repo), repo.hook("lint")])
                self.assertEqual((res["formal_spec"]["status"], [h["ok"] for h in res["hook_results"]]), ("pass", [True, True]))
                gate = res["gate_loosening"]
                self.assertEqual((gate["loosened"], res["mechanical_checks"]["status"]), (True, "fail"))
                self.assertIn(finding, "\n".join(gate["findings"]))
                self.assertLessEqual(set(gate["findings"]), set(res["public_errors"]))
                self.assertEqual(len(gate["findings"]), len(set(gate["findings"])))

    def test_a_failed_doctor_leaves_every_required_hook_counted_and_no_model_passed(self) -> None:
        with _batched() as repo:
            hooks = [repo.hook("lint"), repo.hook("warn", optional=True), _model(repo)]
            res = _run(repo, hooks, phases={"doctor": ["false"]})
            self.assertEqual(([h["name"] for h in res["required_hooks"]], res["hook_results"], repo.events()),
                             (["lint", "model"], [], []))
            self.assertNotIn(res["formal_spec"]["status"], ("pass", "skipped"))

    def test_a_hook_without_a_kind_is_required_like_any_other(self) -> None:
        with _batched() as repo:
            lint = {k: v for k, v in repo.hook("lint").items() if k != "kind"}
            res = _run(repo, [lint])
            self.assertEqual(res["required_hooks"], [_need(CUSTOM, "lint")])

    def test_an_optional_model_never_gates(self) -> None:
        with _batched() as repo:
            res = _run(repo, [repo.hook("lint"), _model(repo, code=2, optional=True)])
            self.assertEqual((res["formal_spec"]["status"], res["mechanical_checks"]["status"]), ("skipped", "pass"))


class TestEligibility(unittest.TestCase):
    def test_a_padded_declaration_stays_rejected_and_an_untyped_one_decides_nothing(self) -> None:
        """The gate judges a manifest exactly as before required hooks were reported in full."""
        from factonio.verification.formal import (
            build_mechanical_verify_evidence, derive_fast_path_from_receipt, evaluate_ci_pre_gate,
            validate_mechanical_verify_receipt,
        )

        sha = "a" * 40
        target = {"target_mode": "local", "branch": "feat", "base_branch": "main", "head_sha": sha}
        ci = evaluate_ci_pre_gate(policy="never", rigor="standard", target_mode="local")
        flags = dict.fromkeys(("harness_valid", "doctor_ok", "hooks_ok", "read_only_probes_ok", "formal_specs_in_sync",
                               "ran", "ok"), True)

        def judged(required: list[dict[str, Any]], results: list[dict[str, Any]]) -> tuple[bool, str]:
            ok = all(r["ok"] for r in results)
            receipt = build_mechanical_verify_evidence(
                **target, repo="acme/svc", ci_gate=ci, harness_present=True,
                mechanical_checks={**flags, "hooks_ok": ok, "ok": ok},
                formal_spec={"status": "pass", "in_sync": True, "checked": True}, has_ui=False, scenarios=[],
                gate_loosening={"checked": True, "loosened": False, "findings": []}, required_hooks=required,
                hook_results=results, changed_files=["core.py"], pure_core_globs=["core.py"])
            fast = derive_fast_path_from_receipt(receipt, rigor="standard")
            return validate_mechanical_verify_receipt(receipt, **target)[0], fast["diff_mode"]

        seen = set()
        for names in itertools.product(("arch", " arch "), ("model", " model "), ("extra", " extra ", "a/b")):
            for untyped, oks in itertools.product((True, False), itertools.product((True, False), repeat=3)):
                hooks = [{"name": name, **({} if kind == CUSTOM and untyped else {"kind": kind})}
                         for name, kind in zip(names, ("architecture", FORMAL, CUSTOM), strict=True)]
                ran = [{"name": h["name"].strip(), "kind": h.get("kind", CUSTOM), "ok": ok} for h, ok in zip(hooks, oks, strict=True)]
                required, results = mc.hook_evidence({"hooks": hooks, "hook_results": {"results": ran}}, timings=True)
                before = [{"name": h["name"], "kind": h["kind"], "optional": False} for h in hooks if h.get("kind")]
                with self.subTest(hooks=hooks, oks=oks):
                    self.assertEqual(judged(required, results), judged(before, results))
                    seen.add((" arch " in names, judged(required, results)))
        self.assertEqual(seen, {(False, (True, "fast_path")), (False, (False, "full")), (True, (False, "full"))})


class TestPublicErrors(unittest.TestCase):
    def test_diagnostics_withhold_a_name_only_after_the_barrier_judged_the_whole_line(self) -> None:
        def shown(line: str, *names: str) -> str:
            result = {"ok": False, "exit_code": 4, "stdout": line, "stderr": ""}
            return str(mc.failing_hook_diagnostics(result, names=pe.withheld_names(names))["output_excerpt"])

        self.assertEqual(shown("error: threshold-output/e2e/example-detail", "threshold-output/e2e"), f"error: {R}/example-detail")
        self.assertEqual(shown("error: holdout/e2e/example-detail", "holdout/e2e"), "[withheld: barrier]")
        self.assertEqual(shown("error: browser/\x1b[31me2e\x1b[0m failed", "browser/e2e"), f"error: {R} failed")
        self.assertEqual(shown("error: lint failed", "lint", "li\u200bnt"), "error: lint failed")
        self.assertEqual(shown("error: browser/e2e failed", "browser\uff0fe2e"), f"error: {R} failed")
        self.assertEqual(shown("error: src/app.ts broke", "browser/e2e"), "error: src/app.ts broke")
        self.assertEqual(pe.shown_name("browser\uff0fe2e"), R)

    def test_journey_evidence_names_no_path_like_hook(self) -> None:
        from factonio.harness.journey_receipt import with_journey_fields

        result = {"id": "open", "verdict": "met", "statistic": "p95", "value_ms": 1.0, "target_ms": 2.0,
                  "target_met": True, "ceiling_ms": None, "review_by": None, "successes": 1, "failures": 0}
        for hook, label, status in (("browser/e2e", R, "pass"), ("perf", "perf", "pass"), ("", "", "fail"), (None, None, "fail")):
            with self.subTest(hook=hook):
                receipt = with_journey_fields({"public_errors": [], "status": "pass", "ok": True}, {
                    "journey_results": [{**result, "hook": hook}], "target_misses": [], "journey_as_of": "2026-12-01",
                    "journey_base_sha": "b" * 40})
                self.assertEqual((receipt["journey_results"][0]["hook"], receipt["status"]), (label, status))

    def test_error_lines_withhold_private_names_and_keep_the_rest(self) -> None:
        with _batched() as repo:
            bad = repo.hook("browser/e2e", 3)
            bad["command"] = ["sh", "-c", "echo 'error: browser/e2e broke in src/app.ts' >&2; exit 3"]
            res = _run(repo, [bad, repo.hook("safe"), repo.hook("threshold-output"), repo.hook("a\\b")],
                       [["browser/e2e"], ["safe", "threshold-output", "a\\b"]])
            errors = "\n".join(res["public_errors"])
            self.assertIn(f"Hook(s) not run after the failed batch: 'safe', 'threshold-output', '{R}'", errors)
            self.assertIn(f"Required hook '{R}' failed", errors)
            self.assertIn(f"Required hook '{R}' exited 3: error: {R} broke in src/app.ts", errors)
            self.assertEqual(res["hook_results"][0]["output_excerpt"], f"error: {R} broke in src/app.ts")
            for leaked in ("browser/e2e", "a\\"):
                self.assertNotIn(leaked, errors)

    def test_a_finding_about_a_hook_only_the_base_declares_withholds_its_name(self) -> None:
        with _batched() as repo:
            repo.plan([repo.hook("lint"), repo.hook("browser/e2e")])
            base = _commit_all(repo.root, "base")
            repo.plan([repo.hook("lint")])
            head = _commit_all(repo.root, "head")
            res = mv.run_mechanical_verify_local(str(repo.root), head_sha=head, base_ref=base)
            text = json.dumps([res["public_errors"], res["gate_loosening"]])
            self.assertIn(f"required hook '{R}'", text)
            self.assertNotIn("browser", text)
            self.assertNotIn("_declared_hooks", res)


class TestRecordedReads(unittest.TestCase):
    def _gate(self, **fields: Any) -> dict[str, Any]:
        from factonio import trail
        from tests._env import isolated_hermes_home

        with isolated_hermes_home():
            from tests._repo_fixtures import seed_checks
            seed_checks("t1", {**_receipt(), **fields})
            from factonio import ledger
            gate, = trail.check_summaries(["t1"], histories={"t1": ledger.read("t1")})["t1"]
            return gate

    def test_a_required_result_missing_from_an_older_inventory_counts_on_both_reads(self) -> None:
        from factonio.projections.unit_history import mechanical_run

        lint = _need(CUSTOM, "lint")
        for name, ok in itertools.product(("test", R), (True, False)):
            for required, results in itertools.product(
                    ([lint], [lint, _need(CUSTOM, name)]),
                    itertools.permutations([_done(True, CUSTOM, "lint"), _done(ok, CUSTOM, name)])):
                with self.subTest(name=name, ok=ok, required=required, results=results):
                    gate = self._gate(required_hooks=required, hook_results=list(results))
                    run = mechanical_run(gate)
                    self.assertEqual((gate["counts"]["harness_passed"], gate["counts"]["harness_total"]), (1 + ok, 2))
                    self.assertEqual((run["harness_passed"], run["harness_total"]), (1 + ok, 2))
        gate = self._gate(required_hooks=[_need(CUSTOM)], hook_results=[_done(True, CUSTOM), _done(False, CUSTOM)])
        self.assertEqual([h["status"] for h in gate["hooks"]], ["pass", "fail"])

    def test_a_requirement_whose_padded_name_was_withheld_keeps_its_outcome_on_both_reads(self) -> None:
        from factonio.projections.unit_history import mechanical_run

        lint, synced = _need(CUSTOM, "lint"), {"status": "pass", "in_sync": True, "checked": True, "hook_count": 1}
        linted = _done(True, CUSTOM, "lint")
        for required, results, cards, harness, formal in (
            ([lint, _need(FORMAL, None)], [linted, _done(True, FORMAL, "model")], (2, 2), (1, 1), "pass"),
            ([lint, _need(FORMAL, None)], [linted, _done(False, FORMAL, "model")], (1, 2), (1, 1), "fail"),
            ([_need(CUSTOM, None), _need(FORMAL, None)], [linted, _done(True, FORMAL, "model")], (2, 2), (1, 1), "pass"),
            ([_need(CUSTOM, None), _need(FORMAL, None)], [_done(True, CUSTOM), _done(True, FORMAL)], (2, 2), (1, 1), "pass"),
            ([_need(CUSTOM, None)], [linted, _done(True, CUSTOM)], (2, 2), (2, 2), "pass"),
            ([lint, _need(CUSTOM, None)], [linted, _done(True, CUSTOM, "model")], (2, 2), (2, 2), "pass"),
            ([_need(FORMAL, " model ")], [_done(True, None, "model")], (1, 1), (0, 0), "pass"),
            ([lint, _need(FORMAL, " proof ")], [_done(False, None, "lint"), _done(True, None, "proof")], (1, 2), (0, 1), "pass"),
            ([lint, _need(FORMAL, None)], [_done(False, None, "lint"), _done(True, None, "proof")], (1, 2), (0, 1), "pass"),
        ):
            for hooks, found in itertools.product(itertools.permutations(required), itertools.permutations(results)):
                with self.subTest(required=hooks, results=found):
                    gate = self._gate(required_hooks=list(hooks), hook_results=list(found), formal_spec=synced)
                    run = mechanical_run(gate)
                    self.assertEqual((gate["counts"]["harness_passed"], gate["counts"]["harness_total"]), cards)
                    self.assertEqual((run["harness_passed"], run["harness_total"]), harness)
                    self.assertEqual((gate["formal_spec"], run["formal"]), (formal, formal))

    def _served(self, required: list[Any], results: list[Any], formal: str) -> tuple[Any, ...]:
        """The rows and figures both Dashboard reads serve for one older receipt, which they leave as stored."""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from dashboard import plugin_api
        from tests._env import isolated_hermes_home
        from tests.test_merged_pr_unit_settlement import _insert_cards

        app = FastAPI()
        app.include_router(plugin_api.router)
        client, sha = TestClient(app), "b" * 40
        evidence = {
            "schema_version": 1, "repo": "acme/demo", "head_sha": sha, "target_mode": "pr", "pr_number": 8,
            "base_branch": "main", "status": "fail", "ok": False, "harness_present": True,
            "mechanical_checks": {"status": "fail", "ran": True, "ok": False, "hooks_ok": False},
            "formal_spec": {"status": formal, "in_sync": True, "duration_s": 2.0},
            "required_hooks": required, "hook_results": results}
        with isolated_hermes_home(stores=True) as home:
            _insert_cards(home / "kanban.db", "case", [{
                "id": "t_build", "title": "[build] Fixture", "status": "done", "skill": "factonio:build", "offset": 1,
                "body": "- Repository: `acme/demo`", "meta": {"repo": "acme/demo", "pr_number": 8, "head_sha": sha}}])
            from tests._repo_fixtures import seed_checks, _trail_rows
            row = seed_checks("case", evidence, repo_slug="acme-demo", why="x")
            stored = _trail_rows("mechanical_verify", "case")
            self.assertEqual([d["id"] for d in stored], [row["id"]])
            from tests.test_watchdog_metrics_api import _cards
            cards = _cards(workstream="case")
            detail = client.get("/v2/workstreams/case")
            self.assertEqual(detail.status_code, 200)
            self.assertNotIn("private", json.dumps(cards) + detail.text)
            self.assertEqual(_trail_rows("mechanical_verify", "case"), stored)
        gate, = cards["workstreams"]["case"]["mechanical_verifications"]
        unit, = detail.json()["units"]
        run = unit["rounds"][0]["mechanical"]
        return ([(h["name"], h["kind"], h["optional"], h["status"], h["duration_s"]) for h in gate["hooks"]],
                (gate["counts"]["harness_passed"], gate["counts"]["harness_total"], gate["formal_spec"]),
                [(c["group"], c["name"], c["state"], c["duration_seconds"]) for c in unit["checks"]],
                (run["harness_passed"], run["harness_total"], run["formal"]))

    def test_a_required_check_with_a_path_like_name_keeps_its_row_on_both_reads(self) -> None:
        for second, harness, formal in ((CUSTOM, (1, 3), "skipped"), (FORMAL, (1, 2), "fail")):
            checks = [("/private/check-one", CUSTOM, True, 1.0), ("/private/check-two", second, False, 2.0),
                      ("docs", CUSTOM, False, 3.0)]
            for order, reverse_plan in itertools.product((checks, checks[::-1]), (False, True)):
                with self.subTest(second=second, order=order, reverse_plan=reverse_plan):
                    plan = [_need(kind, name) for name, kind, *_ in checks][::-1 if reverse_plan else 1]
                    results = [{**_done(ok, kind, name), "duration_s": s} for name, kind, ok, s in order]
                    served = self._served(plan, results, formal)
                    hidden = [[{**h, "name": h["name"] if h["name"] == "docs" else R} for h in hooks] for hooks in (plan, results)]
                    self.assertEqual(served, self._served(hidden[0], hidden[1], formal))
                    rows, cards, v2, run = served
                    shown = [(R if "/" in name else name, kind, "pass" if ok else "fail", s) for name, kind, ok, s in order]
                    self.assertEqual(rows, [(name, kind, False, state, s) for name, kind, state, s in shown])
                    self.assertEqual([c[1:] for c in v2 if c[0] == "harness"], [(name, state, s) for name, _, state, s in shown])
                    self.assertEqual([c[1:] for c in v2 if c[0] == "formal"], [("Formal", formal, 2.0)])
                    self.assertEqual((cards, run), ((1, 3, formal), (*harness, formal)))

    def test_only_a_declared_required_result_gets_a_row_for_a_hidden_name(self) -> None:
        path, lint = "/private/x", _need(CUSTOM, "lint")
        for required, results, shown in (
            ([_need(CUSTOM, path)], [_done(True, CUSTOM, path), _done(False, CUSTOM, path)], [(R, CUSTOM, "pass")]),
            ([_need(CUSTOM, path)], [_done(False, None, path)], [(R, CUSTOM, "fail")]),
            ([_need(CUSTOM, path), _need(FORMAL, path)], [_done(True, None, path)], [(R, None, "pass")]),
            ([_need(CUSTOM, path), lint], [], []), ([lint], [_done(True, CUSTOM, path)], []),
            ([_need(CUSTOM, path)], [_done(True, FORMAL, path)], []),
            ([_need(CUSTOM, path, optional=True), lint], [_done(True, CUSTOM, path)], []),
            ([_need(CUSTOM, None)], [_done(True, CUSTOM, None)], []), ([_need(CUSTOM, "")], [_done(True, CUSTOM, "")], []),
            ([], [_done(True, CUSTOM, path)], [(R, CUSTOM, "pass")]),
        ):
            with self.subTest(required=required, results=results):
                gate = self._gate(required_hooks=required, hook_results=results,
                                  optional_hook_results=[_done(True, CUSTOM, "/private/optional")])
                self.assertEqual([(h["name"], h["kind"], h["status"]) for h in gate["hooks"]], shown)
                self.assertNotIn("private", json.dumps(gate))

    def test_v2_checks_keep_each_redacted_hook_with_its_outcome_and_timing(self) -> None:
        from factonio.projections.workstream_units import checks_view

        gate = self._gate(required_hooks=[_need(CUSTOM)] * 2, hook_results=[
            {**_done(True, CUSTOM), "duration_s": 1.5}, {**_done(False, CUSTOM), "duration_s": 2.5}],
            optional_hook_results=[_done(True, CUSTOM)])
        with mock.patch("factonio.projections.workstream_units.mv_receipt", return_value=gate):
            rows = [c for c in checks_view({}) if c["group"] == "harness"]
        self.assertEqual([(c["name"], c["state"], c["duration_seconds"]) for c in rows],
                         [(R, "pass", 1.5), (R, "fail", 2.5), (R, "pass", None)])
        gate["hooks"] = [{"name": f"x {R}", "status": "pass"}, {"name": "/home/me/x", "status": "pass"}]
        with mock.patch("factonio.projections.workstream_units.mv_receipt", return_value=gate):
            self.assertEqual([(c["name"], c["state"]) for c in checks_view({}) if c["group"] == "harness"],
                             [("/home/me/x", "pass")])

    def test_trail_reads_withhold_the_path_like_names_an_older_receipt_recorded(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from dashboard import plugin_api
        from factonio import trail
        from tests._env import isolated_hermes_home

        app = FastAPI()
        app.include_router(plugin_api.router)
        client = TestClient(app)
        errors = ["Required hook 'lint' exited 3: error: src/app.ts broke before browser/e2e",
                  "Hook(s) not run after the failed batch: 'model', 'browser/e2e', \"it's/x\""]
        evidence = {**_receipt(), "public_errors": errors, "changed_files": ["browser/e2e/open.ts"],
                    "required_hooks": [_need(CUSTOM, "lint"), _need(CUSTOM, "old/raw")],
                    "hook_results": [{**_done(False, CUSTOM, "lint"), "output_excerpt": "see old/raw"}],
                    "journey_results": [{"id": "open", "hook": "perf/open"}]}
        with isolated_hermes_home(stores=True):
            from tests._repo_fixtures import seed_checks
            row = seed_checks("t1", evidence, why="x")
            stored = trail.get_decision(row["id"])
            for path in (f"/trail/{row['id']}", "/v2/trail?workstream=t1"):
                with self.subTest(path=path):
                    res = client.get(path)
                    self.assertEqual(res.status_code, 200)
                    body = res.json()
                    shown = (body.get("decision") or (body.get("decisions") or body.get("items"))[0])["evidence"]
                    self.assertEqual(shown["public_errors"], [
                        f"Required hook 'lint' exited 3: error: src/app.ts broke before {R}",
                        f"Hook(s) not run after the failed batch: 'model', '{R}', \"{R}\""])
                    self.assertEqual([h["name"] for h in shown["required_hooks"]], ["lint", None])
                    self.assertEqual((shown["hook_results"][0]["output_excerpt"], shown["journey_results"][0]["hook"]),
                                     (f"see {R}", R))
                    self.assertEqual(shown["changed_files"], ["browser/e2e/open.ts"])
            self.assertEqual(trail.get_decision(row["id"]), stored)

    def test_withheld_results_count_without_a_row_and_an_optional_one_never_replaces_them(self) -> None:
        gate = self._gate(
            required_hooks=[_need(CUSTOM, None), _need(CUSTOM), _need(CUSTOM, "lint")],
            hook_results=[_done(True, CUSTOM, None), _done(False, CUSTOM)],
            optional_hook_results=[_done(True, CUSTOM), _done(True, CUSTOM, "extra")])
        self.assertEqual((gate["counts"]["harness_passed"], gate["counts"]["harness_total"]), (1, 3))
        self.assertEqual([(h["name"], h["optional"], h["status"]) for h in gate["hooks"]],
                         [(R, False, "fail"), (R, True, "pass"), ("extra", True, "pass")])


if __name__ == "__main__":
    unittest.main()
