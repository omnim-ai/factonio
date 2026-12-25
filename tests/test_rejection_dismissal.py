"""Issue #639: the owner's dismissal of one rejected round and its undo, over the pure decision and the public reads.

Worker-safe: no test here submits an owner choice that is accepted. A standing dismissal is historical state seeded
through the Trail writer, exactly as the owner route records it (`tests/test_rejection_dismissal_owner.py` covers that
route); every assertion reads it back over HTTP."""

from __future__ import annotations

import json
import sqlite3
import sys
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests import test_decision_host_page as page_host
from tests import test_rejection_retry_fresh as fresh
from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.projections import inbox, memo, workstreams  # noqa: E402
from factonio.projections import rejection_dismissal as rd  # noqa: E402
from factonio.trail import rejection_dismissals as rows  # noqa: E402

API, WS, HEAD, FIRST = fresh.API, fresh.WS, fresh.HEAD, fresh.FIRST
SECOND = {"openai": ("t_n1c90839", "t_n36ccb23"), "anthropic": ("t_n6f1ca6a", "t_nd1b12a8")}
AT = 1797713173


def items_of(client: Any) -> dict[str, dict[str, Any]]:
    """``{kind: rejection item}`` of a fresh global read; each item's detail serves the same item."""
    memo.clear()
    out = {}
    for item in client.get(f"{API}/v2/inbox").json()["items"]:
        if item["kind"] in rd.COUNTERSIGN_KINDS:
            assert client.get(f"{API}/v2/inbox/{item['id']}").json()["item"] == item, item["id"]
            out[item["kind"]] = item
    return out


def fact_of(item_id: str) -> dict[str, Any]:
    fact = inbox.rejection_of(workstreams.load_scope(None).views, item_id)
    assert fact, item_id
    return dict(fact)


def seed(item: dict[str, Any], **evidence: Any) -> dict[str, Any]:
    """Record ``item``'s served choice as historical Trail state (``evidence`` overrides corrupt it)."""
    fact = fact_of(item["id"])
    row, _ = rows.record(fact["choice"], fact["target"]["workstream"], request={"item": item["id"], "v": fact["version"]},
                         current=lambda: {"repo_slug": fact["target"]["repo"],
                                          "evidence": {**rd.evidence_of(item["id"], fact), **evidence}},
                         idempotency_key=f"seed-{fact['version'][:32]}")
    return row


def rerun(db: Path, card: str) -> None:
    """The next completed run of ``card``, with its previous run's result."""
    with closing(sqlite3.connect(db)) as conn:
        last = conn.execute("SELECT profile, status, started_at + 60, ended_at + 60, outcome, metadata FROM task_runs "
                            "WHERE task_id=? ORDER BY id DESC", (card,)).fetchone()
        conn.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) VALUES "
                     "(?,?,?,?,?,?,?)", (card, *last))
        conn.commit()


def failures_of(item: dict[str, Any]) -> list[str]:
    """The lines under ``Failures:`` in the served terms, which Desktop and the Dashboard review both show as is."""
    lines = item["rejection_choice"]["terms"].split("\n")
    return [line for line in lines[lines.index("Failures:") + 1:] if line.startswith("- ")]


def sign_of(item: dict[str, Any]) -> dict[str, Any]:
    [sign] = [a for a in item["actions"] if a["kind"] == rd.COUNTERSIGN_KINDS[item["kind"]]]
    return dict(sign)


class TestPureDecision(unittest.TestCase):
    def test_only_an_open_countersignable_rejection_offers_a_choice(self) -> None:
        base = {"enabled": True, "lifecycle": "open", "closed": False, "dismissed": False}
        self.assertEqual(rd.choice_of(**base), "dismiss")
        self.assertEqual(rd.choice_of(**{**base, "dismissed": True}), "undo")
        for settled in ({"enabled": False}, {"closed": True}, {"lifecycle": "merged"}, {"lifecycle": "closed"},
                        {"lifecycle": "unknown"}):
            for dismissed in (False, True):
                with self.subTest(settled=settled, dismissed=dismissed):
                    self.assertIsNone(rd.choice_of(**{**base, **settled, "dismissed": dismissed}))

    def _row(self, rid: str, decision: str, before: Optional[str], **over: Any) -> dict[str, Any]:
        evidence = {"schema_version": 1, "surface": "dashboard", "target_sha256": "a" * 64, "predecessor_id": before}
        return {"id": rid, "ts": "2001-01-01T00:00:00+00:00", "actor": "human", "phase": "verify", "decision": decision,
                "evidence": {**evidence, **over.pop("evidence", {})}, **over}

    def _standing(self, *found: dict[str, Any]) -> rd.Standing:
        return rd.standings(found).get("a" * 64, rd.Standing())

    def test_transitions_alternate_and_never_expire(self) -> None:
        one, two, three = (self._row("d_1", "dismiss_rejection", None),
                           self._row("d_2", "undo_rejection_dismissal", "d_1"),
                           self._row("d_3", "dismiss_rejection", "d_2"))
        self.assertEqual(self._standing(one), rd.Standing(one, "d_1", 1))
        self.assertEqual(self._standing(one, two), rd.Standing(None, "d_2", 2))
        self.assertEqual(self._standing(one, two, three), rd.Standing(three, "d_3", 3))

    def test_a_row_this_feature_did_not_write_never_dismisses(self) -> None:
        for name, row in {
                "agent actor": self._row("d_1", "dismiss_rejection", None, actor="worker"),
                "other phase": self._row("d_1", "dismiss_rejection", None, phase="build"),
                "unknown schema": self._row("d_1", "dismiss_rejection", None, evidence={"schema_version": 2}),
                "other surface": self._row("d_1", "dismiss_rejection", None, evidence={"surface": "desktop"}),
                "broken chain": self._row("d_1", "dismiss_rejection", "d_0"),
                "no timestamp": self._row("d_1", "dismiss_rejection", None, ts="soon"),
                "no evidence": {**self._row("d_1", "dismiss_rejection", None), "evidence": None},
                "other target": self._row("d_1", "dismiss_rejection", None, evidence={"target_sha256": "b" * 64}),
        }.items():
            with self.subTest(name):
                self.assertIsNone(self._standing(row).dismissal)


class TestBuiltInRejection(fresh._PanelBoard):
    def setUp(self) -> None:
        super().setUp()
        self.card("t_654ee448", fresh.BUILD, "build", 1797710271, fresh.TARGET)

    def _panel(self) -> dict[str, Any]:
        self.panel("vp_cef2ca580a", AT, FIRST)
        self.gate()
        return items_of(self.client)["review_rejection"]

    def _lane(self) -> tuple[Any, ...]:
        """The rejection's lane, Countersign and choice; the item, Workstream and `/status` counts agree (`read`)."""
        item, count = self.read()
        assert item is not None
        choice = item["rejection_choice"]
        return item["lane"], item["needs_you"], item["sign"]["enabled"], count, choice and choice["action"]["pins"]["choice"]

    def test_a_panel_rejection_serves_its_exact_dashboard_review(self) -> None:
        item = self._panel()
        choice = item["rejection_choice"]
        act = choice["action"]
        self.assertEqual((act["kind"], act["label"], act["confirmation"], act["inputs"], act["accepts_idempotency_key"],
                          act["endpoint"]), ("dismiss_rejection", "Don't accept this round", "confirm", [], True,
                                             f"/v2/inbox/{item['id']}/rejection"))
        self.assertEqual(set(act["pins"]), {"workstream", "choice", "version", "intent"})
        self.assertEqual(choice["review_path"], f"/factonio?rejection={item['id']}&version={act['pins']['version']}")
        for line in ("Repository: omnim-ai-factonio", f"Workstream: {WS}", f"({fresh.UNIT})", "Change: #634",
                     f"Revision: {HEAD}", "Review: AI review panel vp_cef2ca580a · Round 1",
                     f"Code Check (openai) · Rejected · {FIRST['openai'][0]}"):
            self.assertIn(line, choice["terms"])
        self.assertEqual(choice["review"], "AI review panel vp_cef2ca580a · Round 1")
        self.assertCountEqual(item["context"].split("; "),
                              ["Code Check (openai) · Rejected", "Behavior Check (openai) · Rejected"])
        self.assertEqual(item["intervention"]["who_can_act"], "The Repository owner.")  # not only by countersigning
        self.assertIn("does not accept the round, unlock landing or start a Retry", act["consequence_label"])
        self.assertNotIn("dismiss_rejection", [a["kind"] for a in item["actions"]])  # never a generic action
        self.assertEqual(items_of(self.client)["review_rejection"], item)  # stable for unchanged terms

    def test_failures_list_only_the_rejected_and_inconclusive_lanes(self) -> None:
        code, behavior = FIRST["openai"]
        rejected = [f"- Code Check (openai) · Rejected · {code}", f"- Behavior Check (openai) · Rejected · {behavior}"]
        self.assertCountEqual(failures_of(self._panel()), rejected)
        doubted = FIRST["anthropic"][1]  # the other vendor's Code Check still passed
        self.db.execute("UPDATE task_runs SET metadata=? WHERE task_id=?",
                        (json.dumps({**fresh.TARGET, "verdict": "inconclusive"}), doubted))
        self.db.commit()
        self.assertCountEqual(failures_of(items_of(self.client)["review_rejection"]),
                              [*rejected, f"- Behavior Check (anthropic) · Inconclusive · {doubted}"])

    def test_the_countersign_names_the_same_failures_with_each_deciding_runs_findings(self) -> None:
        code, behavior = FIRST["openai"]
        self._panel()
        for card, findings in ((code, [{"rule": "r", "issue": "Links expire early."}]),
                               (behavior, [{"observed": "Invalid link", "expected": "A resend action"}])):
            self.db.execute("UPDATE task_runs SET metadata=? WHERE task_id=?",
                            (json.dumps({**fresh.TARGET, "verdict": "reject", "findings": findings}), card))
        self.db.commit()
        sign = sign_of(items_of(self.client)["review_rejection"])
        covers = sign["consequence_label"].partition(" Covers ")[2]
        self.assertEqual(sign["confirmation"], "hold_or_sha")
        self.assertTrue(covers.startswith("2 failures of AI review panel vp_cef2ca580a · Round 1: (1) "), covers)
        for line in ("Code Check (openai) · Rejected: \u201cLinks expire early.\u201d",
                     "Behavior Check (openai) · Rejected: \u201cObserved: Invalid link. Expected: A resend action.\u201d"):
            self.assertIn(line, covers)
        self.assertNotIn("anthropic", covers)

    def test_a_loosening_word_in_the_unit_title_is_no_audit_finding_but_an_override_key_is(self) -> None:
        from factonio.trail import audit_trail_evidence

        self.db.execute("UPDATE tasks SET title='[build] Guard force merge on land' WHERE id='t_654ee448'")
        self.db.commit()
        quiet = [seed(self._panel())]
        quiet.append(seed(items_of(self.client)["review_rejection"]))
        self.assertEqual([r["decision"] for r in quiet], ["dismiss_rejection", "undo_rejection_dismissal"])
        for row in quiet:
            self.assertIn("Unit: Guard force merge on land", row["evidence"]["terms"])
        loud = seed(items_of(self.client)["review_rejection"], force_merge=True)
        found = {f["decision_id"]: f["tokens"] for f in audit_trail_evidence(workstream=WS)["findings"]
                 if f["kind"] == "gate_loosening"}
        self.assertEqual(found, {loud["id"]: ["force_merge"]})

    def test_dismissed_moves_to_being_handled_and_undo_restores_the_original_prompt(self) -> None:
        item = self._panel()
        self.assertEqual(self._lane(), ("needs_you", True, True, 1, "dismiss"))
        first = seed(item)
        self.assertEqual(self._lane(), ("handled", False, False, 0, "undo"))
        held = items_of(self.client)["review_rejection"]
        self.assertRegex(held["lane_reason"], r"^Dismissed by owner · \d{1,2} \w{3} \d{4}, \d\d:\d\d UTC\.$")
        self.assertEqual((held["sentence"], held["id"]), ("Not accepted. Landing remains blocked.", item["id"]))
        self.assertEqual(held["context"], item["context"])  # what failed stays in view
        self.assertEqual(sign_of(held)["pins"], sign_of(item)["pins"])
        [unit] = self.client.get(f"{API}/v2/workstreams/{WS}").json()["units"]
        self.assertEqual(([a["enabled"] for a in unit["actions"] if a["kind"] == "countersign"], unit["need"]), ([False], None))
        second = seed(held)
        self.assertEqual(second["evidence"]["dismissal_id"], first["id"])
        self.assertEqual(self._lane(), ("needs_you", True, True, 1, "dismiss"))
        again = items_of(self.client)["review_rejection"]
        self.assertEqual((again["actions"], again["sentence"]), (item["actions"], item["sentence"]))
        self.assertNotEqual(again["rejection_choice"], item["rejection_choice"])  # the first confirmation stays dead
        self.assertEqual([(r["decision"], r["actor"]) for r in (first, second)],
                         [("dismiss_rejection", "human"), ("undo_rejection_dismissal", "human")])
        seed(again)
        self.assertEqual(self._lane(), ("handled", False, False, 0, "undo"))

    def test_standard_checks_including_an_inconclusive_one_can_be_dismissed(self) -> None:
        for cid, lane, verdict in (("t_code", "code", "reject"), ("t_behavior", "behavior", "inconclusive")):
            self.card(cid, (f"## Factonio {lane.title()} Check Card\n- Repository: `{fresh.REPO}`\n- Pull Request: "
                            f"`{fresh.REPO}#634`\n- Expected HEAD SHA: `{HEAD}`\n- Workstream: `{WS}`\n"
                            f"- Unit: `{fresh.UNIT}`\n"), f"verify-{lane}", AT, {**fresh.TARGET, "verdict": verdict})
        self.gate()
        item = items_of(self.client)["review_rejection"]
        terms = item["rejection_choice"]["terms"]
        self.assertIn("- Code Check · Rejected · t_code", terms)
        self.assertIn("- Behavior Check · Inconclusive · t_behavior", terms)
        seed(item)
        self.assertEqual(self._lane(), ("handled", False, False, 0, "undo"))

    def test_a_new_panel_or_a_rerun_of_the_same_card_asks_again_on_the_same_head(self) -> None:
        seed(self._panel())
        self.assertEqual(self._lane()[0], "handled")
        cid = FIRST["openai"][0]
        self.db.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) VALUES "
                        "(?,'factonio','completed',?,?,'completed',?)",
                        (cid, AT + 10, AT + 15, json.dumps({**fresh.TARGET, "verdict": "reject"})))
        self.db.commit()
        self.assertEqual(self._lane(), ("needs_you", True, True, 1, "dismiss"))
        seed(items_of(self.client)["review_rejection"])
        self.panel("vp_fresh123", AT + 900, SECOND)
        self.assertEqual(self._lane(), ("needs_you", True, True, 1, "dismiss"))

    def test_a_dismissal_never_hides_a_rejection_whose_deciding_run_is_unknown(self) -> None:
        seed(self._panel())
        self.assertEqual(self._lane()[0], "handled")
        with mock.patch.object(rd, "_run_id", return_value=None):
            self.assertEqual(self._lane(), ("needs_you", True, True, 1, None))
        self.assertEqual(self._lane()[0], "handled")

    def test_a_pending_retry_wins_over_both_choices_and_a_finished_one_retires_the_round(self) -> None:
        for dismissed in (False, True):
            item = self._panel() if not dismissed else items_of(self.client)["review_rejection"]
            if dismissed:
                seed(item)
            self.card(f"t_retry{int(dismissed)}", fresh.BUILD, "build", 1797713610, None)
            for status in ("todo", "ready", "running"):
                self.status(f"t_retry{int(dismissed)}", status)
                with self.subTest(dismissed=dismissed, status=status):
                    self.assertEqual(self._lane(), ("handled", False, False, 0, None))
                    held = items_of(self.client)["review_rejection"]
                    self.assertIn("Retry", held["lane_reason"])
                    self.assertNotIn("Dismissed", held["lane_reason"])
            if not dismissed:
                self.db.execute("DELETE FROM tasks WHERE id='t_retry0'")
                self.db.commit()
        self.status("t_retry1", "done")
        self.assertEqual(items_of(self.client), {})

    def test_a_corrupt_row_or_another_scopes_dismissal_never_hides_this_rejection(self) -> None:
        item = self._panel()
        seed(item, predecessor_id="d_000000000000")
        self.assertEqual(self._lane(), ("needs_you", True, True, 1, "dismiss"))
        fact = fact_of(item["id"])
        target = fact["target"]
        for name, over in {"workstream": {"workstream": "ws-other"}, "unit": {"unit": "pr:x#1"},
                           "stamp": {"unit_stamps": ["other"]}, "repo": {"repo": "other"}, "change": {"change_id": "634"},
                           "head": {"head_sha": "b" * 40}, "kind": {"kind": "specialist_rejection"}}.items():
            self.assertNotEqual(rd.terms_digest({**target, **over}), fact["target_sha256"], name)

    def test_a_closed_or_unconfirmed_change_offers_no_choice(self) -> None:
        from factonio.trail import capture_gate_snapshot

        self.panel("vp_cef2ca580a", AT, FIRST)
        self.assertIsNone(items_of(self.client)["review_rejection"]["rejection_choice"])  # no gate snapshot yet
        self.gate()
        self.assertIsNotNone(items_of(self.client)["review_rejection"]["rejection_choice"])
        capture_gate_snapshot({"ok": True, "repo": fresh.REPO, "head_sha": HEAD, "state": "CLOSED", "base_branch": "main"},
                              repo_slug=fresh.SLUG, forge="github", change_id=634)
        for item in items_of(self.client).values():
            self.assertEqual((item["lane"], item["rejection_choice"]), ("maintenance", None))

    def test_generic_trail_writes_can_neither_make_nor_undo_a_choice(self) -> None:
        from factonio.trail import validate_user_decision

        held = seed(self._panel())
        for name in ("dismiss_rejection", " Undo_Rejection_Dismissal "):
            with self.assertRaises(ValueError):
                validate_user_decision(name)
        for body in ({"kind": "correction", "phase": "verify", "why": "undo it", "confirmed": True,
                      "supersedes_id": held["id"]},
                     {"kind": "override", "decision": "override_dismiss_rejection", "phase": "verify", "why": "x",
                      "confirmed": True, "evidence": {"target_sha256": fact_of(items_of(self.client)[
                          "review_rejection"]["id"])["target_sha256"]}}):
            self.client.post(f"{API}/v2/trail/decisions", json=body)
            self.assertEqual(self._lane(), ("handled", False, False, 0, "undo"))

    def test_worker_and_automated_submissions_are_refused_before_validation_and_write_nothing(self) -> None:
        item = self._panel()
        self.assertIn("rejection_dismissal", self.client.get(f"{API}/status").json()["capabilities"])
        good = {**item["rejection_choice"]["action"]["pins"], "confirmed": True, "idempotency_key": "k-1"}
        trail = Path(self.db.execute("PRAGMA database_list").fetchone()[2]).parent / "plugin-data" / "factonio" / "trail.db"

        def count() -> int:
            with closing(sqlite3.connect(trail)) as conn:
                return int(conn.execute("SELECT count(*) FROM decisions").fetchone()[0])

        before = count()
        for name, target, kw in (("served terms", item["id"], {"json": good}), ("unknown item", "x-1", {"json": good}),
                                 ("malformed body", item["id"], {"content": b"{", "headers": {
                                     "content-type": "application/json"}})):
            with self.subTest(name):  # the test client's own User-Agent marks an automated caller
                res = self.client.post(f"{API}/v2/inbox/{target}/rejection", **kw)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (403, "forbidden"))
        self.assertEqual((count(), items_of(self.client)["review_rejection"]), (before, item))


class TestSpecialistRejection(fresh._SpecialistBoard):
    def setUp(self) -> None:
        super().setUp()
        from tests import test_land_gate_wiring as lg

        self.lg = lg
        self._reject()

    def _reject(self) -> None:
        cards = self.lg._round(self.lg.POLICY)
        self.lg._finish(cards["sdk"], "reject", "sdk", findings=["removed Client.close"])
        self.lg._finish(cards["maint"], "pass", "maint")

    def test_dismissal_leaves_the_gate_blocked_and_a_new_round_asks_again(self) -> None:
        client = self._client()
        item = items_of(client)["specialist_rejection"]
        self.assertIn("Review: Required specialist reviews · Round 1", item["rejection_choice"]["terms"])
        self.assertIn(" · Rejected · ", item["rejection_choice"]["terms"])
        gate = self.lg._review({"pr_number": 21})
        seed(item)
        held = items_of(client)["specialist_rejection"]
        self.assertEqual((held["lane"], held["needs_you"], sign_of(held)["enabled"],
                          held["rejection_choice"]["action"]["kind"]), ("handled", False, False, "undo_rejection_dismissal"))
        self.assertEqual(client.get(f"{API}/status").json()["attention"]["need_you_count"], 0)
        [unit] = client.get(f"{API}/v2/workstreams/{fresh.v2s.WS}").json()["units"]
        self.assertEqual([a["enabled"] for a in unit["specialist_review"]["actions"]], [False])
        self.assertEqual(self.lg._review({"pr_number": 21}), gate)
        self._reject()  # the same reviewer fails again on the same head, in a new round
        new = items_of(client)["specialist_rejection"]
        self.assertEqual((new["lane"], new["id"], sign_of(new)["enabled"]), ("needs_you", item["id"], True))
        self.assertEqual(sign_of(new)["pins"], sign_of(item)["pins"])
        self.assertIn("Round 2", new["rejection_choice"]["terms"])

    def test_a_rerun_of_the_same_reviewer_card_asks_again(self) -> None:
        client = self._client()
        seed(items_of(client)["specialist_rejection"])
        card = fact_of(items_of(client)["specialist_rejection"]["id"])["target"]["round"]["reviewers"][0]["card_id"]
        rerun(self.db, card)
        self.assertEqual(items_of(client)["specialist_rejection"]["lane"], "needs_you")

    def test_a_dismissal_never_hides_a_rejection_whose_deciding_run_is_unknown(self) -> None:
        from factonio.repos import specialist_gate as sg

        client = self._client()
        item = items_of(client)["specialist_rejection"]
        seed(item)
        self.assertEqual(items_of(client)["specialist_rejection"]["lane"], "handled")
        with mock.patch.object(sg, "_deciding_runs", return_value={}):
            lost = items_of(client)["specialist_rejection"]
        self.assertEqual((lost["lane"], lost["needs_you"], sign_of(lost), lost["rejection_choice"]),
                         ("needs_you", True, sign_of(item), None))
        self.assertEqual(items_of(client)["specialist_rejection"]["lane"], "handled")

    def test_a_dismissal_ends_when_a_passing_required_sibling_is_replaced_but_not_an_advisory_one(self) -> None:
        from tests import test_specialist_attempts as attempts
        from tests._repo_fixtures import _set_repo_field

        _set_repo_field("acme-sample", specialist_reviewers=attempts.TWO)
        cards = self.lg._round(attempts.TWO)
        for rid, verdict in (("sdk", "reject"), ("api", "pass"), ("maint", "pass")):
            self.lg._finish(cards[rid], verdict, rid)
        client = self._client()

        def current() -> tuple[dict[str, Any], dict[str, Any]]:
            item = items_of(client)["specialist_rejection"]
            return item, fact_of(item["id"])

        def replace(rid: str) -> None:
            self.lg._finish(attempts.rerun(rid), "pass", rid)

        item, offered = current()
        asked = item["rejection_choice"]["action"]["pins"]
        replace("maint")
        self.assertEqual(current()[1], offered)
        seed(item)
        replace("maint")
        self.assertEqual(current()[0]["lane"], "handled")
        for _ in range(2):  # each required replacement is other evidence, even with the same Verdict
            before = current()[1]
            replace("api")
            item, fact = current()
            self.assertEqual((item["lane"], fact["choice"]), ("needs_you", "dismiss"))
            self.assertFalse(rd.matches(item["id"], fact, asked))
            for key in ("target_sha256", "version"):
                self.assertNotEqual(fact[key], before[key])
            asked = item["rejection_choice"]["action"]["pins"]
            self.assertTrue(rd.matches(item["id"], fact, asked))
            seed(item)
            self.assertEqual(current()[0]["lane"], "handled")

    def test_a_retry_wins_over_a_dismissed_specialist_round(self) -> None:
        client = self._client()
        seed(items_of(client)["specialist_rejection"])
        cid = self.retry()
        held = items_of(client)["specialist_rejection"]
        self.assertEqual((held["lane"], held["rejection_choice"]), ("handled", None))
        self.assertIn("Retry", held["lane_reason"])
        self.status(cid, "done")
        self.assertEqual(items_of(client), {})

    def test_a_rejected_panel_and_specialist_of_one_unit_are_told_apart_in_text(self) -> None:
        from factonio.trail import log_decision

        target = {"repo": self.lg.REPO, "pr_number": 21, "head_sha": self.lg.SHA}
        lanes = (("code", "openai", "t_code1", "reject"), ("code", "anthropic", "t_code2", "pass"),
                 ("behavior", "openai", "t_behavior", "pass"))  # one Code Check per member and one Behavior Check
        rows = [{"vendor": vendor, **{f"verify_{role}_task_id": cid if role == lane else None for role in ("code", "behavior")},
                 **{f"{role}_model": "demo/model" if role == lane else None for role in ("code", "behavior")}}
                for lane, vendor, cid, _ in lanes]
        fresh.v2s.fx._fixtures()[1]._insert_cards(self.db, fresh.v2s.WS, [
            {"id": cid, "title": f"[verify:{lane}] Unit", "status": "done", "skill": f"factonio:verify-{lane}", "offset": 2,
             "meta": {**target, "verdict": verdict},
             "body": f"## Factonio {lane.title()} Check Card\n- Verification panel: `vp_both` (rigor=`high`, "
                     f"vendor=`{vendor}`, model=`demo/model`)\n"} for lane, vendor, cid, verdict in lanes])
        log_decision("spawn_verify", workstream=fresh.v2s.WS, repo_slug="acme-sample", result="spawned", evidence={
            **target, "target_mode": "pr", "rigor": "high", "panel_id": "vp_both", "vendors": ["openai", "anthropic"],
            "panel_lanes": rows, "expected_lane_ids": [cid for _, _, cid, _ in lanes]})
        self._reject()  # the roster round follows the panel's
        both = items_of(self._client())
        self.assertEqual(len({i["title"] for i in both.values()}), 1)
        self.assertEqual({k: i["rejection_choice"]["review"] for k, i in both.items()}, {
            "review_rejection": "AI review panel vp_both · Round 1",
            "specialist_rejection": "Required specialist reviews · Round 3"})
        [name] = {r["name"] for r in self.lg.POLICY if r["id"] == "sdk"}
        self.assertEqual(both["specialist_rejection"]["reason"], f"Specialist review rejected: {name}")
        self.assertEqual(len(failures_of(both["specialist_rejection"])), 1)  # the passing reviewer is not a failure
        self.assertEqual({k: i["context"] for k, i in both.items()}, {
            "review_rejection": "Code Check (openai) · Rejected", "specialist_rejection": f"{name} · Rejected"})

    def test_dismissing_the_code_check_leaves_the_specialist_waiting_for_the_owner(self) -> None:
        fresh.v2s.fx._fixtures()[1]._insert_cards(self.db, fresh.v2s.WS, [
            {"id": "t_code", "title": "[verify:code] Unit", "status": "done", "skill": "factonio:verify-code", "offset": 2,
             "meta": {"repo": self.lg.REPO, "pr_number": 21, "head_sha": self.lg.SHA, "verdict": "reject"}}])
        client = self._client()
        both = items_of(client)
        self.assertEqual({k: i["lane"] for k, i in both.items()},
                         {"review_rejection": "needs_you", "specialist_rejection": "needs_you"})
        seed(both["review_rejection"])
        after = items_of(client)
        self.assertEqual(after["specialist_rejection"], both["specialist_rejection"])
        self.assertEqual(after["review_rejection"]["lane"], "handled")
        self.assertEqual(client.get(f"{API}/status").json()["attention"]["need_you_count"], 1)
        [unit] = client.get(f"{API}/v2/workstreams/{fresh.v2s.WS}").json()["units"]
        self.assertEqual(unit["need"]["item_id"], both["specialist_rejection"]["id"])


ITEM = "review_rejection-0123456789abcdef"
LINK = f"rejection={ITEM}&version=v1"
PAGE_JS = """(() => {
  const root = document.querySelector('main'), text = (s) => (root.querySelector(s) || {textContent: ''}).textContent;
  return {title: text('h1'), terms: text('pre'), status: text('[role=status]'), alert: text('[role=alert]'),
          focus: document.activeElement.textContent, busy: root.getAttribute('aria-busy'),
          buttons: [...root.querySelectorAll('button')].map(b => [b.textContent, b.disabled])};
})()"""


def served(choice: Optional[str] = "dismiss", version: str = "v1", **over: Any) -> dict[str, Any]:
    kind = {"dismiss": "dismiss_rejection", "undo": "undo_rejection_dismissal"}.get(choice or "")
    held = choice == "undo"
    return {"id": ITEM, "lane": "handled" if held else "needs_you", "sentence": "Not accepted." if held else "Rejected.",
            "lane_reason": "Dismissed by owner · 23 Dec 2026, 11:32 UTC." if held else None,
            "rejection_choice": choice and {"terms": "Unit: <b>Export</b>\nFailures:\n- Code Check · Rejected", "action": {
                "kind": kind, "consequence_label": f"Effect of {choice}.", "enabled": True,
                "endpoint": f"/v2/inbox/{ITEM}/rejection",
                "pins": {"workstream": "ws", "choice": choice, "version": version, "intent": "i1"}}}, **over}


class Backend:
    """A scripted API: ``item`` (or an HTTP status) for each read; ``post`` answers a submission."""

    def __init__(self, item: Any, owner: bool = True, capabilities: Any = ("rejection_dismissal",)) -> None:
        self.item, self.owner, self.bodies = item, owner, list[dict[str, Any]]()
        self.capabilities = capabilities  # ``None``: `/status` serves none
        self.post: Callable[[dict[str, Any]], tuple[int, Any]] = lambda body: (500, {})

    def forward(self, method: str, path: str, body: Any) -> Any:
        if method == "POST":
            assert path == f"{API}/v2/inbox/{ITEM}/rejection", path
            self.bodies.append(body)
            status, out = self.post(body)
        elif path == f"{API}/status":
            status, out = 200, {"decision_support": {"dashboard": {"owner_input": self.owner}},
                                **({} if self.capabilities is None else {"capabilities": self.capabilities})}
        elif isinstance(self.item, int):
            status, out = self.item, {"detail": {"code": {404: "not_found"}.get(self.item, "store_unavailable"),
                                                 "message": "No."}}
        else:
            status, out = 200, {"item": self.item}
        return SimpleNamespace(status_code=status, headers={}, content=json.dumps(out).encode())

    def record(self, body: dict[str, Any]) -> tuple[int, Any]:
        self.item = served({"dismiss": "undo", "undo": "dismiss"}[body["choice"]], "v2")
        return 201, {"ok": True, "decision_id": "d_1", "choice": body["choice"], "replayed": False}


class Review:
    def __init__(self, page: Any, server: Any) -> None:
        self.page, self.server = page, server

    def state(self) -> dict[str, Any]:
        """The page once it is idle: a message shown and nothing in flight."""
        for _ in range(300):
            if self.page.evaluate("Boolean(document.querySelector('main h1'))"):
                now = dict(self.page.evaluate(PAGE_JS))
                if (now["status"] or now["alert"]) and now["status"] not in ("Loading review…", "Saving…", "Checking…"):
                    return now
            time.sleep(0.05)
        raise AssertionError(self.page.evaluate(PAGE_JS))

    def click(self, label: str, times: int = 1) -> None:
        self.page.evaluate("(() => { const b = [...document.querySelectorAll('button')].find(x => x.textContent === "
                           f"{json.dumps(label)}); for (let i = 0; i < {times}; i++) b.click(); }})()")


@contextmanager
def dashboard(forward: Callable[[str, str, Any], Any], query: str = LINK) -> Iterator[Review]:
    """The shipped Dashboard page at ``/factonio?<query>`` in headless Chromium (skips without Chromium)."""
    mod = page_host._focus_module()
    try:
        chrome = mod.media.find_chrome()
    except FileNotFoundError as exc:
        raise unittest.SkipTest(str(exc)) from exc
    with page_host.host(SimpleNamespace(client=None)) as server:  # type: ignore[arg-type]  # `forward` replaces it
        server.forward = forward
        page = mod.CdpPipe(chrome, 440, 800)
        try:
            page.open_page()
            page.send("Page.navigate", {"url": f"http://127.0.0.1:{server.server_port}/factonio?{query}"})
            yield Review(page, server)
            assert (page.evaluate("window.__errors"), server.unsigned) == ([], [])
        finally:
            page.close()


CONFIRM = [["Cancel", False], ["Confirm dismissal", False]]


class TestDashboardReviewPage(unittest.TestCase):
    def test_confirmation_submits_the_exact_terms_once_and_shows_the_readback(self) -> None:
        for choice, label, done in (("dismiss", "Confirm dismissal", "See Being handled to undo."),
                                    ("undo", "Confirm undo", "back in Needs you")):
            api = Backend(served(choice))
            api.post = api.record
            with self.subTest(choice), dashboard(api.forward) as review:
                shown = review.state()
                self.assertEqual(shown["buttons"], [["Cancel", False], [label, False]])
                self.assertIn("<b>Export</b>", shown["terms"])  # text, never markup
                self.assertEqual((shown["focus"], api.bodies), (shown["title"], []))
                review.click(label, times=3)
                after = review.state()
                self.assertIn(done, after["status"])
                self.assertEqual((after["buttons"], after["busy"], len(api.bodies)), ([], None, 1))
                key = api.bodies[0].pop("idempotency_key")
                self.assertRegex(key, r"^[0-9a-f-]{36}$")
                self.assertEqual(api.bodies[0], {"workstream": "ws", "choice": choice, "version": "v1", "intent": "i1",
                                                 "confirmed": True})

    def test_cancel_and_escape_decide_nothing(self) -> None:
        for choice, leave in (("dismiss", "button"), ("dismiss", "escape"), ("undo", "button"), ("undo", "escape")):
            api = Backend(served(choice))
            with self.subTest(choice=choice, leave=leave), dashboard(api.forward) as review:
                review.state()
                if leave == "button":
                    review.click("Cancel")
                else:
                    review.page.evaluate("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', "
                                         "{key: 'Escape', bubbles: true}))")
                after = review.state()
                self.assertEqual((after["status"], after["buttons"], api.bodies),
                                 ("Cancelled. No decision made.", [], []))

    def test_links_that_cannot_be_confirmed_are_distinct_and_offer_no_confirmation(self) -> None:
        retry = served(None, lane="handled", lane_reason="Retry 1 of 3 is queued.")
        for name, api, query, words in (
                ("malformed id", Backend(served()), "rejection=../x&version=v1", "Invalid review link"),
                ("no version", Backend(served()), f"rejection={ITEM}", "Invalid review link"),
                ("gone", Backend(404), LINK, "no longer available"),
                ("stale version", Backend(served(version="v2")), LINK, "This round changed. Nothing recorded."),
                ("retry", Backend(retry), LINK, "Retry 1 of 3 is queued."),
                ("unsupported host", Backend(served(), owner=False), LINK, "Owner confirmation is unavailable")):
            with self.subTest(name), dashboard(api.forward, query) as review:
                shown = review.state()
                self.assertIn(words, shown["status"])
                self.assertEqual((shown["buttons"], api.bodies), ([], []))

    def test_a_choice_is_confirmable_only_where_the_capability_is_advertised(self) -> None:
        for choice, label in (("dismiss", "Confirm dismissal"), ("undo", "Confirm undo")):
            for caps in (["rejection_dismissal"], [], None, ["trail_audit"], "rejection_dismissal"):
                api = Backend(served(choice), capabilities=caps)
                with self.subTest(choice=choice, capabilities=caps), dashboard(api.forward) as review:
                    shown = review.state()
                    self.assertIn("Code Check · Rejected", shown["terms"])  # still readable
                    if caps == ["rejection_dismissal"]:
                        self.assertEqual(shown["buttons"], [["Cancel", False], [label, False]])
                        continue
                    self.assertIn("Dismissal is unavailable: this Factonio does not offer it.", shown["status"])
                    self.assertNotIn("Owner confirmation", shown["status"])
                    self.assertEqual((shown["buttons"], shown["alert"], api.bodies), ([], "", []))

    def test_a_failed_read_offers_only_another_read(self) -> None:
        api = Backend(503)
        with dashboard(api.forward) as review:
            failed = review.state()
            self.assertIn("Could not load the review", failed["alert"])
            self.assertEqual(failed["buttons"], [["Check again", False]])
            api.item = served()
            review.click("Check again")
            self.assertEqual(review.state()["buttons"], CONFIRM)

    def test_a_definite_refusal_is_not_recorded_and_a_lost_answer_stays_unknown_without_resending(self) -> None:
        api = Backend(served())
        api.post = lambda body: (409, {"detail": {"code": "stale_snapshot", "message": "It changed."}})
        with dashboard(api.forward) as review:
            review.state()
            review.click("Confirm dismissal")
            after = review.state()
            self.assertEqual((after["alert"], after["buttons"]),
                             ("Not recorded. It changed. This round still needs a decision.", []))
        for item in (served("undo", "v2"), 503):  # decided elsewhere meanwhile, or unreadable: never "still needs"
            api = Backend(served())

            def refuse(body: Any, api: Any = api, item: Any = item) -> Any:
                api.item = item
                return 409, {"detail": {"code": "stale_snapshot", "message": "It changed."}}

            api.post = refuse
            with self.subTest(item=item), dashboard(api.forward) as review:
                review.state()
                review.click("Confirm dismissal")
                self.assertEqual(review.state()["alert"], "Not recorded. It changed. Open the current review from Inbox.")
        api = Backend(served())
        with dashboard(api.forward) as review:
            review.state()
            review.server.lose = lambda path, body: api.bodies.append(body)
            review.click("Confirm dismissal")
            lost = review.state()
            self.assertIn("Could not verify whether dismissal was recorded", lost["alert"])
            self.assertEqual(lost["buttons"], [["Check again", False]])
            api.item = 503
            review.click("Check again")
            self.assertIn("Still unknown", review.state()["alert"])
            api.item = served("undo", "v2")
            review.click("Check again")
            known = review.state()
            self.assertIn("Current status: Being handled. Dismissed by owner", known["status"])
            self.assertEqual((known["buttons"], len(api.bodies)), ([], 1))


if __name__ == "__main__":
    unittest.main()
