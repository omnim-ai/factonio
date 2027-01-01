"""Owner answers on the ledger and their exact coverage at the Merge Gate."""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from unittest import mock
from typing import Any

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_trail import _no_worker_env
from tests._review import pending as offered, answer

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))


_HEAD = "a" * 40

from factonio import ledger  # noqa: E402
from factonio.ledger.questions import Conflict  # noqa: E402
from factonio.ledger.reviews import accepted, review_acceptance_id, review_rows  # noqa: E402
from factonio.foundation.vocabulary import StateUnknown  # noqa: E402


def _accept(asked: Any) -> dict[str, Any]:
    with mock.patch("factonio.orchestrator.review_questions.live_repair_head", return_value=_HEAD):
        receipt = answer(asked)
    return next(row for row in accepted(ledger.read(asked.stream)).values() if row["id"] == receipt["decision_id"])


_PR_REPO, _PR = "acme/sample", 21


class TestOptionalTrailReaders(unittest.TestCase):
    """Absent and unreadable ledgers have different meanings."""

    def test_publications_distinguish_absent_and_corrupt_ledger(self):
        from factonio import ledger
        from factonio.ledger.publications import publications
        with isolated_hermes_home(fresh=True):
            self.assertEqual(publications(), [])
            path = ledger.ledger_path()
            self.assertFalse(path.exists())
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"corrupt" * 1024)
            with self.assertRaises(ledger.LedgerUnavailable):
                publications()

    def test_an_absent_store_reads_empty_and_is_never_created(self):
        with isolated_hermes_home(fresh=True):
            for specialists in (True, False):
                self.assertEqual(review_rows(specialists=specialists), [])
                self.assertFalse(ledger.ledger_path().exists())
            ledger.append("ws", lambda _: [])
            self.assertEqual(review_rows(specialists=False), [])

    def test_an_unreadable_store_is_unknown_and_its_connection_closed(self):
        from factonio.ledger import store

        with isolated_hermes_home(stores=True):
            ledger.append("ws", lambda _: [])
            real = store._connect
            for failure in (sqlite3.OperationalError("unable to open"), PermissionError("denied")):
                with mock.patch.object(store, "_connect", side_effect=failure), self.assertRaises(ledger.LedgerUnavailable):
                    review_rows(specialists=False)
            opened = []

            def tracked(*a: Any, **kw: Any) -> Any:
                opened.append(real(*a, **kw))
                return opened[-1]

            with mock.patch.object(store, "_connect", tracked), mock.patch.object(store, "_schema", side_effect=sqlite3.DatabaseError()), \
                    self.assertRaises(ledger.LedgerUnavailable):
                review_rows(specialists=False)
            self.assertTrue(opened)
            for conn in opened:
                with self.assertRaises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")
        for shape in ("directory", "corrupt"):
            with self.subTest(shape=shape), isolated_hermes_home(fresh=True):
                path = ledger.ledger_path()
                path.parent.mkdir(parents=True, exist_ok=True)
                path.mkdir() if shape == "directory" else path.write_bytes(b"corrupt" * 1024)
                with self.assertRaises(ledger.LedgerUnavailable):
                    review_rows(specialists=True)

    def test_successful_rows_keep_their_shape_and_order(self):
        from factonio import trail
        from tests._publication import publication
        from factonio.ledger.publications import publications

        with isolated_hermes_home():
            ev = {"repo": "acme/sample", "change_id": 7}
            first = publication(workstream="ws-1", evidence=ev)
            failed = publication(workstream="ws-2", evidence=ev, result="error")
            trail.log_decision("publish_pr", why="not a receipt", evidence=ev, result="published")
            damaged = publication(evidence=[7])
            duplicate = publication(workstream="ws-1", evidence=ev)
            trail.log_decision("note", why="not a publication", evidence=ev)
            expected = [(duplicate, True), (damaged, False), (failed, True), (first, True)]
            self.assertEqual([(r["id"], r["workstream"], r["evidence_readable"]) for r in publications()],
                             [(r["id"], r["workstream"], ok) for r, ok in expected])
            self.assertEqual(publications()[1]["evidence"], {"value": [7]})


class _FakeForge:
    """One live PR #21 or a forge failure."""

    def __init__(self, state: str = "open", head: str = _HEAD, error: bool = False) -> None:
        self.state, self.head, self.error, self.calls = state, head, error, 0

    def __call__(self, entry: Any) -> "_FakeForge":
        return self

    def inspect_change(self, repo: Any, change_id: Any, **kw: Any) -> Any:
        from factonio.foundation.ports import ChangeState, ForgeError

        self.calls += 1
        if self.error:
            raise ForgeError("gh: connection refused")
        return ChangeState(forge="github", change_id=change_id, state=self.state, head_sha=self.head,
                           head_branch="feat/a", base_branch="main", url=f"https://github.com/{_PR_REPO}/pull/{_PR}")


class TestCountersignLandFlow(unittest.TestCase):
    """Only a matching owner decision clears a review for landing."""

    def setUp(self) -> None:
        import contextlib

        from tests.test_merge_method_and_ask_defaults import _register

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())
        stack.enter_context(_no_worker_env())
        _register(self.home, checkout=False)

    def _round(self, code: str = "pass", behavior: str = "reject", head: str = _HEAD) -> tuple[str, str]:
        from tests._repo_fixtures import _complete
        from tests.test_merge_method_and_ask_defaults import _verify_card
        from tests._repo_fixtures import seed_review

        ids = _verify_card("code"), _verify_card("behavior")
        seed_review("t-m", {"code": ids[0], "behavior": ids[1]}, repository=_PR_REPO, change=_PR, head=head,
                    verdicts={"code": code, "behavior": behavior})
        _complete(ids[0], code)
        _complete(ids[1], behavior)
        return ids

    def _accept_cards(self, cards: list[str]) -> dict[str, Any]:
        [asked] = offered("t-m")
        self.assertEqual(asked.data["facts"]["review"]["verify_card_ids"], sorted(cards))
        return _accept(asked)

    def _land(self, gh: Any = None, **kw: Any) -> dict[str, Any]:
        from unittest import mock

        from factonio.repos import land_change
        from tests.test_merge_method_and_ask_defaults import FakeGh

        with mock.patch("factonio.repos._run_gh", gh or FakeGh()):
            return land_change(_PR_REPO, _PR, expected_head_sha=_HEAD, workstream="t-m", **kw)

    @staticmethod
    def _rows(decision: str) -> list[dict[str, Any]]:
        from tests._repo_fixtures import _trail_rows

        return _trail_rows(decision)

    def test_covers_only_an_active_owner_row_pinned_to_the_exact_failing_set(self):
        from dataclasses import replace

        cards = self._round(code="inconclusive")
        row = self._accept_cards(list(cards))
        events = ledger.read("t-m")
        [made] = [e for e in events if e.id == row["id"]]
        self.assertEqual(list(accepted(events).values()), [row])
        for change in (dict(actor="worker"), dict(actor="system"), dict(actor="orchestrator"),
                       *(dict(data={**made.data, **d}) for d in (dict(note=" "), dict(option="leave_review"),
                                                                 dict(digest="0" * 64), dict(kind="publish_change")))):
            self.assertFalse(accepted([replace(e, **change) if e == made else e for e in events]))
        self.assertEqual(row["evidence"]["verdicts"], dict(zip(cards, ("inconclusive", "reject"), strict=True)))

    def test_covers_identically_before_and_after_public_governing_projection(self):
        from factonio.metrics.workstream_summary.governing import public_governing_row

        _, card = self._round()
        receipt = self._accept_cards([card])
        [raw] = review_rows(specialists=False)
        public = public_governing_row(raw)
        for projected in (raw, public):
            self.assertEqual((projected["id"], projected["actor"], projected["why"], projected["is_superseded"]),
                             (receipt["id"], "owner", receipt["why"], False))
            for k, v in dict(repo=_PR_REPO, change_id=_PR, head_sha=_HEAD, verify_card_ids=[card]).items():
                self.assertEqual(projected["evidence"][k], v)
        self.assertIsNone(review_acceptance_id([public], receipt["evidence"]), "display fields alone never authorize")

    def test_find_is_read_only_target_filtered_and_fails_closed(self):
        _, card = self._round()
        row = self._accept_cards([card])
        before = ledger.read("t-m")
        self.assertEqual(review_rows(specialists=False, streams=["other"]), [])
        self.assertEqual(review_rows(specialists=True, streams=["t-m"]), [])
        [found] = review_rows(specialists=False, streams=["t-m"])
        self.assertEqual(found["id"], row["id"])
        with mock.patch("factonio.ledger.reviews.histories", side_effect=ledger.LedgerUnavailable("offline")), \
                self.assertRaises(ledger.LedgerUnavailable):
            review_rows(specialists=False)
        self.assertEqual(ledger.read("t-m"), before)

    def test_public_surfaces_never_log_or_supersede_a_countersign(self):
        from factonio import trail

        self._round()
        [asked] = offered("t-m")
        trail.log_decision("note", workstream="t-m", why="Accept", evidence=asked.data["facts"]["review"])
        self.assertFalse(self._land()["merged"])
        row = _accept(asked)
        with self.assertRaises(ValueError):
            trail.log_decision("note", workstream="t-m", why="Cancel", supersedes_id=row["id"])
        self.assertEqual(self._rows("review_rejected"), [])
        self.assertEqual(self._land()["countersign_decision_id"], row["id"])

    def test_land_accepts_only_a_countersign_of_the_exact_failing_set(self):
        code, behavior = self._round()
        self.assertIn(f"Verify card {behavior} is done with verdict reject", self._land()["error"])
        [asked] = offered("t-m")
        ev = asked.data["facts"]["review"]
        self.assertEqual((ev["verify_card_ids"], ev["panel_id"]), ([behavior], None))
        with mock.patch("factonio.orchestrator.review_questions.live_repair_head", side_effect=OSError()), self.assertRaises(StateUnknown):
            answer(asked)
        self.assertEqual(offered("t-m"), [asked])
        self.assertEqual(review_rows(specialists=False), [])
        row = _accept(asked)
        self.assertEqual((row["actor"], row["result"], row["workstream"], self._rows("land_change")[0]["result"]),
                         ("owner", "accepted", "t-m", "refused"))
        self.assertEqual(row["evidence"]["verdicts"], {behavior: "reject"})
        for wrong in (dict(verify_card_ids=[code]), dict(verify_card_ids=[code, behavior]), dict(panel_id="vp_abc123"),
                      dict(head_sha="b" * 40), dict(base_branch="release"), dict(round_id="d_different")):
            self.assertIsNone(review_acceptance_id([row], {**ev, **wrong}))
        self.assertEqual(answer(asked), {"replayed": True, "decision_id": row["id"], "workstream": "t-m"})
        self.assertEqual(len(review_rows(specialists=False)), 1)
        landed = self._land()
        self.assertEqual((landed["merged"], landed["countersign_decision_id"]), (True, row["id"]), landed)
        ev = self._rows("land_change")[0]["evidence"]
        self.assertEqual((ev["countersigned"], ev["countersign_decision_id"], "reconciled" in ev), (True, row["id"], False))

    def test_a_countersign_never_covers_another_round_state_or_forge_gate(self):
        from unittest import mock

        from tests._repo_fixtures import _complete
        from tests.test_merge_method_and_ask_defaults import FakeGh, _pr_node, _verify_card

        _code, behavior = self._round()
        row = self._accept_cards([behavior])

        class RedCi(FakeGh):
            def __call__(self, args: list[str], **kw: Any) -> Any:
                if args[:2] == ["api", "graphql"]:
                    node = _pr_node()
                    node["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["state"] = "FAILURE"
                    node["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"]["nodes"][0][
                        "conclusion"] = "FAILURE"
                    import subprocess
                    out = {"data": {"repository": {"pullRequest": node, "defaultBranchRef": {"name": "main"}}}}
                    return subprocess.CompletedProcess(["gh", *args], 0, json.dumps(out), "")
                return super().__call__(args, **kw)

        red = self._land(RedCi())
        self.assertEqual((red["merged"], red.get("check")), (False, None), red)
        self.assertIn("merge gate", red["error"].lower())
        with mock.patch("factonio.repos.publish_verify.read", side_effect=ledger.LedgerUnavailable("offline")):
            lost = self._land()
            self.assertEqual((lost["refused"], lost["merged"], lost["recorded"]), (True, False, False))
            self.assertIn("offline", lost["error"])
        from tests._repo_fixtures import seed_review, seed_check
        pending = _verify_card("code")
        seed_review("t-m", {"code": pending, "behavior": _verify_card("behavior")}, repository=_PR_REPO,
                    change=_PR, head=_HEAD, verdicts={"behavior": "pass"})
        self.assertIn(f"missing a done explicit pass for {pending}", self._land()["error"])
        seed_check("t-m", pending, "pass")
        _complete(pending, "pass")
        retry = self._round(code="pass", behavior="reject")
        self.assertIn(f"Verify card {retry[1]} is done with verdict reject", self._land()["error"], "a later Retry")
        self.assertEqual({r["result"] for r in self._rows("land_change")}, {"refused"})
        self.assertFalse(self._rows("land_change")[0]["evidence"].get("countersigned"))
        self.assertEqual(self._accept_cards([retry[1]])["evidence"]["verify_card_ids"],
                         [retry[1]])
        self.assertNotEqual(row["id"], self._land()["countersign_decision_id"])

    def test_missing_cards_unknown_verdicts_and_other_heads_are_never_countersignable(self):
        from tests._repo_fixtures import _complete, seed_review
        from tests.test_merge_method_and_ask_defaults import _verify_card

        no_verdict = _verify_card("behavior")
        _complete(no_verdict, None)
        for behavior in ("t_gone", no_verdict):  # a missing card, or a done card without an explicit verdict
            code = _verify_card("code")
            _complete(code, "reject")
            seed_review("t-m", {"code": code, "behavior": behavior}, repository=_PR_REPO, head=_HEAD, change=_PR,
                        verdicts={"code": "reject"})
            with self.subTest(behavior=behavior):
                self.assertEqual(offered("t-m"), [])
        self._round(head="b" * 40)
        [asked] = offered("t-m")
        with self.assertRaises(Conflict):
            _accept(asked)
        self.assertEqual(review_rows(specialists=False), [])

    def test_acceptance_is_exactly_coverage_of_the_failing_set_at_the_bound_head(self):
        from factonio.repos.publish_verify import review_evidence
        from factonio.verification.land_gate import VerifyOutcome

        sets = ((["t_a"], None), (["t_a", "t_b"], None), (["t_b"], None), ([], "vp_1"))
        for cards, panel in sets:
            outcome = VerifyOutcome("rejected", verdicts={c: "reject" for c in cards}, panel_id=panel,
                                    panel_consensus="reject" if panel else None, round_head_sha=_HEAD,
                                    round_id="d_round", workstreams=("t-m",))
            ev = review_evidence(outcome, _PR_REPO, _HEAD, "main")
            assert ev
            for ids, pid in (*sets, (["t_c"], None), ([], "vp_2")):
                for head in (None, _HEAD, "b" * 40):
                    row = {"id": "e_1", "evidence": dict(ev, head_sha=head, panel_id=pid, verify_card_ids=ids)}
                    self.assertEqual(review_acceptance_id([row], ev) is not None, (ids, pid, head) == (cards, panel, _HEAD))
            self.assertIsNone(review_evidence(outcome, _PR_REPO, "c" * 40, "main"), "not even a rebase transfers acceptance")
        for outcome in (VerifyOutcome(None, verdicts={"t_a": "reject"}), VerifyOutcome("pending"), VerifyOutcome("unreadable")):
            self.assertIsNone(review_evidence(outcome, _PR_REPO, _HEAD, "main"))

    def test_idempotency_keys_replay_conflict_or_find_the_existing_countersign(self):
        self._round()
        [asked] = offered("t-m")
        row = _accept(asked)
        self.assertEqual(answer(asked)["decision_id"], row["id"])
        for option in ("accept_review", "leave_review"):
            with self.assertRaises(Conflict):
                answer(asked, option, "different terms")
        self.assertEqual(len(review_rows(specialists=False)), 1)
        self.assertEqual(self._rows("land_change"), [])

    def test_revoke_restores_the_refusal_and_is_owner_only(self):
        _, card = self._round()
        row = self._accept_cards([card])
        [undo] = offered("t-m")
        self.assertEqual(undo.cause, row["id"])
        with self.assertRaises(PermissionError):
            answer(undo, "take_back", worker=True)
        with mock.patch("factonio.orchestrator.review_questions.live_repair_head", return_value=_HEAD):
            answer(undo, "take_back")
        self.assertEqual(review_rows(specialists=False), [])
        self.assertIn(card, self._land()["error"])

    def test_concurrent_distinct_key_revocations_write_one_revocation(self):
        from concurrent.futures import ThreadPoolExecutor
        self._round()
        [asked] = offered("t-m")
        with mock.patch("factonio.orchestrator.review_questions.live_repair_head", return_value=_HEAD), ThreadPoolExecutor(2) as pool:
            for q, option in ((asked, "accept_review"), (None, "take_back")):
                if q is None:
                    [q] = offered("t-m")
                futures = [pool.submit(answer, q, option) for _ in range(2)]
                receipts = [f.result() for f in futures]
                self.assertEqual(len({r["decision_id"] for r in receipts}), 1)
                self.assertCountEqual([r["replayed"] for r in receipts], [False, True])
        self.assertEqual([e.data["option"] for e in ledger.read("t-m") if e.type == "decision.made"], ["accept_review", "take_back"])

    @staticmethod
    def _receipt_row(*, failing: bool = False, workstream: str = "t-m", repo_slug: str = "acme-sample",
                     extra: Any = None, **over: Any) -> dict[str, Any]:
        """One logged ``mechanical_verify`` receipt for PR #21 at ``_HEAD`` (``failing``: its required hooks failed)."""
        from tests._mechanical_verify import MECHANICAL_CHECKS, _receipt

        checks = {**MECHANICAL_CHECKS, "status": "fail", "ok": False, "hooks_ok": False} if failing else MECHANICAL_CHECKS
        receipt = {**_receipt(**{"pr_number": _PR, "mechanical_checks": checks, "scenarios": [], **over}), **(extra or {})}
        from tests._repo_fixtures import seed_checks
        return seed_checks(workstream, receipt, repo_slug=repo_slug)

    def test_a_failed_latest_mechanical_verification_overrides_an_earlier_countersign(self):
        from unittest import mock

        from factonio import ledger
        variants = {
            "failed rerun": lambda: self._receipt_row(failing=True),
            "other workstream": lambda: self._receipt_row(failing=True, workstream="t-other"),
            "other unit": lambda: self._receipt_row(failing=True, extra={"unit": "u-1"}),
            "mismatched base": lambda: self._receipt_row(base_branch="release"),
            "malformed": lambda: self._receipt_row(extra={"schema_version": 99}),
            "contradictory status": lambda: self._receipt_row(extra={"ok": False}),
        }
        for name, fail in variants.items():
            with self.subTest(variant=name):
                self.setUp()
                _code, behavior = self._round()
                self._receipt_row()
                row = self._accept_cards([behavior])
                fail()
                refused = self._land()
                self.assertEqual((refused["merged"], refused.get("countersign_decision_id")), (False, None), refused)
                self.assertIn("never covers a Mechanical Verification failure", refused["error"])
                self.assertEqual(offered("t-m"), [])
                self.assertEqual([r["id"] for r in review_rows(specialists=False)], [row["id"]])
                self.assertEqual({r["result"] for r in self._rows("land_change")}, {"refused"})
        self.setUp()
        _code, behavior = self._round()
        row = self._accept_cards([behavior])
        with mock.patch("factonio.ledger.checks.all_runs", side_effect=ledger.LedgerUnavailable("unavailable")):
            self.assertIn("could not be read", self._land()["error"], "unreadable receipts fail closed")
        self._receipt_row(failing=True)
        self._receipt_row(base_branch="release", pr_number=_PR + 1)  # another Change's receipt never decides
        self.assertFalse(self._land()["merged"])
        self._receipt_row()
        landed = self._land()
        self.assertEqual((landed["merged"], landed["countersign_decision_id"]), (True, row["id"]),
                         "a newer passing rerun at that head restores the countersign")

    def _refused_both_ways(self, marker: str) -> None:
        """Landing and a fresh countersign both refuse (an earlier countersign, if any, never lands)."""

        refused = self._land()
        self.assertEqual((refused["merged"], refused.get("countersign_decision_id")), (False, None), refused)
        self.assertIn(marker, refused["error"])
        self.assertEqual(offered("t-m"), [])

    def test_a_numbered_mechanical_only_round_needs_a_passing_replacement_mechanical_checks_receipt(self):
        from factonio import ledger
        from tests._repo_fixtures import seed_review
        from tests.test_merge_method_and_ask_defaults import _verify_card

        passing = {"ran": True, "ok": True, "hooks_ok": True}
        refusing: dict[str, dict[str, Any]] = {
            "missing": {}, "null": {"mechanical_checks_receipt": None},
            "failed": {"mechanical_checks_receipt": {**passing, "ok": False, "hooks_ok": False}},
            "malformed": {"mechanical_checks_receipt": "passed"},
            "Behavior Check named": {"mechanical_checks_receipt": passing, "blackbox_card_id": "t_vb"},
            "conflicting Behavior Card": {"mechanical_checks_receipt": passing, "behavior_card_id": "t_vb"},
        }
        for name, receipt in refusing.items():
            with self.subTest(receipt=name):
                with self.assertRaisesRegex(ledger.LedgerUnavailable, "Mechanical Checks do not replace the Behavior Check"):
                    seed_review("t-m", {"code": _verify_card("code")}, repository=_PR_REPO, change=_PR, head=_HEAD,
                                verdicts={"code": "reject"}, **receipt)
                self._refused_both_ways("no review was recorded")
                self.assertEqual(review_rows(specialists=False), [])
        code = _verify_card("code")
        seed_review("t-m", {"code": code}, repository=_PR_REPO, change=_PR, head=_HEAD,
                    verdicts={"code": "reject"}, mechanical_checks_receipt=passing)
        row = self._accept_cards([code])
        self.assertEqual(row["evidence"]["verdicts"], {code: "reject"})
        landed = self._land()
        self.assertEqual((landed["merged"], landed["countersign_decision_id"]), (True, row["id"]), landed)

    @staticmethod
    def _corrupt_row(decision_id: str, evidence_json: Any = "{not json") -> None:
        import sqlite3
        from contextlib import closing

        from factonio.trail.store import resolve_db_path

        # Simulates on-disk corruption: the append-only guard is lifted only around the fixture rewrite.
        with closing(sqlite3.connect(resolve_db_path(None))) as conn, conn:
            guards = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'decisions'"
                                  ).fetchall()
            for name, _ in guards:
                conn.execute(f'DROP TRIGGER "{name}"')
            conn.execute("UPDATE decisions SET evidence_json = ? WHERE id = ?", (evidence_json, decision_id))
            for _, sql in guards:
                conn.execute(sql)

    @staticmethod
    def _corrupt(decision_id: str, evidence_json: Any = "{not json") -> None:
        import sqlite3
        from contextlib import closing

        from factonio.ledger import ledger_path

        # Simulate damaged storage without changing the schema seen by the reader.
        with closing(sqlite3.connect(ledger_path())) as conn, conn:
            guard = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'no_update'").fetchone()[0]
            conn.execute("DROP TRIGGER no_update")
            assert conn.execute("UPDATE events SET data = ? WHERE id = ?", (evidence_json, decision_id)).rowcount == 1
            conn.execute(guard)

    def _unreadable_checks(self, *, malformed: bool) -> None:
        from factonio.foundation.vocabulary import StateUnknown

        refused = self._land()
        self.assertEqual((refused["merged"], refused.get("countersign_decision_id")), (False, None), refused)
        if malformed:
            self.assertIn("Mechanical Verification", refused["error"])
            self.assertEqual({r["result"] for r in self._rows("land_change")}, {"refused"})
        else:
            # Corrupt JSON prevents appending even the refused landing in this stream.
            self.assertIn("unreadable event", refused["error"])
            self.assertFalse(refused["recorded"])
        with self.assertRaises(StateUnknown):
            offered("t-m")

    def test_an_unreadable_or_unusable_referenced_mechanical_verify_receipt_fails_closed(self):
        from tests._repo_fixtures import _complete, seed_check, seed_review
        from tests.test_merge_method_and_ask_defaults import _verify_card

        def round_on_round(receipt: str) -> None:
            ids = _verify_card("code"), _verify_card("behavior")
            seed_review("t-m", {"code": ids[0], "behavior": ids[1]}, repository=_PR_REPO, change=_PR, head=_HEAD,
                        verdicts={"code": "pass", "behavior": "reject"}, mechanical_verify_decision_id=receipt)
            _complete(ids[0], "pass")
            _complete(ids[1], "reject")
            self.cards = [ids[1]]

        def round_on_card(receipt: str) -> None:
            ids = _verify_card("code"), _verify_card("behavior")
            seed_review("t-m", {"code": ids[0], "behavior": ids[1]}, repository=_PR_REPO, change=_PR, head=_HEAD,
                        verdicts={"behavior": "reject"})
            seed_check("t-m", ids[0], "pass", mechanical_verify_receipt=receipt)
            _complete(ids[0], "pass", mechanical_verify_receipt=receipt)
            _complete(ids[1], "reject")
            self.cards = [ids[1]]

        def other_head() -> str:
            return str(self._receipt_row(head_sha="b" * 40)["id"])

        faults: dict[str, Any] = {
            "invalid JSON": lambda rid: self._corrupt(rid),
            "non-object JSON": lambda rid: self._corrupt(rid, "[1, 2]"),
            "empty evidence": lambda rid: self._corrupt(rid, ""),
            "missing receipt": lambda rid: self._corrupt(rid, '{"kind":"checks"}'),
        }
        for seed in (round_on_round, round_on_card):
            for name, fault in faults.items():
                for prior in (False, True):
                    with self.subTest(reference=seed.__name__, fault=name, prior_countersign=prior):
                        self.setUp()
                        rid = str(self._receipt_row()["id"])
                        seed(rid)
                        if prior:
                            self._accept_cards(self.cards)
                        fault(rid)
                        self._unreadable_checks(malformed=name == "missing receipt")
        def other_unit() -> str:
            return str(self._receipt_row(extra={"unit": "another"})["id"])

        for name, ref in (("missing", lambda: "d_missing"), ("another head", other_head), ("another Unit", other_unit)):
            with self.subTest(reference=name):
                self.setUp()
                round_on_round(ref())
                self._refused_both_ways("Mechanical Verification")
        with self.subTest(unreferenced="corrupt receipt of the workstream"):
            self.setUp()
            round_on_round(str(self._receipt_row()["id"]))
            self._accept_cards(self.cards)
            self._corrupt(str(self._receipt_row(workstream="t-m", pr_number=_PR + 1)["id"]))
            self._unreadable_checks(malformed=False)
        with self.subTest(control="referenced passing receipt"):
            self.setUp()
            round_on_card(str(self._receipt_row()["id"]))
            row = self._accept_cards(self.cards)
            landed = self._land()
            self.assertEqual((landed["merged"], landed["countersign_decision_id"]), (True, row["id"]), landed)

    def test_a_rejecting_panel_is_countersigned_by_its_panel_id(self):
        from tests._repo_fixtures import seed_panel
        from tests.test_merge_method_and_ask_defaults import _verify_card

        codes = {vendor: _verify_card("code") for vendor in ("openai", "google")}
        behavior = _verify_card("behavior")
        seed_panel("t-m", codes, behavior, repository=_PR_REPO, change=_PR, head=_HEAD, panel_id="vp_rej001",
                   verdicts={codes["openai"]: "reject", codes["google"]: "pass", behavior: "pass"})
        [asked] = offered("t-m")
        row = _accept(asked)
        ev = row["evidence"]
        self.assertEqual((ev["verify_card_ids"], ev["panel_id"]), ([], "vp_rej001"))
        self.assertEqual((ev["consensus"], row["card_id"]), ("reject", codes["openai"]))
        self.assertTrue(self._land()["merged"])


class TestLocalBranchCountersign(unittest.TestCase):
    def setUp(self) -> None:
        import contextlib

        from factonio.repos import add_repo
        from tests._repo_fixtures import _commit, _git, _git_env
        from tests.test_local_and_ghes_repos import _local_git

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        home = stack.enter_context(isolated_hermes_home(stores=True))
        stack.enter_context(_no_worker_env())
        self.repo = _local_git(home, branch="main")
        with _git_env():
            _git(self.repo, "checkout", "-q", "-b", "feat/x")
            self.sha = _commit(self.repo, {"x.txt": "x\n"}, "feat")
            _git(self.repo, "checkout", "-q", "main")
        add_repo("local/app", local_path=str(self.repo))

    def _land(self) -> dict[str, Any]:
        from factonio.repos import land_change
        from tests._repo_fixtures import _git_env

        with _git_env():
            return land_change("local-app", "feat/x", expected_head_sha=self.sha, delete_branch=False)

    def _accept_cards(self, cards: list[str]) -> dict[str, Any]:
        [asked] = offered("t-pub")
        terms = asked.data["facts"]["review"]
        self.assertEqual((terms["verify_card_ids"], terms["panel_id"], terms["head_sha"]), (cards, None, self.sha))
        return _accept(asked)

    def _rejected_pair(self) -> list[str]:
        from tests._repo_fixtures import seed_local_verification
        return sorted(seed_local_verification("local/app", "feat/x", self.sha, "main", verdict="reject"))

    def _main(self) -> str:
        from tests._repo_fixtures import _git

        return _git(self.repo, "rev-parse", "main").strip()

    def _receipt_row(self, *, failing: bool = False) -> None:
        from tests._mechanical_verify import _ci

        TestCountersignLandFlow._receipt_row(
            failing=failing, workstream="t-pub", repo_slug="local-app", target_mode="local", pr_number=None,
            branch="feat/x", repo="local/app", head_sha=self.sha, base_ref="refs/heads/main", ci_gate=_ci(mode="local"))

    def test_a_rejected_local_branch_lands_once_countersigned_at_its_exact_head(self):
        cards = self._rejected_pair()
        self.assertRegex(self._land()["error"], rf"Verify card ({'|'.join(cards)}) is done with verdict reject")
        row = self._accept_cards(cards)
        self.assertIsNone(review_acceptance_id([row], dict(row["evidence"], verify_card_ids=cards[:1])))
        self.assertEqual((row["change_id"], row["workstream"]), ("feat/x", "t-pub"))
        landed = self._land()
        self.assertEqual((landed["merged"], landed["workstream"], landed["countersign_decision_id"]),
                         (True, "t-pub", row["id"]), landed)
        self.assertEqual(offered("t-pub"), [])

    def test_a_failed_latest_local_mechanical_verification_overrides_an_earlier_countersign(self):
        cards = self._rejected_pair()
        self._receipt_row()
        row = self._accept_cards(cards)
        self._receipt_row(failing=True)
        main = self._main()
        refused = self._land()
        self.assertEqual((refused["merged"], refused.get("countersign_decision_id")), (False, None), refused)
        self.assertIn("never covers a Mechanical Verification failure", refused["error"])
        self.assertEqual(self._main(), main, "the base branch never moves")
        self.assertEqual(offered("t-pub"), [])
        self._receipt_row()
        landed = self._land()
        self.assertEqual((landed["countersign_decision_id"], self._main()), (row["id"], landed["landed_sha"]), landed)

    def _code_card(self) -> str:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from tests._repo_fixtures import _complete

        body = f"- Repository: `local/app`\n- Local branch target: `feat/x` (base=`main`, head=`{self.sha}`)\n"
        with connect_closing() as conn:
            card = kb.create_task(conn, title="[verify:code] local/app@feat/x", body=body, assignee="factonio",
                                  tenant="t-pub", skills=["factonio:verify-code"])
        _complete(card, "reject")
        return card

    def _mechanical_only_row(self, code: str, receipt: Any, **target: Any) -> None:
        from tests._repo_fixtures import seed_review

        seed_review("t-pub", {"code": code}, repository="local/app", branch="feat/x", head=target.pop("head", self.sha),
                    mechanical_checks_receipt=receipt, verdicts={"code": "reject"}, **target)

    def test_a_rejected_mechanical_only_round_is_countersignable_only_with_passing_mechanical_checks(self):

        from factonio.ledger import LedgerUnavailable

        passing = {"ran": True, "ok": True, "hooks_ok": True}
        for receipt, fields in ((None, {}), ({**passing, "ok": False, "hooks_ok": False}, {}),
                                (passing, {"behavior_card_id": "t_vb"}), (passing, {"blackbox_card_id": "t_vb"})):
            with self.subTest(receipt=receipt, fields=fields):
                with self.assertRaisesRegex(LedgerUnavailable, "Mechanical Checks"):
                    self._mechanical_only_row(self._code_card(), receipt, **fields)
                self.assertEqual(offered("t-pub"), [])
                self.assertIn("No local verification", self._land()["error"])
        for target in ({"base": "release"}, {"head": "b" * 40}):
            with self.subTest(target=target):
                self._mechanical_only_row(self._code_card(), passing, **target)
                refused = self._land()
                self.assertFalse(refused["merged"], refused)
                self.assertIn(next(iter(target)), refused["error"].lower())
        # The positive control has no earlier rejection for the same commit on a conflicting base.
        self.setUp()
        code = self._code_card()
        self._mechanical_only_row(code, passing)
        row = self._accept_cards([code])
        self.assertEqual((row["evidence"]["verify_card_ids"], row["evidence"]["verdicts"]), ([code], {code: "reject"}))
        landed = self._land()
        self.assertEqual((landed["merged"], landed["countersign_decision_id"], self._main()),
                         (True, row["id"], landed["landed_sha"]), landed)


class _SpecialistFixture(unittest.TestCase):
    """A registered ``acme/sample`` with one required (``sdk``) and one advisory (``maint``) reviewer."""

    def setUp(self) -> None:
        from tests import test_merge_method_and_ask_defaults as ask_suite
        from tests._repo_fixtures import _set_repo_field
        from tests.test_land_gate_wiring import POLICY

        ask_suite.TestMergePrMethod.setup_repo(self)  # type: ignore[arg-type]  # shared fixture setUp
        _set_repo_field("acme-sample", specialist_reviewers=POLICY)

    @staticmethod
    def _rejected(**kw: Any) -> tuple[dict[str, str], str]:
        from factonio import trail
        from tests.test_land_gate_wiring import POLICY, _finish, _round

        cards = _round(POLICY, builtins={"code": "pass", "behavior": "pass"}, reviewed_base_branch="main", **kw)
        _finish(cards["sdk"], "reject", "sdk", kw.get("head", _HEAD), findings=["removed Client.close"])
        return cards, str(trail.query_decisions(limit=1)[0]["id"])

    def _sign(self, stream: str = "t-sp") -> dict[str, Any]:
        [asked] = offered(stream, "specialist")
        return _accept(asked)


class TestSpecialistCountersignFlow(_SpecialistFixture):
    def test_cli_records_refuses_and_revokes(self):
        from tests._promise_world import _in_terminal

        cards, _ = self._rejected()
        [asked] = offered("t-sp", "specialist")
        base = ("decide", asked.id, "--option", "accept_review")
        sign = (*base, "--note", "Sdk migration documented.")
        with mock.patch("factonio.orchestrator.review_questions.live_repair_head", return_value=_HEAD):
            for refused in (_in_terminal(base), _in_terminal(sign, typed="wrong"), _in_terminal(sign, HERMES_EXEC_ASK="1")):
                self.assertNotEqual(refused[0], 0, refused)
                self.assertEqual(review_rows(specialists=True), [])
            code, out, screen = _in_terminal(sign)
            self.assertEqual(code, 0, (out, screen))
            self.assertIn("removed Client.close", screen)
            [row] = review_rows(specialists=True)
            self.assertEqual((row["actor"], row["why"], row["evidence"]["reviewers"][0]["card_id"]),
                             ("owner", "Sdk migration documented.", cards["sdk"]))
            [undo] = offered("t-sp", "specialist")
            revoke = ("decide", undo.id, "--option", "take_back")
            self.assertNotEqual(_in_terminal(revoke)[0], 0)
            self.assertEqual(review_rows(specialists=True), [row])
            self.assertEqual(_in_terminal((*revoke, "--note", "Client still needs fixing."))[0], 0)
            self.assertEqual(review_rows(specialists=True), [])

    def test_covers_only_an_active_owner_row_of_the_exact_tuple(self):
        _, round_id = self._rejected()
        row = self._sign()
        terms = row["evidence"]
        self.assertEqual(terms["round_id"], round_id)
        self.assertEqual(review_acceptance_id([row], terms), row["id"])
        [sdk] = terms["reviewers"]
        for field in terms:
            self.assertIsNone(review_acceptance_id([row], {k: v for k, v in terms.items() if k != field}), field)
        for change in (dict(id="other"), dict(card_id="t_other"), dict(verdict="inconclusive"), dict(brief_sha256="0" * 64)):
            self.assertIsNone(review_acceptance_id([row], dict(terms, reviewers=[{**sdk, **change}])))
        for target in (str(_PR), float(_PR), True, _PR + 1):
            self.assertIsNone(review_acceptance_id([row], dict(terms, change_id=target)))
        [undo] = offered("t-sp", "specialist")
        with mock.patch("factonio.orchestrator.review_questions.live_repair_head", return_value=_HEAD):
            answer(undo, "take_back")
        self.assertIsNone(review_acceptance_id(review_rows(specialists=True), terms))

    def test_only_the_exact_completed_failing_set_is_countersigned(self):
        from tests.test_land_gate_wiring import POLICY, _finish, _review, _revision, _round

        cards = _round(POLICY, builtins={"code": "pass", "behavior": "pass"}, reviewed_base_branch="main")
        self.assertEqual(offered("t-sp", "specialist"), [])
        _finish(cards["sdk"], "reject", "sdk")
        [asked] = offered("t-sp", "specialist")
        self.assertNotIn("retry_maint", [o["id"] for o in asked.data["options"]])
        with self.assertRaises(ValueError):
            answer(asked, note=" ")
        self.assertEqual(_review({"pr_number": _PR})["state"], "blocked")
        self.assertEqual(review_rows(specialists=True), [])
        row = self._sign()
        for wrong in (dict(reviewers=[]), dict(reviewers=["maint"]), dict(reviewers=["sdk", "maint"]),
                      dict(reviewers="sdk"), dict(reviewers=["sdk", "sdk"]), dict(policy_revision=None),
                      dict(policy_revision="e" * 64), dict(head_sha="b" * 40), dict(base_branch="release")):
            self.assertIsNone(review_acceptance_id([row], {**row["evidence"], **wrong}))
        ev = row["evidence"]
        self.assertEqual((row["actor"], row["result"], ev["change_id"], ev["base_branch"], ev["policy_revision"]),
                         ("owner", "accepted", _PR, "main", _revision(POLICY)))
        self.assertEqual(ev["reviewers"], [{"id": "sdk", "card_id": cards["sdk"], "verdict": "reject",
                                            "brief_sha256": _review({"pr_number": _PR})["reviewers"][0]["brief_sha256"]}])
        review = _review({"pr_number": _PR})
        self.assertEqual((review["state"], review["countersign_id"]), ("countersigned", row["id"]))
        self.assertTrue(answer(asked)["replayed"])
        self.assertEqual(len(review_rows(specialists=True)), 1)

    def test_a_countersign_covers_nothing_else(self):
        from factonio import trail
        from tests.test_land_gate_wiring import POLICY, _finish, _review, _round

        _cards, _rid = self._rejected()
        signed = self._sign()
        self.assertEqual(_review({"pr_number": _PR})["state"], "countersigned")
        for target, head, base in (({"pr_number": _PR}, "b" * 40, "main"), ({"pr_number": _PR}, _HEAD, "release"),
                                   ({"pr_number": 22}, _HEAD, "main")):
            self.assertEqual(_review(target, head=head, base=base)["state"], "blocked", (target, head, base))
        self.assertIsNone(_review({"pr_number": _PR}, head="b" * 40)["countersign_id"])
        fresh = _round(POLICY, builtins={"code": "pass", "behavior": "pass"}, reviewed_base_branch="main")  # a fresh Verify round: same failing reviewer, a new round and Card
        _finish(fresh["sdk"], "reject", "sdk")
        self.assertEqual(_review({"pr_number": _PR})["state"], "blocked")
        trail.log_decision("review_rejected", workstream="t-sp", repo_slug="acme-sample", phase="verify",
                           actor="owner", why="not a ledger decision", result="accepted", evidence=signed["evidence"])
        self.assertEqual(_review({"pr_number": _PR})["state"], "blocked")  # a built-in countersign never covers
        self.assertNotEqual(self._sign()["id"], signed["id"])
        self.assertEqual(_review({"pr_number": _PR})["state"], "countersigned")

    def test_a_branch_countersign_never_transfers_to_the_published_change(self):
        from tests.test_land_gate_wiring import _review
        from tests._publication import publication

        self._rejected(pr=None, branch="feat/a")
        with mock.patch("factonio.orchestrator.review_questions.git_read", return_value=_HEAD):
            row = self._sign()
        self.assertEqual(row["evidence"]["change_id"], "feat/a")
        self.assertEqual(_review({"branch": "feat/a"})["state"], "countersigned")
        publication(workstream="t-sp", repo_slug="acme-sample", phase="publish", why="link", result="published",
                    evidence={"branch": "feat/a", "change_id": _PR, "head_sha": _HEAD, "base_branch": "main"})
        self.assertTrue(_review({"pr_number": _PR})["countersignable"])
        self.assertEqual(_review({"pr_number": _PR})["state"], "blocked")
        self.assertEqual(self._sign()["evidence"]["change_id"], _PR)
        self.assertEqual(_review({"pr_number": _PR})["state"], "countersigned")

    def test_owner_only_before_any_read(self):
        self._rejected()
        [asked] = offered("t-sp", "specialist")
        for option in ("accept_review", "take_back"):
            with mock.patch.object(ledger, "read", side_effect=AssertionError("owner first")), self.assertRaises(PermissionError):
                answer(asked, option, worker=True)

    def test_land_uses_and_records_the_countersign_which_then_cannot_be_revoked(self):
        from unittest import mock

        from factonio.repos import merge_pr
        from tests._repo_fixtures import _complete
        from tests.test_merge_method_and_ask_defaults import FakeGh, _merge_rows, _verify_card
        from tests.test_land_gate_wiring import _review

        code, behavior = _verify_card("code"), _verify_card("behavior")
        _complete(code, "pass")
        _complete(behavior, "pass")
        self._rejected(workstream="t-m", verify_code_task_id=code, verify_behavior_task_id=behavior)
        with mock.patch("factonio.repos._run_gh", FakeGh()):
            refused = merge_pr(_PR_REPO, _PR, expected_head_sha=_HEAD)
        self.assertEqual((refused["merged"], refused["check"]), (False, "specialist_review"), refused)
        row = self._sign("t-m")
        [undo] = offered("t-m", "specialist")
        self.assertEqual(undo.cause, row["id"])
        with mock.patch("factonio.orchestrator.review_questions.live_repair_head", return_value=_HEAD):
            answer(undo, "take_back")
        self.assertEqual(_review({"pr_number": _PR})["state"], "blocked")
        with self.assertRaises(Conflict):
            answer(undo, "take_back", "again")
        row = self._sign("t-m")
        [undo] = offered("t-m", "specialist")
        with mock.patch("factonio.repos._run_gh", FakeGh()):
            landed = merge_pr(_PR_REPO, _PR, expected_head_sha=_HEAD)
        self.assertTrue(landed["merged"], landed)
        evidence = _merge_rows()[-1]["evidence"]
        self.assertEqual((evidence["specialist_review"]["state"], evidence["specialist_countersign_decision_id"]),
                         ("countersigned", row["id"]))
        self.assertNotIn("countersign_decision_id", evidence)  # never a built-in countersign
        with self.assertRaises(Conflict):
            answer(undo, "take_back", "late")

    def test_an_unpublished_branch_is_read_from_the_checkout_and_must_be_unlanded(self):
        from tests._repo_fixtures import _commit, _git, _git_env, _set_repo_field
        from tests.test_land_gate_wiring import _review
        from tests.test_local_and_ghes_repos import _local_git

        self._rejected(pr=None, branch="feat/a")
        with self.assertRaises(StateUnknown):
            offered("t-sp", "specialist")
        repo = _local_git(self.home, name="sample-git", branch="main")  # type: ignore[attr-defined]
        with _git_env():
            _git(repo, "checkout", "-q", "-b", "feat/a")
            sha = _commit(repo, {"sdk.py": "def close(): ...\n"}, "drop close")
            _git(repo, "checkout", "-q", "main")
            _git(repo, "branch", "release")
        _set_repo_field("acme-sample", path=str(repo))
        self._rejected(pr=None, branch="feat/a", head=sha)
        row = self._sign()
        self.assertIsNone(review_acceptance_id([row], dict(row["evidence"], base_branch="release")))
        self.assertEqual((row["evidence"]["change_id"], row["evidence"]["forge"]), ("feat/a", "github"))
        self.assertEqual(_review({"branch": "feat/a"}, head=sha)["state"], "countersigned")
        with _git_env():
            _git(repo, "merge", "-q", "--ff-only", "feat/a")
        self.assertEqual(offered("t-sp", "specialist"), [])
