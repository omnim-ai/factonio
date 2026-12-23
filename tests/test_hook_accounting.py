"""Required hook accounting (`foundation/hook_accounting.py`) and what it changes at each surface: the live snapshot,
the Mechanical Verification receipt after a stop or runner failure, public error lines and recorded evidence."""

from __future__ import annotations

import contextlib
import itertools
import json
import unittest
from typing import Any, Iterator, Optional
from unittest import mock

from tests._harness_fixtures import _commit_all, _git
from tests._mechanical_verify import _receipt
from tests.test_harness_batches import _batched, _Batched
from tests.test_mechanical_verify_live_progress import NOW, _iso, _planned, _snap

from factonio.foundation import hook_accounting as ha
from factonio.foundation.ports import EnvRunnerError
from factonio.harness import mechanical_verify as mv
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
            # A withheld requirement without a result may be the unlisted one: neither counted twice nor credited.
            ([lint, hidden], [listed, ok], (1, 2, 1, 2)), ([lint, hidden], [listed, bad], (1, 2, 1, 2)),
            ([lint, hidden], [listed, _done(True, CUSTOM, None), bad], (2, 3, 2, 3)),
            ([lint, _need(FORMAL, None)], [listed, bad], (1, 3, 1, 2)),
        ):
            for order in itertools.permutations(results):
                with self.subTest(hooks=hooks, results=order):
                    self.assertEqual(ha.tally_hooks(hooks, list(order))[:4], counts)

    def test_every_older_run_keeps_its_proven_results_and_never_completes_over_a_failure(self) -> None:
        """Older receipts of every small manifest: a kindless hook missing from the inventory, a padded name withheld
        there only, untyped results and an early stop."""
        shapes = [(label, kind, typed, padded) for label in (R, None, "")
                  for kind, typed in ((CUSTOM, True), (CUSTOM, False), (FORMAL, True))
                  for padded in ((False,) if label is None else (False, True))]
        for size in (2, 3):
            for hooks in itertools.combinations_with_replacement(shapes, size):
                names = [f"h{i}" if label == "" else label for i, (label, *_) in enumerate(hooks)]
                inventory = [_need(kind, None if padded else name)
                             for name, (_, kind, typed, padded) in zip(names, hooks, strict=True) if typed]
                if not inventory:
                    continue
                for oks in itertools.product((True, False, None), repeat=size):
                    ran = [(name, kind, ok) for name, (_, kind, *_), ok in zip(names, hooks, oks, strict=True)
                           if ok is not None]
                    known = len(inventory) + sum(ok is not None and not hook[2] for ok, hook in zip(oks, hooks, strict=True))
                    for with_kind in (True, False):
                        tally = ha.tally_hooks(
                            inventory, [_done(ok, kind if with_kind else None, name) for name, kind, ok in ran])
                        with self.subTest(hooks=hooks, oks=oks, with_kind=with_kind):
                            self.assertLessEqual(tally.passed, oks.count(True))
                            self.assertLessEqual(tally.total, known)
                            if with_kind:
                                self.assertLessEqual(tally.harness_passed, sum(ok for _, kind, ok in ran if kind != FORMAL))
                            if any(not ok for _, _, ok in ran):
                                self.assertLess(tally.passed, tally.total)
                            if with_kind and any(kind != FORMAL and not ok for _, kind, ok in ran):
                                self.assertLess(tally.harness_passed, tally.harness_total)
                            # Exact unless the receipt cannot tell which hook of a shared label never ran.
                            if not any(padded for *_, padded in hooks) and (None not in oks or not {R, None} & {*names}):
                                self.assertEqual((tally.passed, tally.total), (oks.count(True), known))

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
        ):
            with self.subTest(status=status, hooks=hooks, results=results):
                self.assertEqual(ha.recorded_formal(status, ha.tally_hooks(hooks, results)), served)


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
        for leaked in ("threshold", "browser"):
            self.assertNotIn(leaked, json.dumps([clean, entry]))
        self.assertEqual([(h["name"], h["kind"], h["status"]) for h in entry["hooks"]],
                         [(R, FORMAL, "pass"), (R, CUSTOM, "fail"), (R, CUSTOM, "pass"), ("lint", CUSTOM, "pending")])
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
        real = mv.open_runner_session

        @contextlib.contextmanager
        def leaking(*args: Any, **kwargs: Any) -> Iterator[Any]:
            with real(*args, **kwargs) as session:
                yield session
            raise EnvRunnerError("container still running")

        with _batched() as repo, mock.patch.object(mv, "open_runner_session", leaking):
            res = _run(repo, [_model(repo), repo.hook("lint")])
            self.assertEqual((res["formal_spec"]["status"], [h["ok"] for h in res["hook_results"]]), ("pass", [True, True]))
            self.assertEqual((res["mechanical_checks"]["status"], res["mechanical_checks"]["ok"]), ("fail", False))
            self.assertEqual(res["public_errors"],
                             ["Harness runtime session failed (container still running) after the checks ran"])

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


class TestPublicErrors(unittest.TestCase):
    def test_error_lines_withhold_private_names_and_keep_the_rest(self) -> None:
        with _batched() as repo:
            bad = repo.hook("browser/e2e", 3)
            bad["command"] = ["sh", "-c", "echo 'error: browser/e2e broke in src/app.ts' >&2; exit 3"]
            res = _run(repo, [bad, repo.hook("safe"), repo.hook("threshold-output"), repo.hook("a\\b")],
                       [["browser/e2e"], ["safe", "threshold-output", "a\\b"]])
            errors = "\n".join(res["public_errors"])
            self.assertIn(f"Hook(s) not run after the failed batch: 'safe', '{R}', '{R}'", errors)
            self.assertIn(f"Required hook '{R}' failed", errors)
            self.assertIn(f"Required hook '{R}' exited 3: error: {R} broke in src/app.ts", errors)
            self.assertEqual(res["hook_results"][0]["output_excerpt"], f"error: {R} broke in src/app.ts")
            for leaked in ("browser/e2e", "threshold", "a\\"):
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
            trail.log_decision("mechanical_verify", workstream="t1", repo_slug="acme-sample", phase="verify", why="x",
                               evidence={**_receipt(), **fields}, result="fail")
            gate, = trail.mechanical_verify_from_trail(["t1"])["t1"]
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
