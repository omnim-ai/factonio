"""Leave it through the same owner question as acceptance. No separate dismissal record."""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from typing import Any
from unittest import mock

from tests import _review, test_rejection_retry_fresh as fresh
from tests import test_land_gate_wiring as lg
from tests.test_rejection_retry_mixed import _record
from factonio import ledger
from factonio.orchestrator import review_questions as reviews
from factonio.projections import memo

API, WS, HEAD, FIRST = fresh.API, fresh.WS, fresh.HEAD, fresh.FIRST
SECOND = {"openai": ("t_n1c90839", "t_n36ccb23"), "anthropic": ("t_n6f1ca6a", "t_nd1b12a8")}
AT = 1797713173


def items(client: Any) -> list[dict[str, Any]]:
    return [i for i in client.get(f"{API}/v2/inbox").json()["items"] if i["kind"] == "decision"]


def body(item: dict[str, Any], option: str = "leave_review", note: str = "") -> dict[str, Any]:
    [action] = [a for a in item["actions"] if a["pins"]["option"] == option]
    return {**action["pins"], "note": note, "confirmed": True}


def decisions(stream: str = WS) -> list[ledger.Event]:
    return [e for e in ledger.read(stream) if e.type == "decision.made"]


def again(conn: sqlite3.Connection, card: str) -> None:
    """The next completed run, with precisely the same result."""
    conn.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) "
                 "SELECT task_id,profile,status,started_at+60,ended_at+60,outcome,metadata FROM task_runs "
                 "WHERE task_id=? ORDER BY id DESC LIMIT 1", (card,))
    conn.commit()


class TestPanel(fresh._PanelBoard):
    def setUp(self) -> None:
        super().setUp()
        self.card("t_654ee448", fresh.BUILD, "build", 1797710271, fresh.TARGET)
        self.enterContext(mock.patch.object(reviews, "live_repair_head", return_value=HEAD))

    def panel_item(self) -> dict[str, Any]:
        self.panel("vp_cef2ca580a", AT, FIRST)
        self.gate()
        return self.current()

    def current(self) -> dict[str, Any]:
        _review.pending(WS)
        memo.clear()  # direct fixture writes do not fire hooks
        [item] = items(self.client)
        self.assertEqual(self.client.get(f"{API}/v2/inbox/{item['id']}").json()["item"], item)
        return item

    def post(self, payload: Any) -> Any:
        return self.client.post(f"{API}/v2/decide", json=payload)

    def leave(self, item: dict[str, Any]) -> None:
        res = self.post(body(item))
        self.assertEqual(res.status_code, 201, res.text)

    def test_exact_terms_and_failures(self) -> None:
        item = self.panel_item()
        accept, leave = item["actions"]
        self.assertEqual((leave["label"], leave["kind"], leave["endpoint"]), ("Leave it", "decide", "/v2/decide"))
        self.assertEqual(set(leave["pins"]), {"stream", "question", "option", "digest"})
        self.assertIn("does not accept the round, unlock landing or start a Retry", leave["consequence_label"])
        self.assertEqual([a["inputs"][0]["required"] for a in (accept, leave)], [True, False])
        self.assertEqual((item["repo"], item["workstream"], item["card_id"]), (fresh.REPO, WS, FIRST["openai"][0]))
        [unit] = self.client.get(f"{API}/v2/workstreams/{WS}").json()["units"]
        self.assertEqual((unit["key"], unit["need"]["item_id"]), (item["unit_key"], item["id"]))
        why = item["intervention"]["why"]
        for part in (fresh.REPO, "Change #634", HEAD[:8], "into main"):
            self.assertIn(part, why)
        self.assertNotIn(HEAD, why)
        self.assertEqual(self.current(), item)
        rejected = ["Code Check (openai) · Rejected", "Behavior Check (openai) · Rejected"]
        self.assertCountEqual(item["context"].split("; "), rejected)
        self.db.execute("UPDATE task_runs SET metadata=? WHERE task_id=?",
                        (json.dumps({**fresh.TARGET, "verdict": "inconclusive"}), FIRST["anthropic"][1]))
        self.db.commit()
        self.assertEqual(self.current(), item)
        self.assertEqual(self.post(body(item)).status_code, 201)

    def test_findings_follow_the_deciding_lane(self) -> None:
        code, behavior = FIRST["openai"]
        self.panel("vp_cef2ca580a", AT, FIRST, findings={
            code: [{"rule": "r", "issue": "Links expire early."}],
            behavior: [{"observed": "Invalid link", "expected": "A resend action"}]})
        self.gate()
        why = self.current()["intervention"]["why"]
        self.assertIn("Code Check (openai) · Rejected: “Links expire early.”", why)
        self.assertIn("Behavior Check (openai) · Rejected: “Observed: Invalid link. Expected: A resend action.”", why)
        self.assertNotIn("anthropic", why)

    def test_standard_checks(self) -> None:
        for cid, lane, verdict in (("t_code", "code", "reject"), ("t_behavior", "behavior", "inconclusive")):
            self.card(cid, (f"## Factonio {lane.title()} Check Card\n- Repository: `{fresh.REPO}`\n- Pull Request: "
                            f"`{fresh.REPO}#634`\n- Expected HEAD SHA: `{HEAD}`\n- Workstream: `{WS}`\n"
                            f"- Unit: `{fresh.UNIT}`\n"), f"verify-{lane}", AT, {**fresh.TARGET, "verdict": verdict})
        _record("t_code", "t_behavior")
        self.gate()
        item = self.current()
        self.assertCountEqual(item["context"].split("; "), ["Code Check · Rejected", "Behavior Check · Inconclusive"])
        self.leave(item)
        self.assertEqual(self.current()["lane"], "handled")

    def test_leave_accept_take_back_and_replay(self) -> None:
        item = self.panel_item()
        self.leave(item)
        [held] = items(self.client)  # no cache clear or dispatcher turn between answer and follow-up
        self.assertEqual((held["lane"], held["needs_you"], held["context"]), ("handled", False, item["context"]))
        self.assertRegex(held["lane_reason"], r"Left by the owner · .* UTC. Not accepted. Landing remains blocked.")
        self.assertEqual(self.client.get(f"{API}/status").json()["attention"]["need_you_count"], 0)
        [unit] = self.client.get(f"{API}/v2/workstreams/{WS}").json()["units"]
        self.assertIsNone(unit["need"])
        self.assertEqual(self.post(body(held, "accept_review", "Checked it.")).status_code, 201)
        [accepted] = items(self.client)
        self.assertEqual(self.post(body(accepted, "take_back", "Not safe.")).status_code, 201)
        [restored] = items(self.client)
        self.assertEqual((restored["lane"], restored["sentence"]), ("needs_you", item["sentence"]))
        self.assertEqual([a["label"] for a in restored["actions"]], [a["label"] for a in item["actions"]])
        self.assertNotEqual(body(restored)["question"], body(item)["question"])
        replay = self.post(body(item))
        self.assertEqual((replay.status_code, replay.json()["replayed"]), (200, True))
        self.assertEqual(self.post(body(item, "accept_review", "Changed")).status_code, 409)
        self.assertEqual(items(self.client), [restored])
        self.leave(restored)
        self.assertEqual([d.data["option"] for d in decisions()], ["leave_review", "accept_review", "take_back", "leave_review"])
        previous = None
        for decision, shown in zip(decisions(), (item, held, accepted, restored), strict=True):
            pins = shown["actions"][0]["pins"]
            asked = next(e for e in ledger.read(WS) if e.id == pins["question"])
            self.assertEqual((decision.actor, decision.cause, decision.data["digest"]), ("owner", asked.id, pins["digest"]))
            if previous:
                self.assertEqual(asked.cause, previous)
            previous = decision.id

    def test_rerun_or_new_panel_asks_again(self) -> None:
        item = self.panel_item()
        self.leave(item)
        held = self.current()
        again(self.db, FIRST["openai"][0])
        self.assertEqual(self.current(), held)
        self.panel("vp_fresh123", AT + 900, SECOND)
        new = self.current()
        self.assertEqual(new["lane"], "needs_you")
        self.assertNotEqual(body(new)["digest"], body(item)["digest"])
        self.leave(new)

    def test_retry_retires_both_the_question_and_its_follow_up(self) -> None:
        for n in range(2):
            item = self.panel_item() if not n else self.current()
            if n:
                self.leave(item)
            old = body(self.current(), "accept_review", "Reviewed.")
            cid = f"t_retry{n}"
            self.card(cid, fresh.BUILD, "build", 1797713610, None)
            for state in ("todo", "ready", "running"):
                self.status(cid, state)
                held = self.current()
                self.assertIn("Retry", held["lane_reason"])
                self.assertEqual((held["lane"], held["needs_you"]), ("handled", False))
                self.assertFalse(any(a["enabled"] for a in held["actions"]))
                self.assertEqual(self.post(old).status_code, 409)
            self.status(cid, "done")
            _review.pending(WS)
            memo.clear()
            self.assertEqual(items(self.client), [])
            self.assertEqual(self.post(old).status_code, 409)
            if not n:
                self.panel("vp_fresh123", AT + 900, SECOND)
                self.assertEqual(self.current()["lane"], "needs_you")
                self.assertEqual(self.post(old).status_code, 409)
        self.assertEqual(len(decisions()), 1)

    def test_trail_rows_cannot_answer_or_reverse(self) -> None:
        from factonio import trail
        item = self.panel_item()
        for option in ("leave_review", "accept_review"):
            trail.log_decision("review_rejected", phase="verify", workstream=WS, repo_slug=fresh.SLUG,
                               why="not an answer", evidence=body(item, option), result="accepted")
            self.assertEqual(self.current(), item)
            if option == "leave_review":
                self.leave(item)
                item = self.current()
        [decision] = decisions()
        self.client.post(f"{API}/v2/trail/decisions", json={"kind": "correction", "phase": "verify", "why": "undo it",
                                                        "confirmed": True, "supersedes_id": decision.id})
        self.assertEqual((self.current(), decisions()), (item, [decision]))

    def test_invalid_or_stale_terms(self) -> None:
        item = self.panel_item()
        good = body(item)
        for payload in ([], {k: v for k, v in good.items() if k != "digest"}, dict(good, actor="owner"),
                        dict(good, confirmed="true"), dict(good, option=["leave_review"]), dict(good, digest=1),
                        dict(good, note="x\0"), dict(good, stream=""), dict(good, question="x-1")):
            self.assertEqual(self.post(payload).status_code, 422, payload)
        for change in (dict(option="mute"), dict(question="e_0123456789ab"), dict(stream="ws-other"), dict(digest="f" * 64)):
            self.assertEqual(self.post({**good, **change}).status_code, 409, change)
        self.assertEqual((items(self.client), decisions()), ([item], []))

    def test_only_the_owner(self) -> None:
        from tests._env import WORKER_ORIGINS, worker_origin
        from factonio.orchestrator.decisions import decide
        from factonio.verification.decision_host import Caller
        item = self.panel_item()
        self.assertIn("decide", self.client.get(f"{API}/status").json()["capabilities"])
        for origin in WORKER_ORIGINS:
            with worker_origin(origin):
                for kw in ({"json": body(item)}, {"json": {"question": "x"}}, {"content": b"{"}):
                    self.assertEqual(self.client.post(f"{API}/v2/decide", **kw).status_code, 403)
        for caller in (Caller("desktop", True, (), True), Caller("desktop", False, ("agent",), True),
                       Caller("desktop", False, ("curl",), True), Caller("desktop", False, (), False)):
            with self.assertRaises(PermissionError):
                decide(WS, "bad", "leave_review", "", "bad", caller)
        self.assertEqual((items(self.client), decisions()), ([item], []))

    def test_concurrent_confirmations(self) -> None:
        start = threading.Barrier(4)
        good = body(self.panel_item())

        def submit(n: int) -> int:
            start.wait(10)
            return int(self.post(good).status_code)

        with ThreadPoolExecutor(4) as pool:
            codes = sorted(pool.map(submit, range(4)))
        self.assertEqual((codes, len(decisions())), ([200, 200, 200, 201], 1))

    def test_unknown_run_or_store_does_not_replace_the_question(self) -> None:
        item = self.panel_item()
        for error in (OSError("/home/x/kanban.db"), sqlite3.OperationalError("/home/x/ledger.db")):
            with mock.patch.object(reviews, "_board", side_effect=error):
                res = self.post(body(item))
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
                self.assertIn("try again", res.text.lower())
                self.assertNotIn("/home", res.text)
        self.assertEqual((self.current(), decisions()), (item, []))
        with self.db:
            for card in FIRST["openai"]:
                self.assertEqual(self.db.execute("DELETE FROM task_runs WHERE task_id=?", (card,)).rowcount, 1)
        self.assertEqual(self.current(), item)
        self.assertEqual(self.post(body(item)).status_code, 201)
        self.assertEqual(len(decisions()), 1)


class TestSpecialist(fresh._SpecialistBoard):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(mock.patch.object(reviews, "live_repair_head", return_value=lg.SHA))
        self.client = self._client()

    def reject(self, stream: str = fresh.v2s.WS, **extra: Any) -> str:
        cards = _review.specialist_round(lg.POLICY, unit=fresh.SPECIALIST_UNIT, reviewed_base_branch="main", workstream=stream, **extra)
        lg._finish(cards["sdk"], "reject", "sdk", findings=["removed Client.close"])
        lg._finish(cards["maint"], "pass", "maint")
        return cards["sdk"]

    def current(self, stream: str = fresh.v2s.WS) -> dict[str, Any]:
        [q] = _review.pending(stream, "specialist")
        [item] = [i for i in items(self.client) if i["actions"] and i["actions"][0]["pins"]["question"] == q.id]
        return item

    def leave(self, item: dict[str, Any]) -> None:
        response = self.client.post(f"{API}/v2/decide", json=body(item))
        self.assertEqual(response.status_code, 201, response.text)

    def test_gate_unchanged_new_round_asks_again(self) -> None:
        from factonio import ledger
        self.reject()
        item = self.current()
        self.assertIn("required specialist reviews", item["sentence"])
        self.assertIn(" · Rejected", item["intervention"]["why"])
        gate = lg._review({"pr_number": 21})
        self.assertEqual((gate["state"], gate["countersign_id"]), ("blocked", None))
        before = ledger.histories(tuple(ledger.TYPES))
        self.leave(item)
        [held] = items(self.client)
        self.assertEqual((held["lane"], held["needs_you"]), ("handled", False))
        self.assertEqual([a["pins"]["option"] for a in held["actions"]], ["accept_review"])
        self.assertEqual(self.client.get(f"{API}/status").json()["attention"]["need_you_count"], 0)
        self.assertEqual(lg._review({"pr_number": 21}), gate)
        after = ledger.histories(tuple(ledger.TYPES))
        self.assertEqual({s: rows[:len(before[s])] for s, rows in after.items()}, before)
        added = [e for s, rows in after.items() for e in rows[len(before[s]):]]
        self.assertEqual([e.type for e in added], ["decision.made", "decision.asked"])
        answer, question = added
        self.assertEqual(answer.cause, body(item)["question"])
        self.assertEqual(question.stream, answer.stream)
        self.assertEqual((answer.type, answer.data["option"]), ("decision.made", body(item)["option"]))
        self.reject()
        new = self.current()
        self.assertEqual(new["lane"], "needs_you")
        self.assertNotEqual(body(new)["digest"], body(item)["digest"])

    def test_rerun_across_workstreams(self) -> None:
        for stream in (fresh.v2s.WS, "t-sp-review"):
            with self.subTest(stream=stream):
                card = self.reject(stream)
                item = self.current(stream)
                self.leave(item)
                for _ in range(2):
                    held = self.current(stream)
                    self.assertEqual((held["lane"], held["needs_you"]), ("handled", False))
                gate = lg._review({"pr_number": 21})
                with closing(sqlite3.connect(self.db)) as conn:
                    again(conn, card)
                self.assertEqual(self.current(stream), held, "another run is not another attempt")
                self.assertEqual(lg._review({"pr_number": 21}), gate)
                from tests.test_specialist_attempts import rerun
                lg._finish(rerun("sdk"), "reject", "sdk", findings=["removed Client.close"])
                new = self.current(stream)
                self.assertEqual((new["lane"], new["needs_you"]), ("needs_you", True))
                self.assertNotEqual(body(new)["digest"], body(item)["digest"])
                self.assertEqual(lg._review({"pr_number": 21})["state"], gate["state"])
                self.assertEqual(self.client.post(f"{API}/v2/decide", json=body(held, "accept_review", "Old")).status_code, 409)

    def test_unknown_run_keeps_follow_up(self) -> None:
        self.reject()
        self.leave(self.current())
        held = self.current()
        with mock.patch.object(reviews, "recorded_reviews", side_effect=reviews.ledger.LedgerUnavailable("cannot read the review")):
            res = self.client.post(f"{API}/v2/decide", json=body(held, "accept_review", "Review"))
            self.assertEqual(res.status_code, 503)
        self.assertEqual(self.current(), held)

    def test_only_required_siblings_change_the_question(self) -> None:
        from tests import test_specialist_attempts as attempts
        from tests._repo_fixtures import _set_repo_field
        _set_repo_field("acme-sample", specialist_reviewers=attempts.TWO)
        cards = _review.specialist_round(attempts.TWO, reviewed_base_branch="main", unit=fresh.SPECIALIST_UNIT)
        for rid, verdict in (("sdk", "reject"), ("api", "pass"), ("maint", "pass")):
            lg._finish(cards[rid], verdict, rid)

        def replace(rid: str) -> None:
            target = lg._pr_lines() + f"- Unit: `{fresh.SPECIALIST_UNIT}`\n"
            lg._finish(attempts.rerun(rid, target=target), "pass", rid)
            row = attempts.row_of(lg._review({"pr_number": 21}), rid)
            self.assertEqual(row["state"], "pass")

        original = self.current()
        replace("maint")
        self.assertEqual(body(self.current()), body(original))
        self.leave(original)
        replace("maint")
        for _ in range(2):
            before = self.current()
            self.assertEqual(before["lane"], "handled")
            replace("api")
            new = self.current()
            self.assertEqual(new["lane"], "needs_you")
            self.assertNotEqual(body(new)["digest"], body(before, "accept_review")["digest"])
            self.leave(new)
        self.assertEqual(self.current()["lane"], "handled")

    def test_retry_wins(self) -> None:
        self.reject()
        self.leave(self.current())
        cid = self.retry()
        held, count, _ = self.read()
        assert held
        self.assertEqual((held["lane"], count, held["sign"]["enabled"]), ("handled", 0, False))
        self.assertIn("Retry", held["lane_reason"])
        self.status(cid, "done")
        self.assertEqual(self.read()[:2], (None, 0))

    def test_two_rejections_on_one_unit(self) -> None:
        from tests._repo_fixtures import _complete
        from tests.test_merge_method_and_ask_defaults import _verify_card
        lanes = []
        for vendor, verdict in (("openai", "reject"), ("anthropic", "pass")):
            stamp = f"- Verification panel: `vp_both` (rigor=`high`, vendor=`{vendor}`, model=`m`)\n"
            code, behavior = (_verify_card(lane, fresh.v2s.WS, stamp) for lane in ("code", "behavior"))
            _complete(code, verdict)
            _complete(behavior, "pass")
            lanes.append({"vendor": vendor, "verify_code_task_id": code, "verify_behavior_task_id": behavior})
        self.reject(panel_id="vp_both", panel_lanes=lanes)
        from tests._repo_fixtures import seed_check
        for lane in lanes:
            seed_check(fresh.v2s.WS, lane["verify_code_task_id"], "reject" if lane["vendor"] == "openai" else "pass")
            seed_check(fresh.v2s.WS, lane["verify_behavior_task_id"], "pass")
        specialist = self.current()
        [built_in] = [i for i in items(self.client) if i != specialist]
        self.assertEqual([i["lane"] for i in (built_in, specialist)], ["needs_you", "needs_you"])
        [name] = {r["name"] for r in lg.POLICY if r["id"] == "sdk"}
        self.assertEqual(specialist["reason"], f"Specialist review rejected: {name}")
        self.assertEqual(specialist["context"], f"{name} · Rejected")
        self.assertEqual(built_in["context"], "Code Check (openai) · Rejected")
        self.assertNotIn(name, built_in["intervention"]["why"])
        self.leave(built_in)
        self.assertEqual(self.current(), specialist)
        self.assertEqual(self.client.get(f"{API}/status").json()["attention"]["need_you_count"], 1)
        [unit] = self.client.get(f"{API}/v2/workstreams/{fresh.v2s.WS}").json()["units"]
        self.assertEqual(unit["need"]["item_id"], specialist["id"])
