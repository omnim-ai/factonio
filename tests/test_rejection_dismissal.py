"""Issue #639 Unit 2: the owner's "Don't accept this round" / "Undo dismissal" of one exact rejected round.

Real router, stores and fresh reads (`POST /v2/inbox/{item_id}/rejection`): dismissal moves only that rejection to
Being handled with Countersign disabled, undo restores it, each is one human Trail entry; it grants nothing (the land
refusal and Merge Gate are unchanged), a retry or a new round outranks it, and every refusal writes nothing. Owner
success paths run in the isolated home's owner context (`tests._env.isolated_hermes_home`); worker refusals are
exercised with the Kanban worker marker set.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import sqlite3
import unittest
from typing import Any, Iterator
from unittest import mock

from tests import test_v2_specialists as sp_fx
from tests import test_land_gate_wiring as lg
from tests._env import isolated_hermes_home
from tests.test_merge_method_and_ask_defaults import REPO, SHA, FakeGh, _register
from tests.test_trail import _no_worker_env
from tests.test_v2_trail_ledger import _all_ids

API = "/api/plugins/factonio"
WS, SLUG, PR, UNIT, PANEL = "t-dis", "acme-sample", 21, "decline-round", "vp_0123abcdef"
DISMISS, UNDO = "dismiss_rejection", "undo_rejection_dismissal"
DISMISSED_REASON = ("You did not accept this round; that grants nothing, so landing still needs a passing review or "
                    "a countersign. Undo the dismissal to decide again")


def _client() -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from dashboard.plugin_api import router
    from factonio.projections import memo

    memo.clear()
    app = FastAPI()
    app.include_router(router, prefix=API)
    return TestClient(app)


def _trail(*names: str) -> list[dict[str, Any]]:
    from factonio import trail

    rows = trail.query_decisions(limit=500)
    return [r for r in reversed(rows) if not names or r["decision"] in names]  # oldest first


@contextlib.contextmanager
def _worker() -> Iterator[None]:
    with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
        yield


def _post(client: Any, action: dict[str, Any], **extra: Any) -> Any:
    """Submit one served action exactly as served: its pins plus ``confirmed``."""
    return client.post(f"{API}{action['endpoint']}", json={**action["pins"], "confirmed": True, **extra})


def _act(item: dict[str, Any], kind: str) -> dict[str, Any]:
    [found] = [a for a in item["actions"] if a["kind"] == kind]
    return found


def _fresh(case: unittest.TestCase) -> None:
    """Start ``case`` again from a fresh home (one scenario per subTest)."""
    case.tearDown()
    case.doCleanups()
    case.setUp()


def _append_completed_attempt(home: Any, card_id: str, at: float, meta: dict[str, Any], event_at: float) -> None:
    """Commit another completed attempt of Card ``card_id`` (started ``at``, ended 5s later, ``meta``) with the
    completion event the board records at ``event_at``."""
    with contextlib.closing(sqlite3.connect(home / "kanban.db")) as db:
        db.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) "
                   "VALUES (?,'factonio','completed',?,?,'completed',?)", (card_id, at, at + 5, json.dumps(meta)))
        db.execute("INSERT INTO task_events (task_id,kind,created_at) VALUES (?,'completed',?)", (card_id, event_at))
        db.commit()


def _assert_conflict_writes_nothing(case: unittest.TestCase, submit: Any, *args: Any) -> None:
    """``submit(*args)`` (a stale or unoffered control) conflicts and appends no Trail row."""
    rows = len(_trail())
    res = submit(*args)
    case.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "conflict"), res.text)
    case.assertEqual(len(_trail()), rows)


def _assert_stale_undo_then_redismiss(case: unittest.TestCase, submit: Any, read_item: Any, undo: dict[str, Any],
                                      fresh: dict[str, Any]) -> None:
    """The replaced round's ``undo`` conflicts without a write; the ``fresh`` item's own dismiss is a new decision
    that moves it to Being handled."""
    _assert_conflict_writes_nothing(case, submit, undo)
    case.assertEqual(submit(_act(fresh, DISMISS)).status_code, 201)
    case.assertEqual(read_item()["lane"], "handled")


def _assert_fresh_decision(case: unittest.TestCase, item: dict[str, Any], prior: dict[str, Any], sign: str) -> None:
    """``item`` is the undismissed ``prior`` item re-opened for a new round: Needs you, its Countersign ``sign``
    enabled and a fresh dismiss whose round key differs from ``prior``'s."""
    case.assertEqual((item["id"], item["lane"], item["needs_you"], [(a["kind"], a["enabled"]) for a in item["actions"]]),
                     (prior["id"], "needs_you", True, [(sign, True), (DISMISS, True)]))
    case.assertNotEqual(_act(item, DISMISS)["pins"]["round_key"], _act(prior, DISMISS)["pins"]["round_key"])


def _assert_new_round_invalidates_both(case: unittest.TestCase, submit: Any, read_item: Any, reads: Any, change: Any,
                                       sign: str) -> None:
    """An undismissed round's Dismiss and (from a fresh home) a dismissed one's Undo: after ``change()`` makes it a
    new round (a rerun of the governing Build at the same target and head, a changed logical Unit), every read of
    ``reads()`` (warm, then cold) is a fresh decision and the old control conflicts without a write."""
    for dismissed in (False, True):
        with case.subTest(dismissed=dismissed):
            if dismissed:
                _fresh(case)
            item = read_item()
            control = _act(item, DISMISS)
            if dismissed:
                case.assertEqual(submit(control).status_code, 201)
                control = _act(read_item(), UNDO)
            change()
            for fresh in reads():
                _assert_fresh_decision(case, fresh, item, sign)
            _assert_conflict_writes_nothing(case, submit, control)
            case.assertEqual(read_item()["lane"], "needs_you")


def _assert_replays_then_redismiss(case: unittest.TestCase, submit: Any, undo: dict[str, Any], dismiss: dict[str, Any],
                                   restored: dict[str, Any]) -> None:
    """The consumed ``undo`` and the consumed initial ``dismiss``, replayed, each conflict without a write; only the
    ``restored`` item's current dismiss is a new decision."""
    _assert_conflict_writes_nothing(case, submit, undo)
    _assert_conflict_writes_nothing(case, submit, dismiss)
    case.assertEqual(submit(_act(restored, DISMISS)).status_code, 201)


def _assert_rerun_reopens_round(case: unittest.TestCase, submit: Any, read_item: Any, warm_item: Any, reads: Any,
                                rerun: Any, sign: str, check: Any = None) -> None:
    """For the same Verdict, then (from a fresh home) a changed one: dismiss the round, read it ``warm_item()`` (that
    warm read now holds the dismissed round), ``rerun(verdict)`` its governing Card at the same Change and head; each
    of ``reads()`` (warm, then cold) is a fresh decision (``check(fresh, warm)``: surface-specific assertions), the
    replaced round's Undo conflicts without a write and the fresh round's own dismiss is a new decision."""
    for verdict in ("reject", "inconclusive"):
        with case.subTest(verdict):
            if verdict == "inconclusive":
                _fresh(case)
            item = read_item()
            case.assertEqual(submit(_act(item, DISMISS)).status_code, 201)
            handled = warm_item()
            undo = _act(handled, UNDO)
            case.assertEqual(handled["lane"], "handled")
            rerun(verdict)
            fresh = reads()
            for warm, again in zip((True, False), fresh, strict=True):
                _assert_fresh_decision(case, again, item, sign)
                if check is not None:
                    check(again, warm)
            _assert_stale_undo_then_redismiss(case, submit, read_item, undo, fresh[-1])


def _assert_refusals_then_success(case: unittest.TestCase, read_item: Any, send: Any, variants: tuple[Any, ...],
                                  snapshot: Any) -> None:
    """Dismiss, then Undo (each valid request succeeds, so the Undo follows the dismiss): ``send(action, variant)``
    is 403 ``forbidden`` for a worker (the first variant: the refusal comes first) and 422 ``invalid_request`` for the
    owner for every ``variants`` entry, leaving ``snapshot()`` unchanged; ``send(action, None)``, the valid request,
    is 201."""
    for kind in (DISMISS, UNDO):
        with case.subTest(kind):
            action = _act(read_item(), kind)
            before = snapshot()
            with _worker():
                res = send(action, variants[0])
                case.assertEqual((res.status_code, res.json()["detail"]["code"]), (403, "forbidden"), res.text)
            for variant in variants:
                res = send(action, variant)
                case.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"),
                                 f"{variant}: {res.text}")
            case.assertEqual(snapshot(), before)
            case.assertEqual(send(action, None).status_code, 201)


class _Round(unittest.TestCase):
    """A registered ``acme/sample`` (owner context): Build of Change #21 at `SHA` for Unit `UNIT`, a settled panel
    whose openai lanes reject and anthropic lanes pass, and its open Merge Gate snapshot."""

    def setUp(self) -> None:
        from hermes_cli.kanban_db import SCHEMA_SQL

        from factonio.trail import capture_gate_snapshot

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())
        stack.enter_context(_no_worker_env())
        _register(self.home, checkout=False, max_retries=5)
        with contextlib.closing(sqlite3.connect(self.home / "kanban.db")) as db:
            db.executescript(SCHEMA_SQL)
        self.client = stack.enter_context(_client())
        self.at = 1797710000
        self.card("t_b1", "[build] Decline round", "build", {"repo": REPO, "pr_number": PR, "head_sha": SHA})
        self.record("spawn_build", {"unit": UNIT, "base_branch": "main"}, "t_b1")
        self.panel(PANEL, "1")
        capture_gate_snapshot({"ok": True, "repo": REPO, "head_sha": SHA, "state": "OPEN", "base_branch": "main"},
                              repo_slug=SLUG, forge="github", change_id=PR)

    def card(self, cid: str, title: str, phase: str, meta: dict[str, Any] | None, body: str = "", *,
             unit: str = UNIT, workstream: str = WS) -> None:
        self.at += 10
        stamp = f"- Repository: `{REPO}`\n- Workstream: `{workstream}`\n- Unit: `{unit}`\n"
        status, at = ("done" if meta else "running"), self.at
        with contextlib.closing(sqlite3.connect(self.home / "kanban.db")) as db:  # any thread may commit a Card
            db.execute("INSERT INTO tasks (id,title,body,assignee,status,tenant,skills,created_at,started_at) "
                       "VALUES (?,?,?,'factonio',?,?,?,?,?)", (cid, title, f"## Factonio Card\n{stamp}{body}", status,
                                                              workstream, json.dumps([f"factonio:{phase}"]), at, at))
            db.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) "
                       "VALUES (?,'factonio',?,?,?,?,?)", (cid, "completed" if meta else status, at,
                                                           at + 5 if meta else None, "completed" if meta else None,
                                                           json.dumps(meta) if meta else None))
            db.commit()

    @staticmethod
    def record(name: str, evidence: dict[str, Any], cid: str | None = None) -> None:
        from factonio.trail import log_decision

        log_decision(name, workstream=WS, repo_slug=SLUG, card_id=cid, result="spawned", evidence=evidence)

    def panel(self, panel: str, tag: str, unit: str = UNIT) -> None:
        """A settled two-vendor panel on Change #21 at `SHA`: the openai lanes reject, the anthropic lanes pass."""
        target, lanes = {"repo": REPO, "pr_number": PR, "head_sha": SHA}, []
        for vendor, verdict in (("openai", "reject"), ("anthropic", "pass")):
            ids = {lane: f"t_{vendor[:2]}{lane[0]}{tag}" for lane in ("code", "behavior")}
            lanes.append({"vendor": vendor, "verify_code_task_id": ids["code"],
                          "verify_behavior_task_id": ids["behavior"]})
            for lane, cid in ids.items():
                body = (f"- Pull Request: `{REPO}#{PR}`\n- Expected HEAD SHA: `{SHA}`\n"
                        f"- Verification panel: `{panel}` (rigor=`high`, vendor=`{vendor}`, model=`demo/model`)\n")
                self.card(cid, f"[verify:{lane}] {REPO}#{PR} [panel:{vendor}]", f"verify-{lane}",
                          {**target, "verdict": verdict}, body, unit=unit)
        self.record("spawn_verify", {**target, "unit": unit, "target_mode": "pr", "rigor": "high", "panel_id": panel,
                                     "panel_lanes": lanes, "vendors": ["openai", "anthropic"]})

    def items(self, kind: str = "review_rejection") -> list[dict[str, Any]]:
        res = self.client.get(f"{API}/v2/inbox")
        self.assertEqual(res.status_code, 200, res.text)
        return [i for i in res.json()["items"] if i["workstream"] == WS and i["kind"] == kind]

    def item(self, kind: str = "review_rejection") -> dict[str, Any]:
        [item] = self.items(kind)
        return item

    act = staticmethod(_act)

    def post(self, action: dict[str, Any], **extra: Any) -> Any:
        return _post(self.client, action, **extra)

    def cold(self) -> None:
        """Switch to a cold process: fresh memo, router and reads (``self.client`` reads warm until then)."""
        self.client.close()
        self.client = _client()

    def reads(self) -> list[dict[str, Any]]:
        """The item read warm, then (switching to a cold process) cold."""
        warm = self.item()
        self.cold()
        return [warm, self.item()]

    def rerun_lane(self, cid: str, verdict: str) -> None:
        """Settle another attempt of Card ``cid`` at the same panel, Change and head with ``verdict``."""
        self.at += 10
        _append_completed_attempt(self.home, cid, self.at, {"repo": REPO, "pr_number": PR, "head_sha": SHA,
                                                             "verdict": verdict}, self.at + 5)

    def rerun_build(self, cid: str = "t_b1", pr: int = PR) -> None:
        """Complete another attempt of Build ``cid`` at the same target (Change ``pr``) and head."""
        self.at += 10
        _append_completed_attempt(self.home, cid, self.at, {"repo": REPO, "pr_number": pr, "head_sha": SHA},
                                  self.at + 5)

    def counts(self) -> tuple[int, int, int]:
        """``(GET /status attention, GET /v2/workstreams list, detail)`` needs-you counts."""
        status = self.client.get(f"{API}/status").json()["attention"]["need_you_count"]
        [listed] = [w for w in self.client.get(f"{API}/v2/workstreams").json()["workstreams"] if w["workstream"] == WS]
        detail = self.client.get(f"{API}/v2/workstreams/{WS}").json()
        return status, listed["needs_you_count"], detail["needs_you_count"]

    def land(self) -> dict[str, Any]:
        from factonio.repos import land_change

        with mock.patch("factonio.repos._run_gh", FakeGh()):
            return land_change(REPO, PR, expected_head_sha=SHA, workstream=WS)

    def gate_view(self) -> dict[str, Any]:
        [unit] = self.client.get(f"{API}/v2/workstreams/{WS}").json()["units"]
        return {k: unit[k] for k in ("badge", "merge_state", "merge_gate", "countersign", "change")}


class TestDismissAndUndo(_Round):
    def test_dismiss_then_undo_moves_only_the_lane_and_grants_nothing(self):
        item = self.item()
        sign, dismiss = item["actions"][:2]  # Countersign first, then "Don't accept this round"
        self.assertEqual((item["lane"], sign["kind"], sign["enabled"], sign["pins"]["panel_id"]),
                         ("needs_you", "countersign", True, PANEL))
        self.assertEqual((dismiss["kind"], dismiss["label"], dismiss["confirmation"], dismiss["inputs"],
                          dismiss["endpoint"], set(dismiss["pins"])),
                         (DISMISS, "Don't accept this round", "confirm", [], f"/v2/inbox/{item['id']}/rejection",
                          {"workstream", "round_key", "operation", "version"}))
        self.assertIn("grants nothing", dismiss["consequence_label"])
        self.assertNotIn("blocks landing", dismiss["consequence_label"])  # the gate decides landing, not this text
        self.assertEqual(self.counts(), (1, 1, 1))
        refused = self.land()
        before = self.gate_view()
        self.assertIn("failed the Verify gate", refused["error"])

        res = self.post(dismiss)
        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.assertEqual((body["ok"], body["dismissed"]), (True, True))
        [row] = _trail(DISMISS)
        self.assertEqual((row["id"], row["actor"], row["workstream"], row["result"]),
                         (body["decision_id"], "human", WS, "dismissed"))
        self.assertEqual((row["evidence"]["round_key"], row["evidence"]["prior_id"], row["evidence"]["kind"],
                          row["evidence"]["panel_id"], row["evidence"]["expected_head_sha"]),
                         (dismiss["pins"]["round_key"], None, "review_rejection", PANEL, SHA))

        dismissed = self.item()
        sign, undo = dismissed["actions"][:2]
        self.assertEqual((dismissed["id"], dismissed["lane"], dismissed["needs_you"], sign["enabled"]),
                         (item["id"], "handled", False, False))
        self.assertEqual(sign["disabled_reason"], DISMISSED_REASON)  # it claims no landing state the gate decides
        self.assertEqual((undo["kind"], undo["label"], undo["enabled"], undo["pins"]["version"]),
                         (UNDO, "Undo dismissal", True, body["decision_id"]))
        self.assertEqual(sign["pins"], self.act(item, "countersign")["pins"])  # the same exact round
        self.assertEqual(self.counts(), (0, 0, 0))
        self.assertEqual(self.gate_view(), before)  # Merge Gate, badge and countersign state unchanged
        self.assertEqual(self.land()["error"], refused["error"])  # still blocks landing
        self.assertEqual(_trail("countersign_rejection"), [])
        self.assertEqual({r["result"] for r in _trail("land_change")}, {"refused"})

        again = self.post(dismiss)  # a duplicate / replayed dismissal: its version is consumed
        self.assertEqual((again.status_code, again.json()["detail"]["code"]), (409, "conflict"))
        self.assertEqual(len(_trail(DISMISS, UNDO)), 1)

        res = self.post(undo)
        self.assertEqual((res.status_code, res.json()["dismissed"]), (201, False), res.text)
        rows = _trail(DISMISS, UNDO)
        self.assertEqual([(r["decision"], r["actor"], r["evidence"]["prior_id"]) for r in rows],
                         [(DISMISS, "human", None), (UNDO, "human", body["decision_id"])])
        restored = self.item()
        self.assertEqual((restored["lane"], self.act(restored, "countersign")["enabled"]), ("needs_you", True))
        self.assertEqual(self.act(restored, DISMISS)["pins"]["version"], rows[-1]["id"])
        self.assertEqual(self.counts(), (1, 1, 1))
        self.assertEqual(self.land()["error"], refused["error"])
        _assert_replays_then_redismiss(self, self.post, undo, dismiss, restored)  # re-dismiss the same round
        self.assertEqual(len(_trail(DISMISS, UNDO)), 3)
        ledger = self.client.get(f"{API}/v2/trail", params={"workstream": WS}).json()["items"]
        self.assertEqual([(i["id"], i["actor_kind"]) for i in ledger if i["id"] in {r["id"] for r in _trail(DISMISS, UNDO)}],
                         [(r["id"], "human") for r in reversed(_trail(DISMISS, UNDO))])  # distinct entries, newest first
        self.assertEqual(self.post(self.act(self.item(), UNDO)).status_code, 201)

        from factonio.repos import countersign as cs
        from tests.test_countersign import _FakeForge

        sign = self.act(self.item(), "countersign")  # the positive control: an owner countersign lets it land
        with mock.patch.object(cs, "repo_forge", _FakeForge(state="open", head=SHA)):
            signed = self.post(sign, why="accept the residual risk")
        self.assertEqual(signed.status_code, 201, signed.text)
        self.assertTrue(self.land()["merged"])

    def test_dismissal_survives_restart_and_intervening_trail_activity(self):
        from factonio.trail import log_decision

        self.assertEqual(self.post(self.act(self.item(), DISMISS)).status_code, 201)
        for i in range(3):
            log_decision("note", workstream=WS, repo_slug=SLUG, actor="human", why=f"unrelated {i}")
        self.record("spawn_design", {"unit": "other"})
        self.client.close()
        self.client = _client()  # a cold process: fresh memo, router and reads
        item = self.item()
        self.assertEqual((item["lane"], self.act(item, "countersign")["enabled"], self.act(item, UNDO)["enabled"]),
                         ("handled", False, True))

    def test_a_new_rejected_round_at_the_same_head_reappears_and_old_controls_cannot_touch_it(self):
        self.assertEqual(self.post(self.act(self.item(), DISMISS)).status_code, 201)
        undo = self.act(self.item(), UNDO)
        self.card("t_b2", "[build] Retry decline round", "build", {"repo": REPO, "pr_number": PR, "head_sha": SHA})
        self.record("spawn_build", {"unit": UNIT, "base_branch": "main"}, "t_b2")
        self.panel("vp_4567abcdef", "2")  # the same Change, head and reviewer vendors; a new round
        item = self.item()
        sign = self.act(item, "countersign")
        self.assertEqual((item["lane"], sign["enabled"], sign["pins"]["panel_id"]), ("needs_you", True, "vp_4567abcdef"))
        self.assertNotEqual(self.act(item, DISMISS)["pins"]["round_key"], undo["pins"]["round_key"])
        _assert_conflict_writes_nothing(self, self.post, undo)
        self.assertEqual(self.item()["lane"], "needs_you")

    def test_a_rerun_of_a_panel_lane_needs_a_fresh_decision_in_warm_and_cold_reads(self):
        pins = self.act(self.item(), "countersign")["pins"]

        def check(again: dict[str, Any], warm: bool) -> None:
            self.assertEqual(self.act(again, "countersign")["pins"], pins)
            self.assertEqual(self.counts(), (1, 1, 1))

        _assert_rerun_reopens_round(self, self.post, self.item, self.item, self.reads,
                                    lambda verdict: self.rerun_lane("t_opc1", verdict),  # same panel, Change, head
                                    "countersign", check)

    def test_unrelated_card_activity_keeps_the_dismissal_in_warm_and_cold_reads(self):
        self.assertEqual(self.post(self.act(self.item(), DISMISS)).status_code, 201)
        undo = self.act(self.item(), UNDO)
        self.card("t_d9", "[design] Another unit", "design", {"summary": "designed"}, unit="another-unit")
        self.card("t_x9", "[build] Elsewhere", "build", {"repo": REPO, "pr_number": 99, "head_sha": SHA},
                  workstream="t-elsewhere")
        self.rerun_lane("t_d9", "pass")  # a re-execution of a Card that governs nothing here
        for read in ("warm", "cold"):
            with self.subTest(read):
                if read == "cold":
                    self.cold()
                item = self.item()
                self.assertEqual((item["lane"], self.act(item, "countersign")["enabled"], self.act(item, UNDO)),
                                 ("handled", False, undo))

    def test_a_retry_outranks_the_dismissal_and_serves_no_dismiss_or_undo(self):
        self.assertEqual(self.post(self.act(self.item(), DISMISS)).status_code, 201)
        undo = self.act(self.item(), UNDO)
        self.card("t_b2", "[build] Retry decline round", "build", None)  # running, untargeted
        self.record("spawn_build", {"unit": UNIT, "base_branch": "main"}, "t_b2")
        item = self.item()
        sign = self.act(item, "countersign")
        self.assertEqual((item["lane"], sign["enabled"], [a["kind"] for a in item["actions"]]),
                         ("handled", False, ["countersign"]))
        self.assertIn("Retry", sign["disabled_reason"])
        self.assertEqual(self.post(undo).status_code, 409)
        self.assertEqual(len(_trail(DISMISS, UNDO)), 1)


class TestRoundIdentityAndOrder(_Round):
    """The governing Build's exact attempt is part of the round; the Trail's causal chain, never the clock, orders
    its transitions; each row is filed under its Unit and the rejected Change's Repository."""

    def test_a_rerun_of_the_governing_build_needs_a_fresh_decision_and_old_controls_write_nothing(self):
        _assert_new_round_invalidates_both(self, self.post, self.item, self.reads, self.rerun_build, "countersign")

    def test_a_build_of_another_unit_never_rotates_the_round_key(self):
        pins = self.act(self.item(), DISMISS)["pins"]
        self.card("t_b9", "[build] Another unit", "build", {"repo": REPO, "pr_number": 99, "head_sha": SHA},
                  unit="another-unit")
        self.rerun_build("t_b9", 99)
        for read in ("warm", "cold"):
            if read == "cold":
                self.cold()
            self.assertEqual(self.act(self.item(), DISMISS)["pins"], pins)

    def test_an_undo_stamped_at_an_earlier_or_equal_clock_still_restores_the_round(self):
        from factonio.trail import decisions

        for name, undo_ts in (("earlier", "2026-12-21T11:00:10.000000Z"), ("equal", "2026-12-21T11:00:11.000000Z")):
            with self.subTest(name):
                if name == "equal":
                    _fresh(self)
                dismiss = self.act(self.item(), DISMISS)
                with mock.patch.object(decisions, "now_iso", return_value="2026-12-21T11:00:11.000000Z"):
                    self.assertEqual(self.post(dismiss).status_code, 201)
                undo = self.act(self.item(), UNDO)
                with mock.patch.object(decisions, "now_iso", return_value=undo_ts):
                    res = self.post(undo)
                self.assertEqual(res.status_code, 201, res.text)
                for read in ("warm", "cold"):
                    if read == "cold":
                        self.cold()
                    restored = self.item()
                    self.assertEqual((restored["lane"], self.act(restored, "countersign")["enabled"],
                                      self.act(restored, DISMISS)["pins"]["version"]),
                                     ("needs_you", True, res.json()["decision_id"]))
                _assert_replays_then_redismiss(self, self.post, undo, dismiss, restored)  # only the current version
                chain = {r["evidence"]["prior_id"]: (r["decision"], r["id"]) for r in _trail(DISMISS, UNDO)}
                self.assertEqual([d for d, _ in (chain[None], chain[chain[None][1]], chain[res.json()["decision_id"]])],
                                 [DISMISS, UNDO, DISMISS])  # one causal chain, whatever the clock said
                self.assertEqual(self.item()["lane"], "handled")

    def test_each_row_is_filed_under_its_unit_and_the_rejected_changes_repository(self):
        item = self.item()
        self.assertEqual(self.post(self.act(item, DISMISS)).status_code, 201)
        self.assertEqual(self.post(self.act(self.item(), UNDO)).status_code, 201)
        rows = _trail(DISMISS, UNDO)
        self.assertEqual([(r["repo_slug"], r["evidence"]["unit"]) for r in rows], [(SLUG, item["unit_key"])] * 2)
        res = self.client.get(f"{API}/v2/trail", params={"workstream": WS, "unit": item["unit_key"], "preset": "human"})
        self.assertEqual(res.status_code, 200, res.text)
        listed = {i["id"]: i["repo"] for i in res.json()["items"]}
        self.assertEqual({r["id"]: listed.get(r["id"]) for r in rows}, {r["id"]: SLUG for r in rows})

    def test_a_cross_repository_rejection_is_filed_under_the_changes_repository(self):
        from dashboard import rejection_actions
        from fastapi import HTTPException

        item = self.item()
        dismiss = self.act(item, DISMISS)
        moved = {**item, "repo": "zeta/web"}  # a Workstream of another Repository showing acme/sample's Change
        seen: dict[str, Any] = {}

        def record(operation: str, **kwargs: Any) -> dict[str, Any]:
            seen.update(kwargs, operation=operation)
            return {"id": "d_0123456789ab"}

        def error(status: int, code: str, message: str) -> Exception:
            return HTTPException(status, {"code": code, "message": message})

        with mock.patch.object(rejection_actions._dismissal, "record_transition", record):
            out = rejection_actions.decide(item["id"], {**dismiss["pins"], "confirmed": True},
                                           lambda: ([moved], frozenset()), error)
        self.assertEqual((out["decision_id"], seen["repo_slug"], seen["evidence"]["unit"]),
                         ("d_0123456789ab", self.act(item, "countersign")["pins"]["repo"], item["unit_key"]))
        self.assertNotEqual(seen["repo_slug"], moved["repo"])


@contextlib.contextmanager
def _committed_before_write(commit: Any) -> Iterator[list[str]]:
    """Run ``commit()`` (a retry or replacement landing) after the request's first read, just before its guarded
    write; yields the calls made so a test can assert the interleaving happened."""
    from factonio.trail import rejection_dismissal

    real, calls = rejection_dismissal.log_decision_once, []

    def interleaved(*args: Any, **kwargs: Any) -> Any:
        calls.append("committed")
        commit()
        return real(*args, **kwargs)

    with mock.patch.object(rejection_dismissal, "log_decision_once", interleaved):
        yield calls


def _assert_interleaved_conflict(case: unittest.TestCase, commit: Any, submit: Any) -> None:
    """``submit()`` with ``commit()`` landing between its read and its guarded write: 409 and no transition."""
    before = _trail(DISMISS, UNDO)
    with _committed_before_write(commit) as calls:
        res = submit()
    case.assertEqual(calls, ["committed"])
    case.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "conflict"), res.text)
    case.assertEqual(_trail(DISMISS, UNDO), before)


def _assert_retry_invalidates_both(case: unittest.TestCase, submit: Any, read_item: Any, retry: Any, sign: str
                                   ) -> None:
    """Dismiss, then (from a fresh home) Undo of a dismissed round: ``retry()`` committed between the request's read
    and its guarded write conflicts without a transition, and the retry leaves only Countersign ``sign``."""
    for operation, kind in (("dismiss", DISMISS), ("undo", UNDO)):
        with case.subTest(operation):
            if operation == "undo":
                _fresh(case)
                case.assertEqual(submit(_act(read_item(), DISMISS)).status_code, 201)
            action = _act(read_item(), kind)
            _assert_interleaved_conflict(case, retry, lambda a=action: submit(a))
            case.assertEqual([a["kind"] for a in read_item()["actions"]], [sign])  # the retry outranks it


class TestStaleWriteRefused(_Round):
    """A retry committed between the request's read and its write: dismiss and undo conflict and write nothing."""

    def retry(self) -> None:
        self.card("t_b2", "[build] Retry decline round", "build", None)  # running, untargeted
        self.record("spawn_build", {"unit": UNIT, "base_branch": "main"}, "t_b2")

    def test_dismiss_and_undo_refuse_a_retry_committed_after_the_read(self):
        _assert_retry_invalidates_both(self, self.post, self.item, self.retry, "countersign")


class TestRefusalsWriteNothing(_Round):
    def snapshot(self) -> tuple[int, list[dict[str, Any]]]:
        return len(_trail()), self.items()

    def test_a_worker_with_the_exact_served_pins_is_refused_first(self):
        dismiss = self.act(self.item(), DISMISS)
        before = self.snapshot()
        with _worker():
            for body in ({**dismiss["pins"], "confirmed": True}, {"junk": 1}, None):
                with self.subTest(body=body):
                    res = self.client.post(f"{API}{dismiss['endpoint']}", json=body)
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (403, "forbidden"))
                    self.assertIn("owner-only", res.json()["detail"]["message"])
            res = self.client.post(f"{API}/v2/inbox/not-an-id/rejection?x=1", json={})
            self.assertEqual(res.status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_malformed_absent_stale_and_unavailable_requests_write_nothing(self):
        from factonio.trail import rejection_dismissal

        item = self.item()
        dismiss = self.act(item, DISMISS)
        pins, url = dismiss["pins"], f"{API}{dismiss['endpoint']}"
        before = self.snapshot()
        malformed = {"unconfirmed": {**pins}, "false": {**pins, "confirmed": False},
                     "string true": {**pins, "confirmed": "true"}, "unknown field": {**pins, "confirmed": True, "x": 1},
                     "actor": {**pins, "confirmed": True, "actor": "human"},
                     "missing version": {k: v for k, v in {**pins, "confirmed": True}.items() if k != "version"},
                     "int version": {**pins, "version": 1, "confirmed": True},
                     "blank version": {**pins, "version": " ", "confirmed": True},
                     "nul": {**pins, "version": "a\x00b", "confirmed": True},
                     "bad operation": {**pins, "operation": "accept", "confirmed": True},
                     "bad round key": {**pins, "round_key": "rk_x", "confirmed": True},
                     "bad workstream": {**pins, "workstream": "../x", "confirmed": True}}
        for name, body in malformed.items():
            with self.subTest(name):
                res = self.client.post(url, json=body)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"), res.text)
        for name, res in {"not an object": self.client.post(url, json=[pins]),
                          "query": self.client.post(f"{url}?y=1", json={**pins, "confirmed": True}),
                          "bad id": self.client.post(f"{API}/v2/inbox/REVIEW-1/rejection",
                                                     json={**pins, "confirmed": True})}.items():
            with self.subTest(name):
                self.assertEqual(res.status_code, 422, res.text)
        absent = self.client.post(f"{API}/v2/inbox/review_rejection-{'0' * 16}/rejection",
                                  json={**pins, "confirmed": True})
        self.assertEqual((absent.status_code, absent.json()["detail"]["code"]), (404, "not_found"))
        for name, change in {"stale version": {"version": "d_000000000000"}, "undo of an undismissed round":
                             {"operation": "undo"}, "another round": {"round_key": "rk_" + "0" * 32},
                             "another workstream": {"workstream": "t-other"}}.items():
            with self.subTest(name):
                res = self.client.post(url, json={**pins, **change, "confirmed": True})
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "conflict"), res.text)
        with mock.patch.object(rejection_dismissal, "log_decision_once", side_effect=sqlite3.OperationalError("x")):
            down = self.client.post(url, json={**pins, "confirmed": True})
        self.assertEqual((down.status_code, down.json()["detail"]["code"]), (503, "store_unavailable"))
        self.assertNotIn(str(self.home), down.text)
        self.assertEqual(self.snapshot(), before)

    def test_any_query_parameter_even_a_lone_profile_is_refused_for_both_operations(self):
        def send(action: dict[str, Any], query: Any) -> Any:  # ``None``: the same request without a query
            return self.client.post(f"{API}{action['endpoint']}" + ("" if query is None else f"?{query}"),
                                    json={**action["pins"], "confirmed": True})

        _assert_refusals_then_success(self, self.item, send, ("profile=x", "profile=", "profile=x&profile=y"),
                                      self.snapshot)

    def test_racing_submissions_record_at_most_one_transition(self):
        from concurrent.futures import ThreadPoolExecutor

        dismiss = self.act(self.item(), DISMISS)
        with ThreadPoolExecutor(max_workers=4) as pool:
            codes = sorted(pool.map(lambda _: self.post(dismiss).status_code, range(4)))
        self.assertEqual(codes, [201, 409, 409, 409])
        self.assertEqual(len(_trail(DISMISS, UNDO)), 1)

    def test_ordinary_trail_writes_cannot_create_or_supersede_the_reserved_decisions(self):
        from factonio import trail

        self.assertEqual(self.post(self.act(self.item(), DISMISS)).status_code, 201)
        [row] = _trail(DISMISS)
        for name in (DISMISS, UNDO):
            with self.subTest(name), self.assertRaises(ValueError):
                trail.validate_user_decision(name)
            res = self.client.post(f"{API}/trail/decisions", json={
                "decision": name, "phase": "verify", "why": "forged", "workstream": WS, "confirmed": True})
            self.assertEqual(res.status_code, 422, res.text)
        res = self.client.post(f"{API}/v2/trail/decisions", json={
            "kind": "correction", "phase": "verify", "why": "undo it", "workstream": WS, "supersedes_id": row["id"],
            "confirmed": True})
        self.assertIn(res.status_code, (409, 422), res.text)
        self.assertEqual(len(_trail(DISMISS, UNDO)), 1)
        item = self.item()
        self.assertEqual((item["lane"], self.act(item, UNDO)["pins"]["version"]), ("handled", row["id"]))


def _rerun(home: Any, card_id: str, verdict: str, reviewer_id: str = "sdk") -> None:
    """Re-execute the same rostered specialist Card at the same Change, head and brief: a new settled run."""
    import time

    at = time.time() + 30
    _append_completed_attempt(home, card_id, at, {"verdict": verdict, "reviewer_id": reviewer_id, "head_sha": sp_fx.SHA,
                                                  "reason": "re-checked", "findings": []}, int(at))


class _Specialist(sp_fx._Home):
    """A Build of Change #21 in `sp_fx.WS` whose required ``sdk`` specialist rejected; ``ROSTER`` recorded its
    governing roster round. ``warm`` is one process whose memo persists between reads (a cold read clears it)."""

    ROSTER = sp_fx.WS

    def setUp(self) -> None:
        super().setUp()
        self.cards = lg._round(sp_fx.POLICY, workstream=self.ROSTER)
        lg._finish(self.cards["sdk"], "reject", "sdk")
        self.warm = sp_fx.fx._client()[1]

    def item(self, warm: bool = False) -> dict[str, Any]:
        client = self.warm if warm else self._client()
        [item] = [i for i in client.get(f"{API}/v2/inbox").json()["items"]
                  if i["kind"] == "specialist_rejection" and i["workstream"] == sp_fx.WS]
        return item

    def review_actions(self, warm: bool = False) -> list[dict[str, Any]]:
        """The Unit detail's served ``specialist_review`` actions."""
        client = self.warm if warm else self._client()
        [unit] = client.get(f"{API}/v2/workstreams/{sp_fx.WS}").json()["units"]
        return unit["specialist_review"]["actions"]

    def submit(self, action: dict[str, Any]) -> Any:
        return _post(self._client(), action)

    def reads(self) -> list[dict[str, Any]]:
        """The item read warm (``self.warm``), then cold."""
        return [self.item(warm=True), self.item()]


class TestSpecialistDismissal(_Specialist):
    """A required specialist's rejection: dismissed and undone independently from Inbox and Unit detail; the
    specialist gate still blocks, and a re-run of its Card is a fresh round in warm and cold reads."""

    def test_dismiss_and_undo_a_required_specialist_rejection(self):
        item = self.item()
        sign, dismiss = item["actions"]
        self.assertEqual((item["lane"], sign["kind"], sign["enabled"], dismiss["kind"]),
                         ("needs_you", "countersign_specialists", True, DISMISS))
        self.assertEqual(self.review_actions(), item["actions"])  # Inbox and Unit detail serve the same choices
        blocked = lg._review({"pr_number": 21})
        self.assertEqual(blocked["state"], "blocked")
        res = self.submit(dismiss)
        self.assertEqual((res.status_code, res.json()["dismissed"]), (201, True), res.text)
        handled = self.item()
        self.assertEqual((handled["id"], handled["lane"], handled["needs_you"], [a["kind"] for a in handled["actions"]]),
                         (item["id"], "handled", False, ["countersign_specialists", UNDO]))
        self.assertFalse(handled["actions"][0]["enabled"])
        review = self.review_actions()  # Undo is reachable from the Work view's review
        self.assertEqual([(a["kind"], a["enabled"]) for a in review], [("countersign_specialists", False), (UNDO, True)])
        self.assertEqual(review, handled["actions"])
        self.assertEqual(lg._review({"pr_number": 21}), blocked)  # the gate's decision is unchanged
        res = self.submit(review[1])
        self.assertEqual((res.status_code, res.json()["dismissed"]), (201, False), res.text)
        restored = self.item()
        self.assertEqual((restored["lane"], restored["actions"][0]["enabled"], restored["actions"][1]["kind"]),
                         ("needs_you", True, DISMISS))
        self.assertEqual(lg._review({"pr_number": 21}), blocked)
        _assert_conflict_writes_nothing(self, self.submit, review[1])  # the consumed Undo
        self.assertEqual(self.submit(restored["actions"][1]).status_code, 201)  # re-dismiss the same round
        self.assertEqual([r["decision"] for r in _trail(DISMISS, UNDO)], [DISMISS, UNDO, DISMISS])

    def test_a_rerun_of_the_same_specialist_card_needs_a_fresh_decision(self):
        _assert_rerun_reopens_round(self, self.submit, self.item, lambda: self.item(warm=True), self.reads,
                                    lambda verdict: _rerun(self.home, self.cards["sdk"], verdict),  # its roster's
                                    "countersign_specialists",
                                    lambda again, warm: self.assertEqual(self.review_actions(warm=warm), again["actions"]))

    def test_dismiss_and_undo_refuse_a_retry_committed_after_the_read(self):
        def retry() -> None:  # a running Build retry, with the board event its creation records
            sp_fx.fx._fixtures()[1]._insert_cards(self.home / "kanban.db", sp_fx.WS, [{
                **sp_fx._build(), "id": "t_retry", "status": "running", "offset": 9}])
            with contextlib.closing(sqlite3.connect(self.home / "kanban.db")) as conn:
                conn.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES ('t_retry', 'created', 1)")
                conn.commit()

        _assert_retry_invalidates_both(self, self.submit, self.item, retry, "countersign_specialists")

    def test_a_rerun_of_the_governing_build_needs_a_fresh_decision(self):
        import time

        def rerun() -> None:  # the same Build Card, target and head
            at = time.time() + 30
            _append_completed_attempt(self.home, sp_fx._build()["id"], at, sp_fx._build()["meta"], int(at))

        _assert_new_round_invalidates_both(self, self.submit, self.item, self.reads, rerun, "countersign_specialists")

    def test_an_advisory_reviewer_finishing_keeps_the_dismissal_and_its_undo(self):
        for verdict in ("pass", "reject"):  # a pending advisory reviewer passes, or reports a finding
            with self.subTest(verdict):
                if verdict == "reject":
                    _fresh(self)
                self.assertEqual(self.submit(_act(self.item(), DISMISS)).status_code, 201)
                handled = self.item()
                lg._finish(self.cards["maint"], verdict, "maint")
                for warm in (True, False):
                    after = self.item(warm=warm)
                    self.assertEqual((after["lane"], after["actions"]), (handled["lane"], handled["actions"]))
                    self.assertEqual(self.review_actions(warm=warm), handled["actions"])
                res = self.submit(_act(handled, UNDO))
                self.assertEqual((res.status_code, res.json()["dismissed"]), (201, False), res.text)
                self.assertEqual(self.item()["lane"], "needs_you")


class TestExternalRosterSpecialistDismissal(TestSpecialistDismissal):
    """The same Build whose governing roster round another Workstream recorded (a supported cross-Workstream
    consumer): the same owner choices, scoped to the displayed Workstream, and a re-run of its Card there is a
    fresh round in warm and cold reads."""

    ROSTER = "t-other"


class TestUnreadableAttemptIsNotDismissable(_Specialist):
    """A governing specialist Card whose attempt cannot be read (an unreadable runs read): the rejection stays
    actionable with no dismiss or undo, no recorded dismissal hides it and a direct POST is refused without a write."""

    def setUp(self) -> None:
        super().setUp()
        unreadable = mock.patch("factonio.projections.specialists.load_runs_by_task",
                                side_effect=sqlite3.OperationalError("unreadable"))
        unreadable.start()
        self.addCleanup(unreadable.stop)

    def assert_actionable(self, item: dict[str, Any]) -> None:
        self.assertEqual((item["lane"], item["needs_you"], [(a["kind"], a["enabled"]) for a in item["actions"]]),
                         ("needs_you", True, [("countersign_specialists", True)]))
        self.assertEqual([(a["kind"], a["enabled"]) for a in self.review_actions()], [("countersign_specialists", True)])

    def test_it_is_never_dismissable_and_a_stored_dismissal_does_not_hide_it(self):
        from factonio.projections.workstream_units import WorkstreamFacts
        from factonio.trail.rejection_dismissal import RoundState

        self.assert_actionable(self.item())
        with mock.patch.object(WorkstreamFacts, "dismissal", lambda self, key: RoundState("d_0123456789ab", True)):
            self.assert_actionable(self.item())  # even a dismissal recorded for every round key applies to none
        _rerun(self.home, self.cards["sdk"], "inconclusive")
        self.assert_actionable(self.item())

    def test_a_direct_post_is_refused_as_unavailable_and_writes_nothing(self):
        from dashboard import rejection_actions

        item, rows = self.item(), len(_trail())
        for operation, version in (("dismiss", "initial"), ("undo", "d_0123456789ab")):
            with self.subTest(operation):
                body = {"workstream": sp_fx.WS, "round_key": "rk_" + "a" * 32, "operation": operation,
                        "version": version, "confirmed": True}
                res = self._client().post(f"{API}/v2/inbox/{item['id']}/rejection", json=body)
                self.assertEqual((res.status_code, res.json()["detail"]),
                                 (503, {"code": "store_unavailable", "message": rejection_actions.UNVERIFIED}), res.text)
        self.assertEqual(len(_trail()), rows)
        self.assert_actionable(self.item())


class TestUnavailableGoverningRead(_Specialist):
    """Valid served pins whose governing attempts become unreadable at the request's read, or only at its locked
    recheck: dismiss and Undo are refused as unavailable state (503) without a transition, never as stale (409)."""

    @staticmethod
    def unreadable() -> Any:
        return mock.patch("factonio.projections.specialists.load_runs_by_task",
                          side_effect=sqlite3.OperationalError("unreadable"))

    def test_both_operations_refuse_an_unreadable_read_or_recheck_without_a_write(self):
        from dashboard import rejection_actions

        for operation in ("dismiss", "undo"):
            for stage in ("read", "recheck"):
                with self.subTest(operation=operation, stage=stage):
                    _fresh(self)
                    if operation == "undo":
                        self.assertEqual(self.submit(_act(self.item(), DISMISS)).status_code, 201)
                    action = _act(self.item(), DISMISS if operation == "dismiss" else UNDO)
                    before = _trail(DISMISS, UNDO)
                    with contextlib.ExitStack() as failing:
                        if stage == "read":
                            failing.enter_context(self.unreadable())
                            res = self.submit(action)
                        else:  # readable at the request's read, unreadable from its locked recheck on
                            with _committed_before_write(lambda: failing.enter_context(self.unreadable())) as calls:
                                res = self.submit(action)
                            self.assertEqual(calls, ["committed"])
                    self.assertEqual((res.status_code, res.json()["detail"]),
                                     (503, {"code": "store_unavailable", "message": rejection_actions.UNVERIFIED}),
                                     res.text)
                    self.assertEqual(_trail(DISMISS, UNDO), before)
                    _rerun(self.home, self.cards["sdk"], "reject")  # readable again: a real replacement is a 409
                    _assert_conflict_writes_nothing(self, self.submit, action)


class TestIncompleteIdentity(unittest.TestCase):
    """`rejections`: a round binds every governing Card's exact attempt; one it cannot read binds no round."""

    def test_review_evidence_binds_every_failing_card_and_panel_lane(self):
        from factonio.projections import rejections
        from tests import test_v2_rejection_retirement as rr
        from tests import test_v2_workstreams as fx

        lanes = [{**c, "id": f"t_l{i}", "panel_id": PANEL} for i, c in enumerate(rr._rejected()[1:])]
        facts = fx._facts([*rr._rejected(), *lanes], attempts={"t_vc": (1, 2), "t_l0": (3, 4), "t_l1": (3, 4)})
        unit = {"cards": facts.cards}
        target = {"repo": "acme/api", "change_id": 7, "head_sha": rr.SHA, "verify_card_ids": ["t_vc"], "panel_id": None}
        bound = rejections.review_evidence(target, facts, unit)
        self.assertEqual([a[:2] for a in bound["attempts"]], [["t_vc", "reject"]])
        on_panel = {**target, "verify_card_ids": [], "panel_id": PANEL}
        panel = rejections.review_evidence(on_panel, facts, unit)
        self.assertEqual([a[:2] for a in panel["attempts"]], [["t_l0", "reject"], ["t_l1", "pass"]])
        rerun = dataclasses.replace(facts, attempts={**facts.attempts, "t_l1": (5, 6)})
        self.assertNotEqual(rejections.review_evidence(on_panel, rerun, unit), panel)
        stray = [*facts.cards, {"id": "t_x", "panel_id": PANEL}]
        for name, (broken, cards) in {
                "a Card of another Workstream": ({"verify_card_ids": ["t_elsewhere"]}, facts.cards),
                "a panel lane of another Workstream": ({"panel_id": PANEL}, stray),
                "a panel without lanes": ({"verify_card_ids": [], "panel_id": "vp_0000000000"}, facts.cards),
                "no failing Card or panel": ({"verify_card_ids": []}, facts.cards),
                "no head": ({"head_sha": None}, facts.cards),
                "no Change": ({"change_id": None}, facts.cards)}.items():
            with self.subTest(name):
                self.assertIsNone(rejections.review_evidence({**target, **broken}, facts, {"cards": cards}))
        self.assertEqual(rejections.dismissal(facts, "review_rejection", {"key": "u1"}, None), (None, []))

    def test_specialist_evidence_binds_each_governing_card_of_any_workstream(self):
        from factonio.projections import rejections
        from tests import test_v2_rejection_retirement as rr

        review = rr._review_facts()[rr.KEY7]["review"]
        read, builds = review[rejections.ATTEMPTS], [["t_b1", 1, 1, 2]]
        pins = {"repo": "acme-api", "change_id": 7, "expected_head_sha": rr.SHA, "specialist_reviewer_ids": ["sec"]}
        bound = rejections.specialist_evidence(pins, review, builds)
        self.assertIsNotNone(bound)
        external = {**review, "reviewers": [{**review["reviewers"][0], "card_id": "t_elsewhere"}],
                    rejections.ATTEMPTS: {"t_elsewhere": [1, 9, 1, 2]}}
        self.assertIsNotNone(rejections.specialist_evidence(pins, external, builds))  # its own roster's Cards
        self.assertNotEqual(rejections.specialist_evidence(pins, {**review, rejections.ATTEMPTS: {"t_sp1": [2, 2, 3, 4]}},
                                                           builds), bound)
        self.assertNotEqual(rejections.specialist_evidence(pins, review, [["t_b1", 2, 3, 4]]), bound)  # Build re-run
        self.assertNotEqual(rejections.specialist_evidence(pins, review, []), bound)
        adv = {"id": "adv", "role": "advisory", "state": "pending", "card_id": "t_adv"}
        for name, row, attempt in (("pending", adv, [1, 5, 1, None]), ("passed", {**adv, "state": "pass"}, [1, 5, 1, 2]),
                                   ("not started", {**adv, "card_id": None}, None)):
            with self.subTest(advisory=name):  # an advisory reviewer that does not fail never governs the key
                advisory = {**review, "reviewers": [*review["reviewers"], row],
                            rejections.ATTEMPTS: {**read, **({"t_adv": attempt} if row["card_id"] else {})}}
                self.assertEqual(rejections.specialist_evidence(pins, advisory, builds), bound)
                self.assertEqual(rejections.specialist_evidence(pins, {**advisory, rejections.ATTEMPTS: read}, builds),
                                 bound)
        failing = {**review, "reviewers": [*review["reviewers"], {**adv, "state": "reject"}],
                   rejections.ATTEMPTS: {**read, "t_adv": [1, 5, 1, 2]}}
        on_both = {**pins, "specialist_reviewer_ids": ["sec", "adv"]}
        self.assertIsNotNone(own := rejections.specialist_evidence(on_both, failing, builds))  # its own Card governs
        self.assertNotEqual(rejections.specialist_evidence(on_both, {**failing, rejections.ATTEMPTS: {
            **read, "t_adv": [2, 6, 3, 4]}}, builds), own)
        for name, (p, r, b) in {
                "no attempts read": (pins, {k: v for k, v in review.items() if k != rejections.ATTEMPTS}, builds),
                "unreadable attempts": (pins, {**review, rejections.ATTEMPTS: rejections.UNREADABLE}, builds),
                "a rostered Card whose attempt was not read": (pins, {**review, rejections.ATTEMPTS: {}}, builds),
                "a failing Card without a run": (pins, {**review, rejections.ATTEMPTS: {"t_sp1": None}}, builds),
                "a roster Card without an id": (pins, {**review, "reviewers": [
                    {**review["reviewers"][0], "card_id": None}]}, builds),
                "a failing reviewer without its row": ({**pins, "specialist_reviewer_ids": ["sec", "sdk"]}, review,
                                                       builds),
                "no roster round": (pins, {**review, "round": None}, builds),
                "an unreadable Build": (pins, review, None),
                "no failing reviewer": ({**pins, "specialist_reviewer_ids": []}, review, builds)}.items():
            with self.subTest(name):
                self.assertIsNone(rejections.specialist_evidence(p, r, b))
        self.assertTrue(rejections.unreadable({**review, rejections.ATTEMPTS: rejections.UNREADABLE}))
        self.assertFalse(rejections.unreadable(review))

    def test_card_attempt_is_the_newest_run_or_none(self):
        from factonio.projections.rejections import card_attempt

        runs = [{"id": 1, "started_at": 10, "ended_at": 15}, {"id": 4, "started_at": 20, "ended_at": None}]
        self.assertEqual((card_attempt(runs), card_attempt(runs[:1]), card_attempt([])),
                         ([2, 4, 20, None], [1, 1, 10, 15], None))


class TestPureIsolation(unittest.TestCase):
    """`workstreams.project_view` + `inbox.workstream_items`: a dismissal touches exactly its own round and kind."""

    @staticmethod
    def view(rows: list[dict[str, Any]], *, extra: tuple[dict[str, Any], ...] = ()) -> dict[tuple[str, str], Any]:
        from factonio.projections import inbox
        from factonio.projections import workstreams as ws
        from tests import test_v2_rejection_retirement as rr
        from tests import test_v2_workstreams as fx

        cards = [*rr._rejected(), *rr._rejected(unit="u2", number=9, at=rr.T0 + 50, prefix="t_o"), rr._roster(), *extra]
        facts = fx._facts(cards, meta={"change_gates": [rr._gate(7), rr._gate(9)], "governing_trail": rows},
                          specialist_reviews=rr._review_facts())
        view = ws.project_view(facts)
        items = inbox.workstream_items(view)
        assert view[0]["needs_you_count"] == sum(1 for i in items if i["needs_you"])  # detail and inbox agree
        return {(i["kind"], i["unit_key"]): i for i in items if i["kind"].endswith("_rejection")}

    @staticmethod
    def row(action: dict[str, Any], rid: str) -> dict[str, Any]:
        """The Trail row submitting served ``action`` records: its round key and the version it followed."""
        pins = action["pins"]
        return {"id": rid, "decision": action["kind"], "actor": "human",
                "evidence": {"round_key": pins["round_key"], "prior_id": None if pins["version"] == "initial" else
                             pins["version"]}}

    def test_a_dismissal_changes_no_other_rejection_of_any_kind_or_unit(self):
        base = self.view([])
        self.assertEqual({k: i["lane"] for k, i in base.items()},
                         {("review_rejection", "pr:acme/api#7"): "needs_you", ("specialist_rejection", "pr:acme/api#7"):
                          "needs_you", ("review_rejection", "pr:acme/api#9"): "needs_you"})
        keys = {k: _Round.act(i, DISMISS)["pins"]["round_key"] for k, i in base.items()}
        self.assertEqual(len(set(keys.values())), 3)  # one round key per kind and Unit, even on one Change and head
        for target, item in base.items():
            with self.subTest(target):
                dismissed = self.view([self.row(_Round.act(item, DISMISS), "d_1")])
                self.assertEqual({k: i["lane"] for k, i in dismissed.items()},
                                 {k: "handled" if k == target else "needs_you" for k in base})
                self.assertEqual(_Round.act(dismissed[target], UNDO)["pins"]["round_key"], keys[target])
                undone = self.view([self.row(_Round.act(dismissed[target], UNDO), "d_2"),
                                    self.row(_Round.act(item, DISMISS), "d_1")])
                self.assertEqual({k: i["lane"] for k, i in undone.items()}, {k: "needs_you" for k in base})
                self.assertEqual(_Round.act(undone[target], DISMISS)["pins"]["version"], "d_2")

    def test_a_rerun_of_the_same_verify_card_at_the_same_head_is_a_new_round(self):
        from factonio.projections import inbox
        from factonio.projections import workstreams as ws
        from tests import test_v2_rejection_retirement as rr
        from tests import test_v2_workstreams as fx

        def item(attempts: dict[str, Any], rows: list[dict[str, Any]], runs: int = 1,
                 verdict: str = "reject") -> dict[str, Any]:
            cards = [{**c, "verdict": verdict} if c["id"] == "t_vc" else c for c in rr._rejected()]
            facts = fx._facts(cards, attempts=attempts, runs={"t_vc": [{}] * runs},
                              meta={"change_gates": [rr._gate(7)], "governing_trail": rows})
            [found] = [i for i in inbox.workstream_items(ws.project_view(facts)) if i["kind"] == "review_rejection"]
            return found

        first = item({"t_vc": (1790000020000, 1790000025000)}, [])
        row = self.row(_Round.act(first, DISMISS), "d_1")
        self.assertEqual(item({"t_vc": (1790000020000, 1790000025000)}, [row])["lane"], "handled")
        for name, rerun in {"same Verdict": item({"t_vc": (1790000040000, 1790000045000)}, [row], runs=2),
                            "different Verdict": item({"t_vc": (1790000040000, 1790000045000)}, [row], runs=2,
                                                      verdict="inconclusive")}.items():
            with self.subTest(name):
                self.assertEqual((rerun["lane"], [a["kind"] for a in rerun["actions"]]),
                                 ("needs_you", ["countersign", DISMISS]))
                self.assertNotEqual(_Round.act(rerun, DISMISS)["pins"]["round_key"], row["evidence"]["round_key"])

    def test_unrelated_activity_never_rotates_the_round_key(self):
        from tests import test_v2_workstreams as fx

        base = self.view([])
        later = self.view([{"id": "d_n", "decision": "note", "actor": "human", "evidence": {}}],
                          extra=(fx._card("t_d9", "design", "done", 0.0),))
        self.assertEqual({k: _Round.act(i, DISMISS)["pins"] for k, i in later.items()},
                         {k: _Round.act(i, DISMISS)["pins"] for k, i in base.items()})


class TestReservedAndGoverning(unittest.TestCase):
    def test_the_transitions_are_reserved_and_in_every_governing_read(self):
        from factonio.foundation.vocabulary import REJECTION_DISMISSAL_DECISIONS
        from factonio.trail import RESERVED_SYSTEM_DECISIONS, decisions

        self.assertEqual(REJECTION_DISMISSAL_DECISIONS, (DISMISS, UNDO))
        for name in REJECTION_DISMISSAL_DECISIONS:
            self.assertIn(name, RESERVED_SYSTEM_DECISIONS)
            self.assertIn(f"'{name}'", decisions._GOVERNING_SQL)

    def test_the_fold_keeps_only_the_newest_owner_transition_per_round(self):
        from factonio.trail.rejection_dismissal import UNTOUCHED, fold

        key, other = "rk_" + "a" * 32, "rk_" + "b" * 32
        rows = [{"id": "d_3", "decision": UNDO, "actor": "human", "evidence": {"round_key": key, "prior_id": "d_2"}},
                {"id": "d_2", "decision": DISMISS, "actor": "human", "evidence": {"round_key": key}},
                {"id": "d_1", "decision": DISMISS, "actor": "worker", "evidence": {"round_key": other}},
                {"id": "d_0", "decision": DISMISS, "actor": "human", "evidence": {"round_key": "rk_short"}},
                {"id": "", "decision": DISMISS, "actor": "human", "evidence": {"round_key": other}},
                {"id": "d_9", "decision": "note", "actor": "human", "evidence": {"round_key": other}}]
        self.assertEqual(fold(rows), {key: ("d_3", False)})
        self.assertEqual(fold(rows[1:]).get(key), ("d_2", True))
        self.assertEqual(fold([]).get(key, UNTOUCHED), ("initial", False))

    def test_the_fold_follows_the_causal_chain_never_row_order(self):
        from factonio.trail.rejection_dismissal import fold

        key = "rk_" + "c" * 32

        def row(rid: str, decision: str, prior: Any) -> dict[str, Any]:
            return {"id": rid, "decision": decision, "actor": "human", "evidence": {"round_key": key, "prior_id": prior}}

        chain = [row("d_1", DISMISS, None), row("d_2", UNDO, "d_1"), row("d_3", DISMISS, "d_2")]
        for name, rows in {"newest first": chain[::-1], "oldest first": chain,
                           "shuffled": [chain[1], chain[2], chain[0]]}.items():
            with self.subTest(name):
                self.assertEqual(fold(rows)[key], ("d_3", True))
                self.assertEqual(fold(rows[:0] + [r for r in rows if r["id"] != "d_3"])[key], ("d_2", False))
        off_chain = {"an undo of an undismissed round": [row("d_9", UNDO, None)],
                     "a dismiss of a dismissed round": [chain[0], row("d_9", DISMISS, "d_1")],
                     "a prior that names nothing": [chain[0], row("d_9", UNDO, "d_8")]}
        for name, rows in off_chain.items():
            with self.subTest(name):
                self.assertEqual(fold(rows).get(key), None if name.startswith("an undo") else ("d_1", True))
                self.assertEqual(fold(rows[::-1]).get(key), fold(rows).get(key))


class TestLogicalUnitAndClosure(_Round):
    """The rejecting round's own trusted Unit stamp is part of the round; a Done Workstream (its Change still open) serves no dismiss or
    undo, and an old control on it, submitted before or racing the closure, conflicts without a write."""

    def restamp(self, unit: str) -> None:
        """Change only the trusted ``- Unit:`` stamp of every Card (with the ``edited`` event a board edit records):
        same delivery key, Cards and attempts."""
        with contextlib.closing(sqlite3.connect(self.home / "kanban.db")) as db:
            db.execute("UPDATE tasks SET body = replace(body, ?, ?) WHERE tenant = ?",
                       (f"- Unit: `{UNIT}`", f"- Unit: `{unit}`", WS))
            db.execute("INSERT INTO task_events (task_id, kind, created_at) SELECT id, 'edited', ? FROM tasks "
                       "WHERE tenant = ?", (self.at, WS))
            db.commit()

    def close(self) -> None:
        """Mark the Workstream Done over every Card it has (its Change stays open)."""
        from factonio.trail import log_decision

        with contextlib.closing(sqlite3.connect(self.home / "kanban.db")) as db:
            ids = [r[0] for r in db.execute("SELECT id FROM tasks WHERE tenant = ?", (WS,))]
        log_decision("close_workstream", workstream=WS, repo_slug=SLUG, actor="human", result="closed",
                     evidence={"card_ids": ids})

    def test_a_changed_logical_unit_is_a_new_round_and_old_controls_write_nothing(self):
        _assert_new_round_invalidates_both(self, self.post, self.item, self.reads,
                                           lambda: self.restamp("decline-round-two"), "countersign")

    def test_a_done_workstream_serves_no_dismiss_or_undo_and_old_controls_write_nothing(self):
        for dismissed in (False, True):
            with self.subTest(dismissed=dismissed):
                if dismissed:
                    _fresh(self)
                control = self.act(self.item(), DISMISS)
                if dismissed:
                    self.assertEqual(self.post(control).status_code, 201)
                    control = self.act(self.item(), UNDO)
                self.close()
                for read in ("warm", "cold"):
                    if read == "cold":
                        self.cold()
                    item = self.item()
                    self.assertEqual((item["lane"], item["needs_you"], [a["kind"] for a in item["actions"]]),
                                     ("maintenance", False, ["countersign"]))
                    [unit] = self.client.get(f"{API}/v2/workstreams/{WS}").json()["units"]
                    self.assertFalse({a["kind"] for a in unit["actions"]} & {DISMISS, UNDO})
                _assert_conflict_writes_nothing(self, self.post, control)

    def test_a_closure_committed_after_the_read_refuses_dismiss_and_undo(self):
        _assert_retry_invalidates_both(self, self.post, self.item, self.close, "countersign")


class TestStrictJsonBody(_Round):
    """Repeated members and non-JSON constants are 422 for both operations (a worker is still refused first); the
    same unique body is accepted; refusals leave the Trail unchanged."""

    def raw(self, action: dict[str, Any], prefix: str) -> Any:
        body = "{" + prefix + json.dumps({**action["pins"], "confirmed": True})[1:]
        return self.client.post(f"{API}{action['endpoint']}", content=body.encode(),
                                headers={"content-type": "application/json"})

    def test_duplicate_members_and_constants_are_refused_before_any_write(self):
        bad = ('"confirmed": false, ', '"operation": "undo", ', '"operation": "dismiss", ', '"version": NaN, ',
               '"version": "initial", ', '"round_key": Infinity, ', '"workstream": -Infinity, ', '"x": 1e999, ')
        _assert_refusals_then_success(self, self.item, lambda action, prefix: self.raw(action, prefix or ""), bad,
                                      _trail)  # ``None``: the same members, each once


class TestPublicTrailOrder(_Round):
    """GET /v2/trail (newest first) lists a round's dismiss / undo / re-dismiss in their causal order whatever the
    clock did, and its single-row keyset pages neither skip nor repeat one."""

    def ledger(self, **params: Any) -> dict[str, Any]:
        res = self.client.get(f"{API}/v2/trail", params={"workstream": WS, "preset": "human", **params})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def test_transitions_stay_in_causal_order_under_equal_and_reversed_clocks(self):
        from factonio.trail import decisions

        for name, clocks in (("equal", ["11", "11", "11"]), ("reversed", ["11", "10", "09"])):
            with self.subTest(name):
                if name == "reversed":
                    _fresh(self)
                ids = []
                for kind, clock in zip((DISMISS, UNDO, DISMISS), clocks, strict=True):
                    action = self.act(self.item(), kind)
                    with mock.patch.object(decisions, "now_iso", return_value=f"2026-12-21T11:00:{clock}.000000Z"):
                        res = self.post(action)
                    self.assertEqual(res.status_code, 201, res.text)
                    ids.append(res.json()["decision_id"])
                newest = [i["id"] for i in self.ledger()["items"] if i["id"] in ids]
                self.assertEqual(newest, ids[::-1])
                self.assertEqual(self.item()["lane"], "handled")  # the first entry agrees with the current state
                paged = _all_ids(self.client, f"workstream={WS}&preset=human", limit=1)  # bounded, cursor advances
                self.assertEqual([i for i in paged if i in ids], ids[::-1])
                self.assertEqual(len(paged), len(set(paged)))
                self.assertEqual(paged, [i["id"] for i in self.ledger(limit=200)["items"]])


class TestBatchedRosterAttempts(sp_fx._Home):
    """A cold or warm global Inbox reads the shared roster's runs once per snapshot whatever its Workstream count;
    a rerun of the rostered Card still gives every dependent Workstream a fresh round."""

    def test_roster_runs_are_read_once_per_snapshot_for_1_4_and_12_workstreams(self):
        from factonio.projections import specialists

        cards = lg._round(sp_fx.POLICY, workstream="t-other")
        lg._finish(cards["sdk"], "reject", "sdk")
        calls: list[tuple[Any, ...]] = []
        real = specialists.load_runs_by_task

        def counted(conn: Any, ids: list[Any]) -> Any:
            calls.append(tuple(ids))
            return real(conn, ids)

        def keys(client: Any) -> dict[str, str]:
            items = [i for i in client.get(f"{API}/v2/inbox").json()["items"] if i["kind"] == "specialist_rejection"]
            return {i["workstream"]: _act(i, DISMISS)["pins"]["round_key"] for i in items}

        added = 1
        with _worker(), mock.patch.object(specialists, "load_runs_by_task", counted):
            for size in (1, 4, 12):
                while added < size:
                    sp_fx.fx._fixtures()[1]._insert_cards(self.home / "kanban.db", f"t-w{added}",
                                                          [{**sp_fx._build(), "id": f"t_bx{added}"}])
                    added += 1
                client = self._client()  # cold: a fresh memo
                for read in ("cold", "warm"):
                    with self.subTest(size=size, read=read):
                        calls.clear()
                        found = keys(client)
                        self.assertEqual(len(found), size)
                        self.assertLessEqual(len(calls), 1, calls)  # one unique-id chunk, never one per Workstream
            before = keys(self._client())
            _rerun(self.home, cards["sdk"], "reject")  # in the Workstream that rostered it
            for read in ("cold", "warm"):
                client = self._client() if read == "cold" else client
                after = keys(client)
                self.assertEqual(set(after), set(before))
                self.assertFalse({w for w in after if after[w] == before[w]})  # every dependent view rotated


class TestPureLogicalUnitAndClosure(unittest.TestCase):
    """Both kinds, pure: only the trusted Unit stamp changing rotates the round; an implicit Unit is dismissable;
    a Done Workstream serves no dismiss or undo in Inbox or Unit detail and keeps its Countersign descriptor."""

    def read(self, unit: Any, rows: tuple[dict[str, Any], ...] = (), closed: bool = False, builds: tuple[Any, ...] = ()
             ) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        from factonio.projections import inbox, workstreams
        from tests import test_v2_rejection_retirement as rr
        from tests import test_v2_workstreams as wfx

        cards = [dict(c, unit=unit) for c in [*rr._rejected(), rr._roster()]]
        facts = wfx._facts(cards, repo_policies=rr.POLICIES, builds=[*cards[:1], *builds],
                           meta={"closed": closed, "change_gates": [rr._gate(7)], "governing_trail": list(rows)},
                           specialist_reviews=rr._review_facts())
        view = workstreams.project_view(facts)
        [unit_row] = view[0]["units"]
        return {i["kind"]: i for i in inbox.workstream_items(view) if i["kind"].endswith("_rejection")}, unit_row

    @staticmethod
    def dismissed(item: dict[str, Any]) -> tuple[dict[str, Any], ...]:
        key = _act(item, DISMISS)["pins"]["round_key"]
        return ({"id": "d_111111111111", "actor": "human", "decision": DISMISS, "evidence": {"round_key": key}},)

    def test_only_a_changed_logical_unit_rotates_the_round_of_either_kind(self):
        from dashboard import rejection_actions
        from tests import test_v2_workstreams as wfx

        first, _ = self.read("u1")
        other = (wfx._card("t_bo", "build", "running", wfx.T0 + 50, unit="u9", repo_stamp="acme/api"),)
        for kind, item in first.items():
            with self.subTest(kind):
                pins, rows = _act(item, DISMISS)["pins"], self.dismissed(item)
                self.assertEqual(_act(self.read("u1", builds=other)[0][kind], DISMISS)["pins"], pins)  # unrelated
                self.assertEqual(self.read("u1", rows)[0][kind]["lane"], "handled")
                moved, hidden = self.read("u2")[0][kind], self.read("u2", rows)[0][kind]
                self.assertNotEqual(_act(moved, DISMISS)["pins"]["round_key"], pins["round_key"])
                self.assertIsNone(rejection_actions._served(moved, pins))
                self.assertEqual((hidden["lane"], hidden["needs_you"], _act(hidden, DISMISS)["enabled"]),
                                 ("needs_you", True, True))  # u1's dismissal never hides u2's rejection
                implicit = self.read(None)[0][kind]
                self.assertEqual((implicit["lane"], _act(implicit, DISMISS)["enabled"]), ("needs_you", True))

    def test_a_done_workstream_serves_no_dismiss_or_undo_for_either_kind(self):
        from dashboard import rejection_actions

        current, _ = self.read("u1")
        for kind, item in current.items():
            with self.subTest(kind):
                pins = _act(item, DISMISS)["pins"]
                for rows in ((), self.dismissed(item)):
                    items, unit = self.read("u1", rows, closed=True)
                    closed = items[kind]
                    self.assertEqual((closed["lane"], closed["needs_you"]), ("maintenance", False))
                    self.assertEqual([a["kind"] for a in closed["actions"]], [a["kind"] for a in item["actions"][:1]])
                    served = [*unit["actions"], *(unit["specialist_review"] or {}).get("actions", ())]
                    self.assertFalse({a["kind"] for a in served} & {DISMISS, UNDO})
                    self.assertIsNone(rejection_actions._served(closed, pins))

class TestOneVerifyRound(unittest.TestCase):
    """Both kinds, pure: a dismissal binds the Verify round that produced the rejection (its Cards' own stamps) and
    every newer round on its Change, from any Unit; an older round's stamps never take part in the key."""

    @staticmethod
    def read(old: Any, new: Any, rows: tuple[dict[str, Any], ...] = (), newer: tuple[dict[str, Any], ...] = ()
             ) -> dict[str, dict[str, Any]]:
        """An older round stamped ``old`` and the current one stamped ``new`` on Change #7 (plus ``newer`` Cards)."""
        from factonio.projections import inbox, workstreams
        from tests import test_v2_rejection_retirement as rr
        from tests import test_v2_workstreams as wfx

        cards = [*rr._rejected(unit=old, at=rr.T0 - 100, prefix="t_old"), *rr._rejected(unit=new),
                 dict(rr._roster(), unit=new), *newer]
        facts = wfx._facts(cards, repo_policies=rr.POLICIES, builds=[c for c in cards if c["phase"] == "build"],
                           meta={"change_gates": [rr._gate(7)], "governing_trail": list(rows)},
                           specialist_reviews=rr._review_facts())
        return {i["kind"]: i for i in inbox.workstream_items(workstreams.project_view(facts))
                if i["kind"].endswith("_rejection")}

    def test_only_the_governing_rounds_stamps_bind_the_dismissal_of_either_kind(self):
        from dashboard import rejection_actions

        first = self.read("old", "u1")
        self.assertEqual(set(first), {"review_rejection", "specialist_rejection"})
        for kind, item in first.items():
            with self.subTest(kind):
                pins = _act(item, DISMISS)["pins"]
                rows = TestPureLogicalUnitAndClosure.dismissed(item)
                self.assertEqual(self.read("old", "u1", rows)[kind]["lane"], "handled")
                moved, hidden = self.read("old", "u2")[kind], self.read("old", "u2", rows)[kind]
                self.assertNotEqual(_act(moved, DISMISS)["pins"]["round_key"], pins["round_key"])
                self.assertIsNone(rejection_actions._served(moved, pins))  # u1's old dismiss is stale for u2
                self.assertEqual((hidden["lane"], hidden["needs_you"], _act(hidden, DISMISS)["enabled"]),
                                 ("needs_you", True, True))  # u1's dismissal never hides u2's rejection
                for older in ("u1", None, "u7"):  # only the older round's stamp changes
                    kept, handled = self.read(older, "u1")[kind], self.read(older, "u1", rows)[kind]
                    self.assertEqual(_act(kept, DISMISS)["pins"], pins)
                    self.assertIsNotNone(rejection_actions._served(kept, pins))
                    self.assertEqual((handled["lane"], _act(handled, UNDO)["enabled"]), ("handled", True))

    def test_a_newer_round_of_any_unit_on_the_change_clears_the_dismissal(self):
        from dashboard import rejection_actions
        from tests import test_v2_rejection_retirement as rr
        from tests import test_v2_workstreams as wfx

        pr = {"repo": "acme/api", "number": 7, "head_sha": rr.SHA}
        newer = {"a newer Build of another Unit": (wfx._card("t_nb", "build", "done", rr.T0 + 200, pr=pr, unit="u9",
                                                             repo_stamp="acme/api"),),
                 "a newer rejected round of another Unit": tuple(rr._rejected(unit="u9", at=rr.T0 + 200,
                                                                              prefix="t_new"))}
        for kind, item in self.read("old", "u1").items():
            pins, rows = _act(item, DISMISS)["pins"], TestPureLogicalUnitAndClosure.dismissed(item)
            for name, cards in newer.items():
                with self.subTest(kind=kind, newer=name):
                    after = self.read("old", "u1", rows, newer=cards).get(kind)
                    if after is None:  # a newer Build withdraws the review's Countersign outright (Unit 1)
                        self.assertEqual((kind, name), ("review_rejection", "a newer Build of another Unit"))
                        continue
                    self.assertEqual((after["lane"], after["needs_you"], _act(after, DISMISS)["enabled"]),
                                     ("needs_you", True, True))
                    self.assertNotEqual(_act(after, DISMISS)["pins"]["round_key"], pins["round_key"])
                    self.assertIsNone(rejection_actions._served(after, pins))


def _transition(rid: str, decision: str, prior: Any, ts: str = "", key: str = "rk_" + "d" * 32) -> dict[str, Any]:
    return {"id": rid, "ts": ts, "decision": decision, "actor": "human",
            "evidence": {"round_key": key, "prior_id": prior}}


class TestFirstSuccessorWins(unittest.TestCase):
    """`rejection_dismissal.fold` (shared by every read, the served action and the locked write guard): only the
    first valid transition following a version counts; a later duplicate of it, however stored, changes nothing, so
    a consumed version is never current again (t_9ea9e63c#2)."""

    def test_duplicate_roots_undos_and_re_dismissals_never_revive_a_consumed_version(self):
        from factonio.trail.rejection_dismissal import fold

        key, other = "rk_" + "d" * 32, "rk_" + "e" * 32
        d1 = _transition("d_5", DISMISS, None, "2026-12-21T11:00:01.000000Z")
        u2 = _transition("d_6", UNDO, "d_5", "2026-12-21T11:00:02.000000Z")
        d3 = _transition("d_7", DISMISS, "d_6", "2026-12-21T11:00:03.000000Z")
        late = "2026-12-21T11:00:09.000000Z"
        cases = {"a duplicate initial dismissal": ([d1, _transition("d_0", DISMISS, None, late)], ("d_5", True)),
                 "a duplicate Undo": ([d1, u2, _transition("d_0", UNDO, "d_5", late)], ("d_6", False)),
                 "a duplicate re-dismissal": ([d1, u2, d3, _transition("d_0", DISMISS, "d_6", late)], ("d_7", True)),
                 "a chain continuing from the losing duplicate": (
                     [d1, u2, _transition("d_0", UNDO, "d_5", late), _transition("d_1", DISMISS, "d_0", late)],
                     ("d_6", False)),
                 "a chain continuing from the winner after a duplicate": (
                     [d1, u2, _transition("d_0", UNDO, "d_5", late), d3], ("d_7", True)),
                 "an invalid first row before the valid root": (
                     [_transition("d_0", UNDO, None, "2026-12-21T11:00:00.000000Z"), d1], ("d_5", True)),
                 "an equal-clock duplicate (then by id)": ([d1, _transition("d_9", DISMISS, None, d1["ts"])],
                                                          ("d_5", True))}
        scope = [_transition("d_8", DISMISS, None, late, other)]  # an independent round of the same Workstream
        for name, (rows, expected) in cases.items():
            with self.subTest(name):
                for ordered in (rows, rows[::-1], [*rows[1::2], *rows[::2]]):  # whatever order the rows come in
                    self.assertEqual(fold([*ordered, *scope]), {key: expected, other: ("d_8", True)})


class TestDuplicateSuccessorRowsInTheStore(_Round):
    """Rows stored directly into `trail.db` beside the owner's transitions (a duplicate initial dismissal, then a
    duplicate Undo): warm and cold reads, the served action and the locked write guard keep the first transition,
    the consumed versions conflict without a write and the current one still records exactly one transition."""

    def insert(self, rid: str, operation: str, prior: Any, item: dict[str, Any]) -> None:
        from factonio.trail import decisions

        key = _act(item, DISMISS)["pins"]["round_key"]  # ``item``: the undismissed round
        evidence = {**self.act(item, "countersign")["pins"], "kind": item["kind"], "item_id": item["id"],
                    "unit": item["unit_key"], "round_key": key, "operation": operation, "prior_id": prior}
        with contextlib.closing(sqlite3.connect(decisions.resolve_db_path(None))) as db:
            db.execute("INSERT INTO decisions(id,ts,workstream,repo_slug,phase,actor,decision,why,evidence_json,result) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?)", (rid, "2099-01-01T00:00:00.000000Z", WS, SLUG, "verify", "human",
                                                       DISMISS if operation == "dismiss" else UNDO, "stored",
                                                       json.dumps(evidence), "dismissed" if operation == "dismiss"
                                                       else "restored"))
            db.commit()

    def locked_state(self, key: str) -> Any:
        from factonio.trail import decisions
        from factonio.trail import rejection_dismissal

        with contextlib.closing(sqlite3.connect(decisions.resolve_db_path(None))) as db:
            return rejection_dismissal._current(db, WS, key)

    def assert_state(self, lane: str, kind: str, version: str) -> None:
        for read in ("warm", "cold"):
            with self.subTest(read=read):
                if read == "cold":
                    self.cold()
                item = self.item()
                action = self.act(item, kind)
                self.assertEqual((item["lane"], action["enabled"], action["pins"]["version"]), (lane, True, version))
                self.assertEqual(self.locked_state(action["pins"]["round_key"]), (version, kind == UNDO))

    def test_duplicate_initial_dismissal_and_undo_rows_never_reopen_a_consumed_version(self):
        item = self.item()
        dismiss = self.act(item, DISMISS)
        first = self.post(dismiss).json()["decision_id"]
        self.insert("d_000000000001", "dismiss", None, item)  # a second root, stored later
        self.assert_state("handled", UNDO, first)
        _assert_conflict_writes_nothing(self, self.post, dismiss)  # the consumed initial version
        undo = self.act(self.item(), UNDO)
        restored = self.post(undo).json()["decision_id"]
        self.insert("d_000000000002", "undo", first, item)  # a second Undo of the same dismissal
        self.assert_state("needs_you", DISMISS, restored)
        _assert_replays_then_redismiss(self, self.post, undo, dismiss, self.item())
        self.assertEqual(self.item()["lane"], "handled")
        self.assertEqual(len([r for r in _trail(DISMISS, UNDO) if r["why"] != "stored"]), 3)  # one per version


class TestNewerRoundAndPassingPanel(_Round):
    """A newer round of another Unit on the same Change clears the dismissal (warm and cold); once a panel's
    rejecting lanes re-ran to a pass at the same head no served text claims the round still blocks landing."""

    def test_a_newer_round_of_another_unit_on_the_change_clears_the_dismissal(self):
        self.assertEqual(self.post(self.act(self.item(), DISMISS)).status_code, 201)
        undo = self.act(self.item(), UNDO)
        self.card("t_b9", "[build] Another unit", "build", {"repo": REPO, "pr_number": PR, "head_sha": SHA},
                  unit="another-unit")
        self.panel("vp_4567abcdef", "9", unit="another-unit")  # the same Change, head and vendors
        for read in ("warm", "cold"):
            with self.subTest(read):
                if read == "cold":
                    self.cold()
                item = self.item()
                self.assertEqual((item["lane"], self.act(item, "countersign")["enabled"], self.act(item, DISMISS)[
                    "enabled"]), ("needs_you", True, True))
                self.assertNotEqual(self.act(item, DISMISS)["pins"]["round_key"], undo["pins"]["round_key"])
        _assert_conflict_writes_nothing(self, self.post, undo)

    def test_no_served_text_claims_a_landing_block_after_the_rejecting_lanes_reran_to_pass(self):
        from factonio.trail import log_decision

        lanes = ["t_opc1", "t_opb1", "t_anc1", "t_anb1"]
        log_decision("verify_panel_consensus", workstream=WS, repo_slug=SLUG, phase="verify", result="reject",
                     why="openai rejected", evidence={"panel_id": PANEL, "lanes": lanes})  # the recorded consensus
        item = self.item()
        self.assertEqual(self.post(self.act(item, DISMISS)).status_code, 201)
        undo = self.act(self.item(), UNDO)
        for lane in lanes[:2]:  # the openai lanes of the same panel, Change and head now pass
            self.rerun_lane(lane, "pass")
        for read in ("warm", "cold"):
            with self.subTest(read):
                if read == "cold":
                    self.cold()
                fresh = self.item()  # the recorded consensus still shows it: a fresh round, never the old one
                _assert_fresh_decision(self, fresh, item, "countersign")
                served = json.dumps([fresh, self.client.get(f"{API}/v2/workstreams/{WS}").json()["units"]])
                self.assertNotIn("blocks landing", served)  # the gate decides landing; no served text claims it
        _assert_stale_undo_then_redismiss(self, self.post, self.item, undo, self.item())
        self.assertNotIn("blocks landing", json.dumps(self.item()))  # nor the handled dismissal reason

if __name__ == "__main__":
    unittest.main()
