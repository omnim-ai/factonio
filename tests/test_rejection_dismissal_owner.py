"""Issue #639: `POST /v2/inbox/{item_id}/rejection` for an admitted Dashboard caller, over the real router, projections and
stores in an isolated home. The host facts are controlled inputs (`tests.test_decision_host.owner_home`): this shows what
an admitted request does, never that a human made it."""

from __future__ import annotations

import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional
from unittest import mock

from tests import test_decision_host as dht
from tests import test_rejection_dismissal as rdt
from tests import test_rejection_retry_fresh as fresh
from tests.test_rejection_dismissal import memo

API, WS = fresh.API, fresh.WS


class _Admitted:
    """The host facts of a signed-in Dashboard whose server no agent started."""

    def setUp(self) -> None:
        super().setUp()  # type: ignore[misc]
        for name, value in (("_serving_environs", [dht.OWNER_SHELL]), ("host_facts", dht.FULL)):
            patch = mock.patch.object(dht.dh, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)  # type: ignore[attr-defined]


def body_of(item: dict[str, Any], key: str = "key-1", **over: Any) -> dict[str, Any]:
    return {**item["rejection_choice"]["action"]["pins"], "confirmed": True, "idempotency_key": key, **over}


def post(client: Any, item_id: str, body: Any) -> tuple[int, dict[str, Any]]:
    res = client.post(f"{API}/v2/inbox/{item_id}/rejection", json=body, headers=dht.headers())
    return res.status_code, res.json()


def item_of(client: Any, kind: str = "review_rejection") -> dict[str, Any]:
    """The item from the next read, whatever is memoized: the write alone must refresh it."""
    [item] = [i for i in client.get(f"{API}/v2/inbox").json()["items"] if i["kind"] == kind]
    return dict(item)


def decisions(client: Any, ws: str) -> list[dict[str, Any]]:
    found = client.get(f"{API}/trail?workstream={ws}&limit=200").json()
    rows = found["decisions"] if isinstance(found, dict) else found
    return [r for r in rows if r["decision"] in ("dismiss_rejection", "undo_rejection_dismissal")]


class TestOwnerChoice(_Admitted, fresh._PanelBoard):
    def setUp(self) -> None:
        super().setUp()
        self.card("t_654ee448", fresh.BUILD, "build", 1797710271, fresh.TARGET)
        self.panel("vp_cef2ca580a", rdt.AT, fresh.FIRST)
        self.gate()
        self.item = item_of(self.client)
        self.id = self.item["id"]

    def _error(self, body: Any, item_id: Optional[str] = None) -> tuple[int, str]:
        status, out = post(self.client, item_id or self.id, body)
        return status, out["detail"]["code"]

    def test_dismiss_then_undo_each_record_one_linked_human_row_and_the_next_read_agrees(self) -> None:
        status, done = post(self.client, self.id, body_of(self.item))
        self.assertEqual((status, done["ok"], done["choice"], done["replayed"]), (201, True, "dismiss", False))
        held = item_of(self.client)
        self.assertEqual((held["lane"], held["needs_you"]), ("handled", False))
        self.assertEqual(self.client.get(f"{API}/status").json()["attention"]["need_you_count"], 0)
        status, undone = post(self.client, self.id, body_of(held, "key-2"))
        self.assertEqual((status, undone["choice"]), (201, "undo"))
        again = item_of(self.client)
        self.assertEqual((again["lane"], again["actions"]), ("needs_you", self.item["actions"]))
        status, replay = post(self.client, self.id, body_of(self.item))  # the first request again, after the undo
        self.assertEqual((status, replay), (200, {**done, "replayed": True}))
        self.assertEqual(item_of(self.client), again)
        second, first = sorted(decisions(self.client, WS), key=lambda r: r["decision"], reverse=True)
        self.assertEqual([(r["id"], r["actor"], r["phase"], r["result"]) for r in (first, second)],
                         [(done["decision_id"], "human", "verify", "dismissed"),
                          (undone["decision_id"], "human", "verify", "restored")])
        self.assertEqual((second["evidence"]["dismissal_id"], second["evidence"]["predecessor_id"]), (first["id"],) * 2)
        self.assertEqual((first["evidence"]["terms"], first["evidence"]["head_sha"]),
                         (self.item["rejection_choice"]["terms"], fresh.HEAD))
        self.assertEqual(self._error(body_of(self.item, "key-3")), (409, "stale_snapshot"))  # its terms stay dead

    def test_malformed_changed_and_missing_targets_are_refused_and_record_nothing(self) -> None:
        good = body_of(self.item)
        for name, body in {
                "not an object": [], "missing key": {k: v for k, v in good.items() if k != "idempotency_key"},
                "extra field": {**good, "actor": "human"}, "unconfirmed": {**good, "confirmed": "true"},
                "unknown choice": {**good, "choice": "mute"}, "listed choice": {**good, "choice": ["dismiss"]},
                "numeric version": {**good, "version": 1}, "blank intent": {**good, "intent": " "},
                "NUL intent": {**good, "intent": "a\0"}, "blank workstream": {**good, "workstream": ""},
                "spaced key": {**good, "idempotency_key": "a b"}, "null key": {**good, "idempotency_key": None},
                "long key": {**good, "idempotency_key": "k" * 129}}.items():
            with self.subTest(name):
                self.assertEqual(self._error(body), (422, "invalid_request"))
        self.assertEqual(self._error(good, "nope"), (422, "invalid_request"))
        self.assertEqual(self._error(good, "review_rejection-0123456789abcdef"), (404, "not_found"))
        for name in ("version", "intent"):
            self.assertEqual(self._error({**good, name: "f" * 64}), (409, "stale_snapshot"))
        for over in ({"workstream": "ws-other"}, {"choice": "undo"}):
            self.assertEqual(self._error({**good, **over}), (409, "stale_snapshot"))
        self.assertEqual((decisions(self.client, WS), item_of(self.client)), ([], self.item))

    def test_a_key_reused_for_another_request_conflicts(self) -> None:
        self.assertEqual(post(self.client, self.id, body_of(self.item))[0], 201)
        self.assertEqual(self._error(body_of(item_of(self.client))), (409, "conflict"))
        self.assertEqual(len(decisions(self.client, WS)), 1)

    def test_an_earlier_link_never_acts_after_a_retry_or_on_a_new_round(self) -> None:
        self.assertEqual(post(self.client, self.id, body_of(self.item))[0], 201)
        undo = body_of(item_of(self.client), "key-2")
        self.card("t_retry", fresh.BUILD, "build", 1797713610, None)
        self.status("t_retry", "ready")
        memo.clear()  # the fixture edits the board without the event a real transition leaves
        self.assertEqual(self._error(undo), (409, "stale_snapshot"))
        self.status("t_retry", "done")
        memo.clear()
        self.assertEqual(self._error(undo), (404, "not_found"))
        self.panel("vp_fresh123", 1797714000, rdt.SECOND)
        memo.clear()
        for body in (undo, body_of(self.item, "key-3")):
            self.assertEqual(self._error(body), (409, "stale_snapshot"))
        self.assertEqual((item_of(self.client)["lane"], len(decisions(self.client, WS))), ("needs_you", 1))

    def test_concurrent_confirmations_record_one_choice(self) -> None:
        start = threading.Barrier(4)

        def submit(n: int) -> int:
            start.wait(10)
            return post(self.client, self.id, body_of(self.item, f"race-{n}"))[0]

        with ThreadPoolExecutor(4) as pool:
            codes = sorted(pool.map(submit, range(4)))
        self.assertEqual((codes, len(decisions(self.client, WS))), ([201, 409, 409, 409], 1))

    def test_an_unavailable_store_is_503_without_a_path_or_a_row(self) -> None:
        from factonio.projections.watermark import StoreUnavailableError

        for seam, exc in (("trail.rejection_dismissals.log_decision_once", sqlite3.OperationalError("/home/x/trail.db is locked")),
                          ("projections.workstreams.load_scope", StoreUnavailableError("/home/x/kanban.db"))):
            with self.subTest(seam=seam), mock.patch(f"factonio.{seam}", side_effect=exc):
                status, out = post(self.client, self.id, body_of(self.item))
                self.assertEqual((status, out["detail"]["code"]), (503, "store_unavailable"))
                self.assertNotIn("/home", out["detail"]["message"])
        self.assertEqual((decisions(self.client, WS), item_of(self.client)), ([], self.item))

    def test_worker_agent_and_automation_callers_are_refused(self) -> None:
        good = body_of(self.item)
        path = f"{API}/v2/inbox/{self.id}/rejection"
        for name, headers in {"curl": dht.headers("curl/8.9"), "no agent": dht.headers(None),
                              "other page": dht.headers(site="cross-site")}.items():
            with self.subTest(name):
                self.assertEqual(self.client.post(path, json=good, headers=headers).status_code, 403)
        with mock.patch.object(dht.dh, "in_worker_context", return_value=True):
            self.assertEqual(self._error({"bad": 1}), (403, "forbidden"))
        with mock.patch.object(dht.dh, "_serving_environs", return_value=[{"HERMES_SESSION_KEY": "agent:main"}]):
            self.assertEqual(self._error(good), (403, "forbidden"))
        self.assertEqual(decisions(self.client, WS), [])

    def test_the_dashboard_page_dismisses_through_the_real_router(self) -> None:
        def forward(method: str, path: str, body: Any) -> Any:
            return self.client.request(method, path, json=body, headers=dht.headers())

        query = self.item["rejection_choice"]["review_path"].split("?", 1)[1]
        with rdt.dashboard(forward, query) as review:
            self.assertEqual(review.state()["terms"], self.item["rejection_choice"]["terms"])
            review.click("Confirm dismissal")
            self.assertIn("Dismissed by owner", review.state()["status"])
        self.assertEqual((item_of(self.client)["lane"], len(decisions(self.client, WS))), ("handled", 1))


class TestSpecialistOwnerChoice(_Admitted, fresh._SpecialistBoard):
    def test_dismissal_changes_no_review_countersign_or_landing_evidence(self) -> None:
        from factonio.trail import query_decisions
        from tests import test_land_gate_wiring as lg

        cards = lg._round(lg.POLICY)
        lg._finish(cards["sdk"], "reject", "sdk")
        client = self._client()
        item = item_of(client, "specialist_rejection")
        gate = lg._review({"pr_number": 21})
        self.assertEqual((gate["state"], gate["countersign_id"]), ("blocked", None))
        for n in range(2):  # dismiss, then undo
            self.assertEqual(post(client, item["id"], body_of(item, f"key-{n}"))[0], 201)
            self.assertEqual(lg._review({"pr_number": 21}), gate)
            item = item_of(client, "specialist_rejection")
        self.assertEqual(item["lane"], "needs_you")
        self.assertEqual([r for r in query_decisions(limit=200) if "countersign" in r["decision"]], [])

    def test_a_rerun_of_the_same_card_asks_again_whichever_workstream_rostered_it(self) -> None:
        """The roster and its Cards in the shown Workstream or in another; every read is warm, as after a real run."""
        from tests import test_land_gate_wiring as lg

        for n, roster in enumerate((fresh.v2s.WS, "t-sp-review")):
            with self.subTest(roster=roster):
                card = lg._round(lg.POLICY, workstream=roster)["sdk"]
                lg._finish(card, "reject", "sdk", findings=["first"])
                client = self._client()
                item = item_of(client, "specialist_rejection")
                gate = lg._review({"pr_number": 21})
                self.assertEqual(post(client, item["id"], body_of(item, f"rerun-{n}"))[0], 201)
                target = rdt.fact_of(item["id"])["target_sha256"]
                for _ in range(2):  # no rerun: it stays handled across reads
                    held = item_of(client, "specialist_rejection")
                    self.assertEqual((held["lane"], held["needs_you"], rdt.sign_of(held)["enabled"]), ("handled", False, False))
                self.assertEqual(lg._review({"pr_number": 21}), gate)
                rdt.rerun(self.db, card)
                again = item_of(client, "specialist_rejection")
                self.assertNotEqual(rdt.fact_of(item["id"])["target_sha256"], target)
                self.assertEqual((again["lane"], again["needs_you"], rdt.sign_of(again)["enabled"],
                                  again["rejection_choice"]["action"]["pins"]["choice"]), ("needs_you", True, True, "dismiss"))
                self.assertEqual(client.get(f"{API}/status").json()["attention"]["need_you_count"], 1)
                self.assertEqual(lg._review({"pr_number": 21}), gate)
                self.assertEqual(post(client, item["id"], body_of(item, f"old-{n}"))[0], 409)  # the old terms stay dead


if __name__ == "__main__":
    unittest.main()
