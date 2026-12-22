"""Zero-I/O mutation-hardening cases of the repeated-defect Pure Core (`verification.rounds`,
`verification.recurrence`, `verification.retry_assessment`): `mutation-core` runs this module first, so a mutant dies here in milliseconds
instead of surviving a full `tests.test_retry_limit` run."""

from __future__ import annotations

import functools
import itertools
import json
import sys
import unittest
from typing import Any, Optional

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import recurrence as rec, retry_assessment as ra, review_correction as rc, rounds  # noqa: E402
from factonio.foundation.vocabulary import WITHHELD_BARRIER  # noqa: E402
from factonio.verification.findings_ledger import review_reports  # noqa: E402
from tests.test_findings_ledger import REPO, SHA1, SHA2, SHA3, WS, card, run  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    D1, D2, DIAGNOSIS, F1, FIXED_F1, LINKED, REOPENED, SCOPE, SIBLING, authority, bound_row, item, prior_header, repeat_round, sealed,
    BOUND, PANEL, WHOLE, completed_row, target_stamp,
)

GHE = rounds.ChangeScope(REPO, "github", "github.example.com")
LAB = rounds.ChangeScope(REPO, "gitlab", "gitlab.example.com:8443")
ALLOWED = {"allowed": True, "reason": "", "awaiting": None, "limit": False, "decision_id": None}
LIMIT = {**ALLOWED, "allowed": False, "reason": "spent", "limit": True}


class TestRepeatPureCore(unittest.TestCase):
    def test_a_branch_claim_needs_a_non_blank_branch_without_spaces_or_backticks(self):
        self.assertEqual(rounds.branch_claim("wt/a"), ("branch", "wt/a"))
        for bad in ("", None, 7, "wt a", "wt`a"):
            with self.subTest(value=bad):
                self.assertIsNone(rounds.branch_claim(bad))

    def test_a_verify_pin_needs_a_pr_or_local_stamp_in_the_header_whatever_the_run_claims(self):
        meta = {"pr_number": 7, "repo": REPO, "head_sha": SHA1}
        stamped = f"## Factonio Card\n- Pull Request: `{REPO}#7`\n- Expected HEAD SHA: `{SHA1}`\n\n## U\n"
        self.assertEqual(rec.verify_pin(stamped, meta, scope=SCOPE), (("pr", REPO, 7), SHA1))
        repo_only = f"## Factonio Card\n- Repository: `{REPO}` (`/r`)\n- Expected HEAD SHA: `{SHA1}`\n\n## U\n"
        self.assertIsNone(rec.verify_pin(repo_only, meta, scope=SCOPE))

    def test_only_completed_governing_rounds_of_a_lane_are_rejections(self):
        tasks, runs = repeat_round(REOPENED)
        out = rec.governing_rejections(tasks, runs, review_reports(tasks, runs, unit="u1"), unit="u1")
        self.assertEqual(set(out), {(1, "code"), (2, "code")})  # no empty entry for the lane without a Verify Card
        tasks.append({**card("t_v2b", "code", 4, status="running"), "parents": ("t_b2",)})  # no settled run yet
        out = rec.governing_rejections(tasks, runs, review_reports(tasks, runs, unit="u1"), unit="u1")
        self.assertEqual(set(out), {(1, "code")})

    @staticmethod
    def _governing(cid: str, lane: str) -> dict[tuple[int, str], list[object]]:
        """`governing_rejections` after a newer passing Verdict ``cid`` of ``lane`` joins the rejecting round 2."""
        tasks, runs = repeat_round(REOPENED)
        tasks.append({**card(cid, lane, 4, header=target_stamp(7, SHA2, 1)), "parents": ("t_b2",)})
        runs[cid] = [{**run("pass", [], head_sha=SHA2), "id": 14}]
        return rec.governing_rejections(tasks, runs, review_reports(tasks, runs, unit="u1"), unit="u1")

    def test_a_newer_unpaneled_verdict_of_the_lane_alone_governs_its_round(self):
        out = self._governing("t_v2n", "code")
        self.assertEqual((set(out), out[(2, "code")]), ({(1, "code"), (2, "code")}, []))

    def test_each_lane_governs_its_round_apart_from_a_newer_verdict_of_the_other_lane(self):
        out = self._governing("t_h2", "behavior")
        self.assertEqual(set(out), {(1, "code"), (2, "code"), (2, "behavior")})
        self.assertEqual(([r["card_id"] for r in out[(2, "code")]], out[(2, "behavior")]), (["t_v2"], []))



def _damage(board: tuple[list[dict[str, object]], dict[str, list[dict[str, object]]]], card_id: str
            ) -> tuple[list[dict[str, object]], dict[str, list[dict[str, object]]]]:
    tasks, runs = board
    runs[card_id] = [{**r, "metadata": "{"} for r in runs[card_id]]
    return tasks, runs


class TestRepeatEvidencePureCore(unittest.TestCase):
    """`recurrence.repeat_evidence`: unreadable governing records, readable absence and a proven repeat differ."""

    def test_a_damaged_governing_record_is_unavailable_and_names_its_card(self):
        for second, card_id in itertools.product((REOPENED, LINKED), ("t_b1", "t_v1", "t_b2", "t_v2")):
            with self.subTest(via=second is REOPENED, card=card_id):
                out = rec.repeat_evidence(*_damage(repeat_round(second), card_id), unit="u1", scope=SCOPE)
                self.assertEqual((out.status, out.links, out.unreadable), (rec.UNAVAILABLE, [], (card_id,)))
        intact = rec.repeat_evidence(*repeat_round(REOPENED), unit="u1", scope=SCOPE)
        self.assertEqual((intact.status, len(intact.links), intact.unreadable), (rec.REPEAT, 1, ()))

    def test_readable_absence_and_damage_no_claimed_link_depends_on_are_absent(self):
        legacy = {**LINKED, "findings": [dict(SIBLING)]}
        for card_id in ("t_b1", "t_v1"):
            with self.subTest(card=card_id):
                out = rec.repeat_evidence(*_damage(repeat_round(legacy, header=prior_header(linkable=None)), card_id),
                                          unit="u1", scope=SCOPE)
                self.assertEqual((out.status, out.unreadable), (rec.ABSENT, ()))
        unstamped = rec.repeat_evidence(*_damage(repeat_round(REOPENED, header=""), "t_v2"), unit="u1", scope=SCOPE)
        self.assertEqual(unstamped.status, rec.ABSENT)  # a legacy Card whose stamps allow no link
        pending = rec.repeat_evidence(*_damage(repeat_round(REOPENED), "t_v2"), unit="u1", scope=SCOPE,
                                      unfinished=["t_v3"])
        self.assertEqual(pending.status, rec.ABSENT)  # unfinished verification proves nothing yet
        tasks, runs = repeat_round(REOPENED)
        runs["t_b1"] = [{**runs["t_b1"][0], "metadata": json.dumps({"notes": "nothing claimed"})}]
        self.assertEqual(rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE).status, rec.ABSENT)  # readable

    def test_a_governing_run_that_reported_nothing_is_lost_evidence_not_a_readable_absence(self):
        for stored, card_id in itertools.product((None, {}, {"worker_session_id": "s"}, {"head_sha": None, "findings": []}),
                                                 ("t_b1", "t_v1", "t_b2", "t_v2")):
            with self.subTest(stored=stored, card=card_id):
                tasks, runs = repeat_round(REOPENED)
                runs[card_id] = [{**runs[card_id][-1], "metadata": None if stored is None else json.dumps(stored)}]
                out = rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE)
                self.assertEqual((out.status, out.unreadable), (rec.UNAVAILABLE, (card_id,)))
        tasks, runs = repeat_round({"verdict": "reject", "findings": [dict(SIBLING)]}, header="")
        for later, stop in (({}, rec.UNAVAILABLE_EPISODE), ({"verdict": "reject", "findings": []}, None)):
            with self.subTest(newer_review=later):  # an empty newer review never revives the rejection before it
                rerun = {**runs, "t_v2": [*runs["t_v2"], {**run(**later), "id": 14}]}
                self.assertEqual(authority((tasks, rerun)).stop, stop)

    def test_a_claim_pinned_to_a_run_its_source_no_longer_has_is_unavailable(self):
        for second in (REOPENED, LINKED):
            tasks, runs = repeat_round(second)
            if second is REOPENED:
                stamp = rounds.prior_sources_stamp({"t_v1#1": ("11", SHA1)})
                tasks[3] = {**tasks[3], "body": tasks[3]["body"].replace("- Prior findings:", stamp + "- Prior findings:", 1)}
            self.assertEqual(rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE).status, rec.REPEAT)
            other = {**runs["t_v1"][0], "id": 21}
            for held, want in (([other], (rec.UNAVAILABLE, ("t_v1",))), ([*runs["t_v1"], other], (rec.ABSENT, ()))):
                with self.subTest(second=second is REOPENED, runs=[r["id"] for r in held]):
                    out = rec.repeat_evidence(tasks, {**runs, "t_v1": held}, unit="u1", scope=SCOPE)
                    self.assertEqual((out.status, out.unreadable), want)

    def test_a_recorded_panel_member_the_board_lost_is_unreadable_not_absent(self):
        tasks, runs = repeat_round(REOPENED, header=prior_header() + PANEL.format("r2", "openai"))
        peer = {**card("t_v2b", "code", 3, header=target_stamp(7, SHA2, 1) + prior_header() + PANEL.format("r2", "anthropic")),
                "parents": ("t_b2",)}
        full = [*tasks, peer], {**runs, "t_v2b": [{**run("pass", [], prior_findings=[FIXED_F1], head_sha=SHA2), "id": 15}]}
        row = {"decision": rounds.SPAWN_VERIFY, "evidence": {"panel_id": "vp_r2", "panel_lanes": [
            {"verify_code_task_id": "t_v2"}, {"verify_code_task_id": "t_v2b", "verify_behavior_task_id": None}, "x"]}}
        untagged = {**peer, "body": peer["body"].replace(PANEL.format("r2", "anthropic"), "")}
        for name, board, rows, want in (
                ("whole", full, [row], ()), ("gone", (tasks, runs), [row], ("t_v2b",)), ("gone, unrecorded", (tasks, runs), [], ()),
                ("gone, runs kept", (tasks, full[1]), [row], ("t_v2b",)),
                ("another panel", (tasks, runs), [{**row, "evidence": {"panel_id": "vp_r1", "panel_lanes": [{"verify_code_task_id": "t_x"}]}}], ()),
                ("newest in conflict with its record", full, [{**row, "evidence": {**row["evidence"], "panel_id": "vp_r1"}}], ("t_v2", "t_v2b")),
                ("newest panel line lost", ([*tasks, untagged], full[1]), [row], ("t_v2b",)),
                ("panel line lost", ([*tasks[:3], untagged, tasks[3]], full[1]), [row, {**row, "evidence": None}], ("t_v2b",))):
            with self.subTest(peer=name):
                got = authority(board, spawns=rows)
                self.assertEqual((got.stop, got.evidence.unreadable),
                                 (rec.UNAVAILABLE_EPISODE if want else rec.OPEN_EPISODE, want))

    def test_a_claimed_card_missing_from_the_snapshot_is_unavailable(self):
        tasks, runs = repeat_round(REOPENED)
        out = rec.repeat_evidence([t for t in tasks if t["id"] != "t_v1"], runs, unit="u1", scope=SCOPE)
        self.assertEqual((out.status, out.unreadable), (rec.UNAVAILABLE, ("t_v1",)))

    def test_a_done_governing_card_without_run_rows_is_unavailable_but_archival_without_a_run_is_not(self):
        for second, card_id in itertools.product((REOPENED, LINKED), ("t_b1", "t_v1", "t_b2", "t_v2")):
            with self.subTest(via=second is REOPENED, card=card_id):
                tasks, runs = repeat_round(second)
                del runs[card_id]
                out = rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE)
                self.assertEqual((out.status, out.unreadable), (rec.UNAVAILABLE, (card_id,)))
                runs[card_id] = []
                self.assertEqual(rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE).status, rec.UNAVAILABLE)
        for card_id in ("t_b1", "t_v1"):
            with self.subTest(archived=card_id):
                tasks, runs = repeat_round(LINKED)
                tasks = [{**t, "status": "archived"} if t["id"] == card_id else t for t in tasks]
                del runs[card_id]
                out = rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE)
                self.assertEqual((out.status, out.unreadable),
                                 (rec.UNAVAILABLE, ("t_v1",)) if card_id == "t_v1" else (rec.ABSENT, ()))  # its run is pinned
                loose = repeat_round({**LINKED, "findings": [dict(SIBLING)]})
                del loose[1][card_id]
                self.assertEqual(rec.repeat_evidence([{**t, "status": "archived"} if t["id"] == card_id else t for t in loose[0]],
                                                     loose[1], unit="u1", scope=SCOPE).status, rec.ABSENT)

    def test_malformed_stored_link_ids_are_skipped_without_losing_a_valid_sibling(self):
        for bad, sibling in itertools.product(([], ["t_v1#1"], {"id": "t_v1#1"}, 7), (False, True)):
            reopened = {**REOPENED, "prior_findings": [{**REOPENED["prior_findings"][0], "id": bad}]
                        + (list(REOPENED["prior_findings"]) if sibling else [])}
            link = LINKED["findings"][0]
            linked = {**LINKED, "findings": [{**link, "related_prior": {**link["related_prior"], "id": bad}}]
                      + ([link] if sibling else [])}
            for second in (reopened, linked):
                with self.subTest(bad=bad, sibling=sibling, via=second is reopened):
                    out = rec.repeat_evidence(*repeat_round(second), unit="u1", scope=SCOPE)
                    self.assertEqual((out.status, len(out.links)), (rec.REPEAT, 1) if sibling else (rec.ABSENT, 0))

    def test_damage_freezes_every_state_and_restoration_returns_the_same_one(self):
        """Unavailable evidence is never a grant: at the cap, while held, and after an answer."""
        answer = [bound_row(workstream=WS)]
        for card_id, (trigger, rows, cap) in itertools.product(
                ("t_b1", "t_v1", "t_b2", "t_v2"),
                ((None, [], 9), (None, [], 1), (ra.REPEATED_DEFECT, [], 9), (ra.REPEATED_DEFECT, answer, 9))):
            with self.subTest(card=card_id, trigger=trigger, answered=bool(rows), cap=cap):
                state = functools.partial(authority, trigger=trigger, decisions=rows, max_retries=cap)
                intact, bad = state(repeat_round(REOPENED)), state(_damage(repeat_round(REOPENED), card_id))
                held = trigger is not None and not rows
                self.assertEqual((bad.stop, bad.allowed), (rec.PENDING_EPISODE if held else rec.UNAVAILABLE_EPISODE, False))
                self.assertIn(card_id, bad.problem)
                self.assertEqual(intact.problem, "")
                self.assertEqual(intact.stop, None if rows or cap == 1 else
                                 rec.PENDING_EPISODE if held else rec.OPEN_EPISODE)
                self.assertEqual(intact.allowed, bool(rows))

    def test_an_owners_wait_keeps_the_trigger_that_opened_its_episode(self):
        for trigger, (choice, awaiting) in itertools.product(
                (ra.REPEATED_DEFECT, ra.RETRY_LIMIT),
                (("verification_problem", "none"), ("different_approach", "amendment"), ("spec_conflict", "amendment"))):
            with self.subTest(trigger=trigger, choice=choice):
                got = authority(repeat_round(REOPENED), trigger=trigger, decisions=[bound_row(choice=choice, workstream=WS)])
                self.assertEqual((got.stop, got.trigger, got.verdict["awaiting"], got.allowed),
                                 (None, trigger, awaiting, False))

    def test_a_pinned_decision_grants_only_the_run_and_result_it_approved(self):
        held = functools.partial(authority, repeat_round(REOPENED), trigger=ra.REPEATED_DEFECT)
        body = (held().current or {}).get("body")
        result = {"outcome": "complete_fix", "why": "w", "recommendation": "r", "inventory": [item("t_v1#1")], **DIAGNOSIS}
        good = held(decisions=[sealed(bound_row(workstream=WS), body, result)])
        self.assertEqual((good.stop, good.allowed, good.used, good.limit), (None, True, 0, 1))
        self.assertEqual(good.decision["result"]["inventory"], result["inventory"])
        for name, ev, changed in (("another run", {"assessment_run_id": 29}, {}), ("no run", {"assessment_run_id": None}, {}),
                                  ("boolean run", {"assessment_run_id": True}, {}), ("no digest", {"result_sha256": " "}, {}),
                                  ("edited", {}, {"inventory": [{**item("t_v1#1"), "change": "another repair"}]}),
                                  ("diagnosis lost", {}, {"diagnosis": None}), ("edited why", {}, {"why": "x"})):
            with self.subTest(case=name):
                bad = held(decisions=[sealed(bound_row(workstream=WS), body, result, **ev)], **changed)
                self.assertEqual((bad.stop, bad.allowed), (rec.UNAVAILABLE_EPISODE, False))
                self.assertNotEqual(bad.problem, "")

    def test_a_spent_early_repair_stops_at_the_limit_not_for_its_old_trigger(self):
        tasks, runs = repeat_round(REOPENED)
        tasks.append(card("t_b3", "build", 400, header=ra.retry_decision_stamp_line(D1)))
        tasks.append({**card("t_v3", "code", 401, header=target_stamp(7, SHA3, 2)), "parents": ("t_b3",)})
        runs = {**runs, "t_b3": [{**run(repo=REPO, pr_number=7, head_sha=SHA3), "id": 40}],
                "t_v3": [{**run("reject", [SIBLING], head_sha=SHA3), "id": 41}]}
        spent = authority((tasks, runs), trigger=ra.REPEATED_DEFECT, decisions=[bound_row(workstream=WS)])
        self.assertEqual((spent.allowed, spent.verdict["limit"], spent.stop, spent.trigger, spent.used, spent.limit,
                          spent.lifetime), (False, True, None, ra.RETRY_LIMIT, 1, 1, 2))
        for name, changed in (("diagnosis", {"diagnosis": None}), ("inventory", {"inventory": []})):
            with self.subTest(damaged=name):
                bad = authority((tasks, runs), trigger=ra.REPEATED_DEFECT, decisions=[bound_row(workstream=WS)], **changed)
                self.assertEqual((bad.allowed, bad.stop), (False, rec.UNAVAILABLE_EPISODE))
        lost = authority((tasks, runs), decisions=[])  # the Trail no longer shows the decision its Build was stamped with
        self.assertEqual((lost.allowed, lost.stop), (False, rec.UNAVAILABLE_EPISODE))

    def test_an_answer_needs_the_governing_runs_its_episode_recorded(self):
        board = repeat_round(REOPENED)
        records = list(authority(board).evidence.records)
        self.assertEqual({r["card_id"]: r["run_id"] for r in records}, {"t_b1": "10", "t_v1": "11", "t_b2": "12", "t_v2": "13"})
        gone = [{**r, "run_id": "99"} for r in records]
        key, body = ra.assessment_idempotency_key(WS, "u1", "t_b2"), (authority(
            board, trigger=ra.REPEATED_DEFECT).current or {}).get("body")
        for name, (answered, opened), allowed in (
                ("whole", (records, records), True),
                ("shortened answer", (records[:1], records), False), ("emptied answer", ([], records), False),
                ("shortened creation", (records, records[:1]), False), ("both gone", (gone, gone), False),
                ("no hash", ([{k: r[k] for k in ("card_id", "run_id")} for r in records],) * 2, False),
                ("lost creation list", (records, "absent"), False)):
            with self.subTest(case=name):
                facts = {} if opened == "absent" else {"governing": opened}
                spawns = [spawned(**REPEATED, **COUNTS, idempotency_key=key, mandatory=["t_v1#1"], **facts)]
                row = sealed(bound_row(workstream=WS), body, RESULT, governing=answered)
                got = authority(board, trigger=ra.REPEATED_DEFECT, decisions=[row], spawns=spawns)
                self.assertEqual((got.allowed, got.stop), (allowed, None if allowed else rec.UNAVAILABLE_EPISODE))

    def test_every_term_of_an_answer_is_sealed_and_an_original_label_needs_an_original_card(self):
        body = (authority(repeat_round(REOPENED), trigger=ra.REPEATED_DEFECT).current or {}).get("body")
        row = sealed(bound_row(workstream=WS), body, RESULT)
        changes = {"card": {"card_id": "t_x"}, "owner": {"actor": "worker"}, "why": {"why": ""},
                   **{f"evidence {k}": {"evidence": {**row["evidence"], k: v}} for k, v in (
                       ("trigger", "retry_limit"), ("effect", "directed_build"), ("choice", "different_approach"),
                       ("max_retries", 4), ("approval_sha256", None))}}
        for name, change in changes.items():
            with self.subTest(changed=name):
                got = authority(repeat_round(REOPENED), trigger=ra.REPEATED_DEFECT, decisions=[{**row, **change}])
                self.assertEqual((got.allowed, got.stop), (False, rec.UNAVAILABLE_EPISODE))
        for label, held_body in (({"effect": "one_build"}, body.replace(ra.TRIGGER_STAMP + "\n", "")), ({}, body)):
            tasks = [{"id": "t_as", "title": "[assess] u1", "body": held_body}]  # a left-over term, or an early Card
            self.assertIn("terms its schema does not have", " ".join(ra.decision_binding_failures(
                bound_row(workstream=WS, **label), repo={"slug": "acme-svc", "repo": REPO}, workstream=WS, unit="u1",
                tasks=tasks, runs={"t_as": [run(**RESULT)]})))
        key = ra.assessment_idempotency_key(WS, "u1", "t_b2")  # an ordinary Card opened under the newer contract
        newer = spawned(trigger=ra.RETRY_LIMIT, **COUNTS, idempotency_key=key, mandatory=["t_v1#1"], governing=[])
        for spawns, allowed in (([newer], False), ([spawned(idempotency_key=key)], True)):
            got = authority(repeat_round(REOPENED), trigger=ra.RETRY_LIMIT, decisions=[bound_row(workstream=WS)], spawns=spawns)
            self.assertEqual(got.allowed, allowed)

    def test_each_build_is_charged_to_the_decision_its_creation_recorded(self):
        def charge(cid: str, did: str = D1, **row: object) -> dict[str, object]:
            return {"decision": "spawn_build", "card_id": cid, "repo_slug": "acme-svc",
                    "evidence": {"retry_decision_id": did, "unit": "u1"}, **row}
        line = ra.retry_decision_stamp_line(D1)
        for name, stamp, rows, stop in (
                ("stamped and recorded", line, [charge("t_b3")], None), ("never recorded", line, [], None),
                ("stamp lost", "", [charge("t_b3")], rec.UNAVAILABLE_EPISODE),
                ("stamp repeated", line * 2, [], rec.UNAVAILABLE_EPISODE),
                ("stamp malformed", "- Retry decision: `d_x`\n", [], rec.UNAVAILABLE_EPISODE),
                ("another decision", ra.retry_decision_stamp_line(D2), [charge("t_b3")], rec.UNAVAILABLE_EPISODE),
                ("Build gone", line, [charge("t_b3"), charge("t_b4")], rec.UNAVAILABLE_EPISODE),
                ("another Unit's", line, [charge("t_b4", evidence={"retry_decision_id": D1, "unit": "u2"})], None),
                ("another Repository's", line, [charge("t_b4", repo_slug="x")], None),
                ("an older decision's", line, [charge("t_b4", D2)], None), ("an unreadable row", line, ["x"], None),
                ("older Build, this decision doubled", line, [charge("t_b2")], rec.UNAVAILABLE_EPISODE),
                ("older Build, older decision lost", line, [charge("t_b2", D2)], None)):
            with self.subTest(case=name):
                tasks, runs = repeat_round(REOPENED)
                tasks += [card("t_b3", "build", 400, header=stamp),
                          {**card("t_v3", "code", 401, header=target_stamp(7, SHA3, 2)), "parents": ("t_b3",)}]
                runs = {**runs, "t_b3": [{**run(repo=REPO, pr_number=7, head_sha=SHA3), "id": 40}],
                        "t_v3": [{**run("reject", [SIBLING], head_sha=SHA3), "id": 41}]}
                got = authority((tasks, runs), trigger=ra.REPEATED_DEFECT, decisions=[bound_row(workstream=WS)], spawns=rows)
                self.assertEqual((got.allowed, got.stop), (False, stop))

    def test_a_decision_is_foreign_only_when_its_whole_sealed_scope_says_so(self):
        def mine(row: object) -> bool:
            return rec.decides_for(row, repo_slug="acme-svc", workstream=WS, unit="u1")
        original, sealed_row = bound_row(workstream=WS), sealed(bound_row(workstream=WS), "", RESULT)
        other = sealed(bound_row(workstream=WS, unit="u2"), "", RESULT)
        for name, row, want in (("original", original, True), ("sealed", sealed_row, True), ("another Unit", other, False),
                                ("original, another Unit", bound_row(workstream=WS, unit="u2"), False),
                                ("implicit Unit", bound_row(workstream=WS, unit=None), False),
                                ("another Workstream", bound_row(workstream="w2"), False),
                                ("another Repository", bound_row(workstream=WS, repo_slug="x"), False),
                                ("no Repository", bound_row(workstream=WS, repo_slug=" "), True),
                                ("no evidence", {**original, "evidence": None}, True)):
            with self.subTest(case=name):
                self.assertIs(mine(row), want)
        for name, lost in {"unit": {"unit": 7}, "workstream": {"workstream": ""}, "moved": {"unit": "u2"},
                           "moved, label lost": {"unit": "u2", "schema": None}}.items():
            with self.subTest(damaged=name):
                self.assertTrue(mine({**sealed_row, "evidence": {**sealed_row["evidence"], **lost}}))
        self.assertTrue(mine({**other, "evidence": {k: v for k, v in other["evidence"].items() if k != "unit"}}))
        self.assertFalse(mine({**original, "decision": "x"}) or mine("row"))
        self.assertEqual(rec.decision_cards({**sealed_row, "card_id": "t_x"}), {"t_x", "t_as"})
        self.assertEqual(rec.decision_cards({**original, "card_id": "t_x"}), {"t_as"})  # the original contract: its evidence

    def test_a_decision_naming_two_cards_or_another_workstream_grants_nothing_and_keeps_its_card(self):
        body = (authority(repeat_round(REOPENED), trigger=ra.REPEATED_DEFECT).current or {}).get("body")
        row = sealed(bound_row(workstream=WS), body, RESULT)
        elsewhere = {**row, "evidence": {**row["evidence"], "assessment_card_id": "t_v1"}}
        for name, bad in {"evidence names another Card": elsewhere, "stored elsewhere": {**row, "workstream": "w2"}}.items():
            with self.subTest(case=name):
                got = authority(repeat_round(REOPENED), trigger=ra.REPEATED_DEFECT, decisions=[bad])
                self.assertEqual((got.stop, got.granted), (rec.UNAVAILABLE_EPISODE, False))
                self.assertNotEqual(got.problem, "")

    def test_an_unanswered_assessment_keeps_holding_when_its_build_is_lost(self):
        def held(*, build: int = 0, spawns: tuple[object, ...] = (), answered: tuple[str, ...] = (), unit: Optional[str] = "u1",
                 card_kept: bool = True) -> bool:
            tasks, runs = repeat_round(REOPENED)
            tasks = [t for t in tasks if t["id"] != "t_b2"] + ([{"id": "t_as", "created_at": 300}] if card_kept else [])
            tasks += [card("t_b3", "build", build)] if build else []
            s = rec.RetrySnapshot(repo=BOUND["repo"], workstream=WS, unit=unit, max_retries=9, mode=None, tasks=tasks, runs=runs,
                                  keys={"t_as": ra.assessment_idempotency_key(WS, "u1", "t_b2")} if card_kept else {},
                                  decisions=[], spawns=spawns)
            return rec._assessed_build_lost(s, [t for t in tasks if t["id"] in ("t_b1", "t_b3")], answered)
        key = ra.assessment_idempotency_key(WS, "u1", "t_b2")
        row = {**spawned(idempotency_key=key), "ts": "1970-01-01T00:10:00+00:00"}  # second 600
        self.assertTrue(held() and held(spawns=(row,)) and held(card_kept=False, spawns=(row,)))
        self.assertFalse(held(card_kept=False))  # nothing recorded and no Card: no episode
        self.assertFalse(held(answered=("t_as",)) or held(unit="u2") or held(build=250))  # a newer Build at 350 took its place
        self.assertTrue(held(build=150))  # an older one did not
        for at, want in ((499, True), (500, True), (501, False)):  # second 600: unknown order, so it holds
            self.assertIs(held(card_kept=False, spawns=(row,), build=at), want, at)
        self.assertTrue(held(card_kept=False, spawns=({**row, "ts": None},), build=900))
        self.assertFalse(held(card_kept=False, spawns=({**row, "repo_slug": "x"}, "row", {**row, "evidence": None})))

    def test_the_assessed_build_must_still_deliver_the_change_it_was_assessed_on(self):
        def moved(*later: dict[str, Any], **task: Any) -> str:
            tasks, runs = repeat_round(REOPENED)
            records = list(authority((tasks, runs)).evidence.records)
            tasks[2].update(task)
            runs["t_b2"] = [*runs["t_b2"], *({**r, "id": 90 + n} for n, r in enumerate(later))]
            return rec._moved_build(records, rec._Rounds(tasks, runs, "u1", SCOPE))
        self.assertEqual(moved(), "")
        self.assertEqual(moved(run(repo=REPO, pr_number=7, head_sha=SHA3)), "")  # the same Change, whatever its revision
        self.assertIn("another Change", moved(run(repo=REPO, pr_number=8, head_sha=SHA3)))
        self.assertIn("another Change", moved(run(notes="nothing claimed")))
        self.assertIn("not completed", moved(status="running"))
        self.assertIn("not completed", moved({**run(repo=REPO, pr_number=7, head_sha=SHA2), "outcome": "cancelled"}))
        self.assertEqual(rec._moved_build([{"card_id": "t_b1", "run_id": "10"}],
                                          rec._Rounds(*repeat_round(REOPENED), "u1", SCOPE)), "")  # a later Build is the newest

    def test_a_term_that_must_be_withheld_is_named_never_replaced(self):
        """The recorded why and the whole repair arrive as they are worded, or the choice names what would not."""
        self.assertEqual(ra.decision_why(None, "complete_fix", None, {"recommendation": " fix X_NAME.md "}, "t_as", True), "fix X_NAME.md")
        good, ok = item("t_v1#1"), "do it"
        cases: dict[str, tuple[Any, Any, Any, list[str]]] = {  # inventory item, why, hidden, what is withheld
            "safe": (good, ok, ["other.md"], []), "why": (good, "see X_NAME.md", ["x_name.md"], ["why"]),
            "blank why": (good, " ", (), ["why"]), "placeholder why": (good, WITHHELD_BARRIER, (), ["why"]),
            "traversal why": (good, "read ../../private/notes", (), ["why"]), "names unknown": (
                good, ok, None, ["why", *(f"inventory[0].{k}" for k in ("location", "violation", "fix", "finding_ids")), "inventory.finding_ids"]),
            **{key: ({**good, key: "X_NAME.md"}, ok, ["x_name.md"], [f"inventory[0].{key}"]) for key in ("location", "violation", "fix")},
            "partly masked violation": ({**good, "violation": "GET https://example.com fails"}, ok, (), ["inventory[0].violation"]),
            "unsafe fix": ({**good, "fix": "copy /srv/x"}, ok, (), ["inventory[0].fix"]),
            "extra id": (item("t_v1#1", "X_NAME.md"), ok, ["x_name.md"], []),
            "only id": (item("X_NAME.md"), ok, ["x_name.md"], ["inventory[0].finding_ids", "inventory.finding_ids"])}
        for name, (entry, why, hidden, want) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(rc.undeliverable_terms("complete_fix", {"inventory": [entry]}, why, ["t_v1#1"], hidden), want)
                self.assertEqual(rc.undeliverable_terms("different_approach", {"inventory": [entry]}, why, ["t_v1#1"], hidden),
                                 ["why"] if "why" in want else [])
        old = {"id": "t_as", "title": "[assess] Retry limit: u1", "body": "## Factonio Retry Assessment Card\n"}
        for why, want in (("see X_NAME.md", ["why"]), ("read ../../private/notes", []), (ok, [])):  # its original validation
            self.assertEqual(ra.withheld_terms(old, [], "complete_fix", {"inventory": []}, why, ["x_name.md"]), want)

    def test_an_approved_term_that_can_no_longer_be_delivered_freezes_the_grant_not_a_spent_one(self):
        board, facts = repeat_round(REOPENED), {"trigger": ra.REPEATED_DEFECT, "decisions": [{**bound_row(workstream=WS), "why": "see X_NAME.md"}]}
        for restricted, stop in (((), None), (["x_name.md"], rec.UNAVAILABLE_EPISODE), (None, rec.UNAVAILABLE_EPISODE)):
            with self.subTest(restricted=restricted):
                got = authority(board, restricted=restricted, **facts)
                self.assertEqual((got.stop, got.allowed), (stop, stop is None))

    def test_a_grant_waits_for_an_unfinished_verify_card_without_being_spent(self):
        tasks, runs = repeat_round(REOPENED)
        late = {**card("t_v3", "code", 6, status="running"), "parents": ("t_b2",)}
        got = authority(([*tasks, late], runs), trigger=ra.REPEATED_DEFECT, decisions=[bound_row(workstream=WS)])
        self.assertEqual((got.granted, got.allowed, got.unfinished, got.used), (True, False, ("t_v3",), 0))

    def test_at_the_limit_the_newest_build_needs_its_completing_run(self):
        for state, stop in (("intact", None), ("truncated", rec.UNAVAILABLE_EPISODE)):
            tasks, runs = repeat_round({"verdict": "reject", "findings": [dict(SIBLING)]}, header="")
            if state == "truncated":
                runs["t_b2"] = [{**runs["t_b2"][0], "metadata": "{"}]
            self.assertEqual(authority((tasks, runs), max_retries=1).stop, stop)
        for gone in ("t_b2", "t_v2"):  # ``done`` says it completed, never with what
            self.assertEqual(authority((tasks, {**runs, gone: []}), max_retries=1).stop, rec.UNAVAILABLE_EPISODE)

    def test_a_board_that_never_recorded_a_build_run_keeps_the_original_limit(self):
        tasks, runs = repeat_round({"verdict": "reject", "findings": [dict(SIBLING)]}, header="")
        bare = {**runs, "t_b1": [], "t_b2": []}
        made = {"decision": rec.SPAWN_BUILD, "card_id": "t_b2", "repo_slug": "acme-svc", "evidence": {"unit": "u1"}}
        self.assertIsNone(authority((tasks, bare), max_retries=1).stop)
        self.assertEqual(authority((tasks, bare), max_retries=1, spawns=[made]).stop, rec.UNAVAILABLE_EPISODE)

    def test_a_panel_split_over_two_rounds_proves_neither(self):
        def board(parent: str, panel: str) -> rec.RepeatEvidence:
            tasks, runs = repeat_round(REOPENED)
            tasks[1]["body"] = tasks[1]["body"].replace("\n## Unit", PANEL.format("p1", "openai") + "\n## Unit")
            tasks.append({**card("t_v1b", "code", 1, header=target_stamp(7, SHA1, 0) + PANEL.format(panel, "anthropic")),
                          "parents": (parent,)})
            runs["t_v1b"] = [{**run("pass", [], head_sha=SHA1), "id": 14}]
            return rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE)
        self.assertEqual([board("t_b1", "p1").status, board("t_b2", "p1").status, board("t_b2", "p2").status],
                         [rec.REPEAT, rec.ABSENT, rec.REPEAT])

    def test_only_the_governing_panel_is_contradicted_by_its_members_wherever_they_are_filed(self):
        def board(tag: str, *, unit: str = "u1", lane: str = "code", parent: str = "t_b1", stamped: str = "x") -> rec.RepeatEvidence:
            tasks, runs = repeat_round(REOPENED)
            tasks[1]["body"] = str(tasks[1]["body"]).replace("\n## Unit", PANEL.format(stamped, "openai") + "\n## Unit", 1)
            tasks.insert(1, {**card("t_p", lane, 0, unit=unit, header=target_stamp(7, SHA1, 0) + PANEL.format(tag, "anthropic")),
                             "parents": (parent,)})
            runs["t_p"] = [{**run("pass", [], head_sha=SHA1), "id": 9}]
            return rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE)
        self.assertEqual(board("x").status, rec.REPEAT)
        self.assertEqual(board("x", unit="u2").status, rec.ABSENT)
        self.assertEqual(board("x", parent="t_b2").status, rec.ABSENT)
        for history in (board("y", unit="u2"), board("y", parent="t_b2"), board("x", unit="u2", lane="behavior")):
            self.assertEqual(history.status, rec.REPEAT)

    def test_an_unindexed_card_holds_the_newest_build_unless_another_scope_or_build_is_newer(self):
        def held(changed: Optional[dict[str, Any]] = None, *, label: str = "", edit: tuple[str, str] = ("", ""), key: str = ""
                 ) -> rec.RetryAuthority:
            body = (f"## Factonio Retry Assessment Card\n- Repository: `{REPO}` (`/r`)\n- Workstream: `{WS}`\n- Unit: `u1`\n"
                    f"{label}\n## A\n").replace(*edit)
            tasks, runs = repeat_round({**REOPENED, "prior_findings": []})
            tasks.append({"id": "t_as", "status": "done", "title": "[assess] u1", "skills": json.dumps([ra.ASSESS_SKILL]),
                          "body": body, "created_at": 300, **(changed or {})})
            return rec.retry_authority(rec.RetrySnapshot(
                repo=BOUND["repo"], workstream=WS, unit="u1", max_retries=9, mode=None, tasks=tasks,
                runs={**runs, "t_as": [{**run(), "id": 30}]}, keys={"t_as": key} if key else {}, decisions=(), spawns=()), None)
        original = held()
        self.assertEqual((original.stop, (original.current or {}).get("id")), (rec.PENDING_EPISODE, "t_as"))
        new = {"label": f"{ra.GOVERNING_LABEL} `x`\n"}, {"label": ra.TRIGGER_STAMP + "\n"}, {"key": "retry-assessment:other"}, \
            {"edit": (f"- Repository: `{REPO}` (`/r`)\n", ""), "label": ra.TRIGGER_STAMP + "\n"}
        for kw in new:
            with self.subTest(**kw):
                self.assertEqual((held(**kw).stop, held(**kw).current), (rec.INCONSISTENT_EPISODE, None))
        for kw in ({"changed": {"created_at": 1}}, {"edit": ("`u1`", "`u2`")}, {"edit": (REPO, "other/other")},
                   {"edit": (f"`{WS}`", "`other-ws`")}, {"changed": {"title": "[build] u1", "skills": "[]", "created_at": 1}}):
            with self.subTest(**kw):
                self.assertIsNone(held(**kw).stop)

    def test_only_a_completed_matching_rejection_of_the_newest_build_is_a_new_one(self):
        def rejected(change: object = None, *, unfinished: tuple[str, ...] = (), **verdict: object) -> bool:
            tasks, runs = repeat_round({**REOPENED, **verdict})
            if callable(change):
                change(tasks, runs)
            return rec.newest_build_rejected(rec._Rounds(tasks, runs, "u1", SCOPE), tasks, "u1", unfinished)
        self.assertTrue(rejected())
        for alias in ("fail", "block", "changes_requested"):
            self.assertTrue(rejected(verdict=alias))
        self.assertTrue(rejected(lambda t, _r: t[2].update(status="archived")))  # archiving keeps a completed Build
        for name, change in {
                "Build running": lambda t, _r: t[2].update(status="running"),
                "Build interrupted": lambda _t, r: r["t_b2"][0].update(outcome="reclaimed"),
                "Verify interrupted": lambda t, r: (t[3].update(status="archived"), r["t_v2"][0].update(outcome="reclaimed")),
                "unlinked": lambda t, _r: t[3].update(parents=()),
                "a parent of unknown phase": lambda t, _r: t[3].update(parents=("t_b2", "t_gone")), "two Builds": lambda t, _r: t[3].update(parents=("t_b1", "t_b2")),
                "stale": lambda _t, r: r["t_v2"][0].update(run("reject", [], head_sha=SHA1)),
                "no Verify": lambda t, _r: t.pop(3)}.items():
            with self.subTest(case=name):
                self.assertFalse(rejected(change))
        self.assertFalse(rejected(unfinished=("t_v9",)))
        for verdict in ("pass", "inconclusive"):
            self.assertFalse(rejected(verdict=verdict))

    def test_the_newest_round_must_decode_whatever_it_links(self):
        independent = {**LINKED, "findings": [dict(SIBLING)]}
        for card_id, stop in (("t_b2", rec.UNAVAILABLE_EPISODE), ("t_v2", rec.UNAVAILABLE_EPISODE), ("t_b1", None), ("t_v1", None)):
            for cap in (1, 9):
                with self.subTest(card=card_id, cap=cap):
                    got = authority(_damage(repeat_round(independent, header=prior_header(linkable=None)), card_id), max_retries=cap)
                    self.assertEqual((got.stop, got.allowed), (stop, stop is None and cap == 9))

    def test_an_unreadable_newer_report_freezes_an_answered_repair(self):
        body = (authority(repeat_round(REOPENED), trigger=ra.REPEATED_DEFECT).current or {}).get("body")
        row = sealed(bound_row(workstream=WS), body, RESULT)
        for meta, allowed in ((json.dumps({"verdict": "pass", "head_sha": SHA2}), True), ("{", False)):
            tasks, runs = repeat_round(REOPENED)
            runs["t_v2"] = [*runs["t_v2"], {**run("pass", [], head_sha=SHA2), "id": 99, "metadata": meta}]
            got = authority((tasks, runs), trigger=ra.REPEATED_DEFECT, decisions=[row])
            self.assertEqual((got.allowed, got.stop), (allowed, None if allowed else rec.UNAVAILABLE_EPISODE))
            self.assertEqual("t_v2" in got.problem, not allowed)

    def test_the_assessor_is_told_the_host_only_when_it_is_not_the_forges_own(self):
        for forge, host, want in (("github", "github.com", "gh pr diff 7"), ("gitlab", "gitlab.com", "glab mr diff 7"),
                                  ("github", "ghe.example:8443", "GH_HOST=ghe.example:8443 gh pr diff 7"),
                                  ("gitlab", "gl.example", "GITLAB_HOST=gl.example glab mr diff 7")):
            got = rec.change_diff_command({"repo": REPO, "number": 7}, None, forge=forge, repo_path="/r",
                                          default_branch="main", host=host)
            self.assertTrue(got.startswith(want), (host, got))

    def test_every_rejecting_verdict_word_proves_a_repeat(self):
        for alias in ("reject", "fail", "block", "changes_requested"):
            tasks, runs = repeat_round({**REOPENED, "verdict": alias})
            runs["t_v1"] = [{**run(alias, [F1], head_sha=SHA1), "id": 11}]
            self.assertEqual(rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE).status, rec.REPEAT, alias)

    def test_one_restricted_name_is_hidden_in_every_report(self):
        tasks, runs = repeat_round(REOPENED)
        runs["t_b1"] = [{**run(notes="see holdout/u1/SYNTHETIC_NAME.md"), "id": 10}]
        names = rec.report_names(tasks, runs, "u1", [])
        self.assertIn("synthetic_name.md", names or ())
        runs["t_b2"] = [{**runs["t_b2"][0], "metadata": "holdout/u1/SYNTHETIC_CUT.md {"}]  # also a report that is cut
        self.assertIn("synthetic_cut.md", rec.report_names(tasks, runs, "u1", []) or ())
        self.assertIsNone(rec.report_names(tasks, runs, "u1", None))
        self.assertEqual(rec.report_names(tasks, runs, "u2", []), frozenset())

    def test_a_build_under_a_decision_counts_in_its_own_allowance(self):
        stamped = card("t_b3", "build", 5, header=ra.retry_decision_stamp_line(D1))
        amend = {"id": D1, "choice": "different_approach"}
        first = ra.next_build_budget([card("t_b1", "build", 0)], {}, 1, amend, "feature", 2)
        self.assertEqual(first, f"Build 1 under decision {D1}: 0 of 1 Retry used, 1 remaining (Retry 2 over the Unit's lifetime)")
        self.assertIn("Build 2 under decision", ra.next_build_budget([stamped], {}, 1, amend, "quick", 3))
        self.assertIn("1 of 1 Retry used, 0 remaining", ra.next_build_budget([stamped], {}, 1, amend, "quick", 3))
        self.assertEqual(ra.next_build_budget([], {}, 1, {**amend, "choice": "complete_fix"}, None, 2),
                         f"the one Build decision {D1} allows (Retry 2 over the Unit's lifetime)")

    def test_only_an_earlier_attempts_claims_are_reported_as_not_shown(self):
        claim = [{"finding_ids": ["t_v1#1"], "scope": "OLD", "proof": "OLD"}]
        old, final, new = run(corrections=claim), run(notes="done"), run(corrections=[{**claim[0], "scope": "NEW"}])
        for name, runs, needle, hidden in (("superseded", [old, final], rec.SUPERSEDED_CLAIMS, "OLD"),
                                           ("absent", [final], "no correction report recorded\n", "earlier attempt"),
                                           ("current", [old, new], '"NEW"', "earlier attempt"),
                                           ("unfinished", [new, {**new, "outcome": "reclaimed"}], rec.SUPERSEDED_CLAIMS, "NEW")):
            with self.subTest(case=name):
                text = rec.render_recurrence([], [("t_b2", runs)], [], known_ids={"t_v1#1"})
                self.assertIn(needle, text)
                self.assertNotIn(hidden, text)

    def test_recorded_assessments_and_the_current_card_are_facts_never_a_search(self):
        key = ra.assessment_idempotency_key("ws", "u1", "t_b2")
        rows = [{"decision": ra.SPAWN_ASSESSMENT, "card_id": "t_as", "evidence": {"idempotency_key": key}},
                {"decision": ra.SPAWN_ASSESSMENT, "card_id": "t_x", "evidence": {"idempotency_key": key + "0"}},
                {"decision": "spawn_build", "card_id": "t_y", "evidence": {"idempotency_key": key}},
                {"decision": ra.SPAWN_ASSESSMENT, "card_id": "t_z", "evidence": None}, "row"]
        self.assertEqual(ra.recorded_assessments(rows, key), ["t_as"])
        mine = {"id": "t_as", "title": "[assess] u1", "skills": f'["{ra.ASSESS_SKILL}"]',
                "body": f"## Factonio Retry Assessment Card\n- Repository: `{REPO}` (`/r`)\n- Workstream: `ws`\n"
                        "- Unit: `u1`\n\n## A\n"}
        scope = {"key": key, "repo": {"slug": "acme-svc", "repo": REPO}, "workstream": "ws", "unit": "u1"}
        self.assertEqual(ra.current_assessment(mine, spawns=[], **scope), (mine, True))
        self.assertEqual(ra.current_assessment(mine, spawns=[spawned()], **scope), (mine, True))
        self.assertEqual(ra.current_assessment(None, spawns=[], **scope), (None, True))  # genuine absence
        self.assertEqual(ra.current_assessment(None, spawns=[spawned()], **scope), (None, False))  # lost Card or key
        for other in ({**mine, "title": "[define] u1", "skills": "[]"}, {**mine, "body": mine["body"].replace("- Unit: `u1`\n", "")}):
            self.assertEqual(ra.current_assessment(other, spawns=[], **scope), (None, False))
        self.assertEqual(ra.current_assessment(mine, spawns=[], **{**scope, "unit": "u2"}), (None, False))
        self.assertEqual(ra.current_assessment(mine, spawns=[spawned(trigger=ra.REPEATED_DEFECT)], **scope),
                         (None, False))  # the stamp its creation recorded is lost: no ordinary assessment


def spawned(card_id: str = "t_as", slug: str = "acme-svc", **evidence: object) -> dict[str, object]:
    """The creation record of assessment ``card_id`` of `u1`'s Build ``t_b2`` as written before early assessments; with a
    ``trigger``, a whole one of the newer contract."""
    if "trigger" in evidence:
        evidence = {**WHOLE, "governing": None, "mandatory": [], **evidence}
    return {"decision": ra.SPAWN_ASSESSMENT, "card_id": card_id, "repo_slug": slug,
            "evidence": {"idempotency_key": KEY, "newest_build_id": "t_b2", "unit": "u1", **evidence}}


KEY = ra.assessment_idempotency_key("ws", "u1", "t_b2")
COUNTS = {"retries_used": 1, "max_retries": 3}
REPEATED = {"trigger": ra.REPEATED_DEFECT, "repeats": [{"lane": "code"}]}
RESULT = {"outcome": "complete_fix", "why": "w", "recommendation": "r", "inventory": [item("t_v1#1")], **DIAGNOSIS}


class TestBoundCompletionCore(unittest.TestCase):
    """What a completion record binds, and which Builds an answered assessment accounts for."""

    OWN = [{"card_id": "t_as", "repo_slug": "acme-svc", "evidence": {"trigger": "retry_limit"}}]

    def test_only_the_recorded_run_result_and_creation_are_proven(self):
        row = completed_row("r1", self.OWN)
        ok = ("t_as", 30, "r1", self.OWN, [row])
        self.assertEqual(rounds.completion_problem(*ok), "")
        self.assertEqual(rounds.completion_problem(*ok[:4], [completed_row("r0", self.OWN, run_id=29), row]), "")
        for name, args in {"result": ("t_as", 30, "r2", self.OWN, [row]), "creation": ("t_as", 30, "r1", [], [row]),
                           "seal": (*ok[:4], [{**row, "evidence": {**row["evidence"], "completion_sha256": "x"}}]),
                           "a second one": (*ok[:4], [row, completed_row("r2", self.OWN)])}.items():
            with self.subTest(changed=name):
                self.assertIn("no longer holds", rounds.completion_problem(*args))
        for name, rows in {"none": [], "another Card": [{**row, "card_id": "t_x"}],
                           "another run": [completed_row("r1", self.OWN, run_id=29)]}.items():
            with self.subTest(recorded=name):
                self.assertIn("never recorded", rounds.completion_problem(*ok[:4], rows))

    def test_a_completion_counts_only_as_this_repositorys_trusted_successful_one(self):
        row, args = completed_row("r1", self.OWN), ("t_as", 30, "r1", self.OWN)
        for changed in ({"repo_slug": "other"}, {"repo_slug": ""}, {"actor": "worker"}, {"actor": None}, {"result": "failed"},
                        {"result": ""}, {"evidence": None}, {"evidence": {**row["evidence"], "assessment_run_id": "30"}}):
            with self.subTest(changed=changed):
                self.assertIn("no longer holds", rounds.completion_problem(*args, [{**row, **changed}]))
                earlier = completed_row("r0", self.OWN, run_id=29)  # what the Card completed before must not contradict it
                self.assertIn("no longer holds", rounds.completion_problem(*args, [{**earlier, **changed}, row]))

    def test_a_recorded_newer_completion_supersedes_whatever_the_board_still_holds(self):
        rows = [completed_row("r1", self.OWN), completed_row("r2", self.OWN, run_id=31), "row"]
        self.assertEqual([rounds.later_completion("t_as", n, rows) for n in (29, 30, 31, 32, None)], [31, 31, None, None, None])
        self.assertIsNone(rounds.later_completion("t_x", 30, rows))
        self.assertIsNone(rounds.later_completion("t_as", 30, [{**rows[1], "evidence": None}]))  # type: ignore[dict-item]

    def test_every_build_after_the_assessed_one_is_accounted_for(self):
        def build(cid: str, stamp: Optional[str], lost: bool = False) -> rounds.Charged:
            return rounds.Charged(cid, "", stamp, lost)

        def spawned_row(cid: str, unit: str = "u1") -> dict[str, Any]:
            return {"decision": rounds.SPAWN_BUILD, "card_id": cid, "repo_slug": "acme-svc", "evidence": {"unit": unit}}
        old, one, two = build("t_b1", None, True), build("t_b3", D1), build("t_b4", D1)
        before, after = [spawned_row("t_b0"), *self.OWN], [spawned_row("t_b3"), spawned_row("t_x", "u2")]
        cases: dict[str, tuple[list[rounds.Charged], list[Any], str]] = {
            "none yet": ([old], before, ""), "all charged": ([old, one, two], before + after, ""),
            "assessed gone": ([one], before, "t_b1, which the assessment"),
            "unstamped": ([old, build("t_b3", None), two], before, "which decision Build t_b3"),
            "another decision": ([old, one, build("t_b4", D2)], before, "which decision Build t_b4"),
            "runs lost": ([old, build("t_b3", D1, True)], before, "the runs of Build t_b3"),
            "recorded, gone": ([old, two], before + after, "Build t_b3, created after")}
        for name, (builds, rows, want) in cases.items():
            with self.subTest(case=name):
                got = rounds.interval_problem(builds, rows, D1, assessed="t_b1", opened="t_as", repo_slug="acme-svc", unit="u1")
                self.assertTrue(got.startswith(want) or want in got if want else got == "", got)

    def test_unsafe_terms_name_the_field_never_the_value(self):
        safe = {"recommendation": "close it with </b> or GET /v2/units", "inventory": [item("t_v1#1", fix="wrap in <b>x</b>")]}
        self.assertEqual(rc.unsafe_term_failures(safe, {"t_v1#1"}), [])
        self.assertEqual(len(rc.unsafe_term_failures(safe, {"t_v2#1"})), 1)  # another Unit's or an invented id
        for key, value in {"location": "https://example.com", "fix": "see ../secret-notes", "finding_ids": ["t_foreign#9"]}.items():
            found = rc.unsafe_term_failures({"inventory": [item("t_v1#1"), {**item("t_v1#1"), key: value}]}, {"t_v1#1"})
            self.assertEqual([f.split(" ")[0] for f in found], [f"metadata.inventory[1].{key}"])
            self.assertNotIn(str(value), found[0])
        for text in ("</etc/passwd>", "copy </b/c>", "a\n/srv/x"):
            self.assertEqual(len(rc.unsafe_term_failures({"recommendation": text}, ())), 1, text)


class TestCreationRecordPureCore(unittest.TestCase):
    """`retry_assessment.creation_agrees`: the header and the append-only creation record state one episode."""

    def agrees(self, stamp: str, rows: list[Any], *, title: str = "[assess] Retry limit: u1",
               key: Optional[str] = KEY, governing: Optional[str] = None) -> bool:
        """``governing``: the header's evidence line (``None``: the one the newer of ``rows`` were created with)."""
        if governing is None:
            newer = any("trigger" in (r["evidence"] or {}) for r in rows if isinstance(r, dict) and "evidence" in r)
            governing = f"{ra.GOVERNING_LABEL} `{rounds.sealed_digest(None)}`\n" if newer else ""
        stamp += governing
        body = (f"## Factonio Retry Assessment Card\n- Repository: `{REPO}` (`/r`)\n- Workstream: `ws`\n- Unit: `u1`\n"
                f"{stamp}- Retry assessment: retries 1 of 3\n\n## A\n{ra.TRIGGER_STAMP}\n")
        return ra.creation_agrees({"id": "t_as", "title": title, "body": body}, rows, repo_slug="acme-svc", key=key)

    def test_only_the_recorded_trigger_matches_its_header(self):
        stamp, other = ra.TRIGGER_STAMP + "\n", "- Assessment trigger: `retry_limit`\n"
        limit, legacy = spawned(trigger=ra.RETRY_LIMIT), spawned()
        for row, repeated in ((spawned(**REPEATED), True), (limit, False), (legacy, False)):
            with self.subTest(row=row):
                self.assertEqual(self.agrees(stamp, [row]), repeated)
                self.assertEqual(self.agrees("", [row]), not repeated)
                for bad in (other, stamp + other, stamp + stamp, "- Assessment trigger:\n"):
                    self.assertFalse(self.agrees(bad, [row]))

    def test_a_record_of_another_episode_or_an_unreadable_one_agrees_with_no_trigger(self):
        good = spawned(**REPEATED)
        evidence = dict(REPEATED, idempotency_key=KEY, newest_build_id="t_b2")
        bad = {"slug": spawned(slug="other", **REPEATED), "evidence": {**good, "evidence": None},
               "empty": {**good, "evidence": {}}, "build": spawned(**REPEATED, newest_build_id="t_b1"),
               "key": spawned(**REPEATED, idempotency_key=ra.assessment_idempotency_key("ws", "u2", "t_b2")),
               "trigger": spawned(**{**REPEATED, "trigger": "x"}), "null": spawned(**{**REPEATED, "trigger": None}),
               "lost trigger": {**good, "evidence": {k: v for k, v in evidence.items() if k != "trigger"}},
               "limit with repeats": spawned(**{**REPEATED, "trigger": ra.RETRY_LIMIT})}
        for name, row in bad.items():
            for stamp in (ra.TRIGGER_STAMP + "\n", ""):
                with self.subTest(damaged=name, stamp=stamp):
                    self.assertFalse(self.agrees(stamp, [row]))
                    self.assertFalse(self.agrees(stamp, [good, row]))
        older = spawned(**REPEATED, idempotency_key=ra.assessment_idempotency_key("ws", "u1", "t_b1"),
                        newest_build_id="t_b1")
        self.assertFalse(self.agrees(ra.TRIGGER_STAMP + "\n", [older]))  # a whole record of an older Build
        self.assertTrue(self.agrees(ra.TRIGGER_STAMP + "\n", [older], key=None))  # its Card's key was not read
        self.assertFalse(self.agrees(ra.TRIGGER_STAMP + "\n", [good], key=""))  # the Card lost its key

    def test_an_unrecorded_card_stands_on_its_header_unless_its_title_or_key_contradicts_it(self):
        stamp, repeat = ra.TRIGGER_STAMP + "\n", "[assess] Repeated defect: u1"
        unrelated: list[object] = ["row", {**spawned(), "decision": "spawn_build"}]
        for title, stamped, want in (("[assess] Retry limit: u1", "", True), ("[assess] Retry limit: u1", stamp, False),
                                     (repeat, stamp, False), (repeat, "", False)):
            with self.subTest(title=title, stamped=stamped):
                self.assertEqual(self.agrees(stamped, unrelated, title=title), want)
        self.assertFalse(self.agrees("", [spawned("t_other")]))  # its key was another Card's
        self.assertTrue(self.agrees("", [spawned("t_other")], key=None))

    def test_the_header_and_the_record_state_the_same_unit_and_opening_runs(self):
        stamp, runs = ra.TRIGGER_STAMP + "\n", [{"card_id": "t_b1"}, {"card_id": "t_v1"}]
        line = f"{ra.GOVERNING_LABEL} `{rounds.sealed_digest(runs)}`\n"
        self.assertTrue(self.agrees(stamp, [spawned(**REPEATED, governing=runs)], governing=line))
        for name, (facts, governing) in {
                "another Unit": ({"unit": "u2"}, line), "no Unit": ({"unit": None}, line), "shortened": ({"governing": runs[1:]}, line),
                "emptied": ({"governing": []}, line), "line lost": ({}, ""), "line repeated": ({}, line * 2)}.items():
            with self.subTest(case=name):
                self.assertFalse(self.agrees(stamp, [spawned(**{**REPEATED, "governing": runs, **facts})], governing=governing))
        header = f"## Factonio Retry Assessment Card\n{line}\n## A\n"  # what a lost record is verified by
        self.assertEqual([rounds.opened_on(header, r) for r in (runs, runs[1:], [], None)], [True, False, False, False])
        self.assertTrue(rounds.opened_on("## Factonio Retry Assessment Card\n\n## A\n", runs))  # an original Card states none
        self.assertTrue(self.agrees("", [spawned("t_older"), spawned()]))  # two Cards of one key, both recorded

    def test_an_answer_is_usable_only_while_its_own_card_agrees_with_its_creation(self):
        key = ra.assessment_idempotency_key(WS, "u1", "t_b2")
        for trigger, recorded in itertools.product((ra.REPEATED_DEFECT, ra.RETRY_LIMIT), (ra.REPEATED_DEFECT, None)):
            with self.subTest(trigger=trigger, recorded=recorded):
                facts = {**REPEATED, **COUNTS, "mandatory": ["t_v1#1"], "governing": []} if recorded else {}
                got = authority(repeat_round(REOPENED), trigger=trigger, decisions=[bound_row(workstream=WS)],
                                spawns=[spawned(**facts, idempotency_key=key)])
                agrees = (trigger == ra.REPEATED_DEFECT) == bool(recorded)
                self.assertEqual((got.stop, got.allowed), (None, True) if agrees else (rec.INCONSISTENT_EPISODE, False))


class TestNamedIdentityPureCore(unittest.TestCase):
    """`rounds.named_identities`: a line naming an identity is a claim however it is written."""

    def test_every_spelling_of_an_identity_line_counts_and_other_labels_do_not(self):
        for line in ("- Repository: `a/b`", "  - Repository: `a/b`", "\t* repository : a/b", "Repository: a/b", "+ REPOSITORY:"):
            self.assertEqual(rounds.named_identities(f"## H\n{line}\n"), ["repository"], line)
        self.assertEqual(rounds.named_identities("## H\n- Workstream Mode: `quick`\n- Units: 2\n- Note: Unit: x\n"), [])
        self.assertEqual(rounds.named_identities("- Amendment: `a`\n- Amendment for decision: `d`\n"),
                         ["amendment", "amendment for decision"])
        self.assertTrue(rounds.one_identity("- Unit: `a`\n- Workstream: `b`\n"))
        self.assertFalse(rounds.one_identity("- Unit: `a`\n - unit: `a`\n"))

    def test_an_amendment_binds_only_with_each_identity_named_once_and_as_asked(self):
        def failures(lines: str = "", unit: Optional[str] = "u1", repo: Optional[str] = REPO) -> list[str]:
            stamp = f"- Unit: `{unit}`\n" if unit else ""
            body = f"## Factonio Define Card\n{lines}- Workstream: `{WS}`\n{stamp}{ra.amendment_stamp_lines('spec_conflict', D1, None)}\n## B\n"
            return ra.amendment_binding_failures({"id": "t_am", "title": "[define] x", "skills": "[]", "body": body}, workstream=WS,
                                                 unit=unit, reason="spec_conflict", decision_id=D1, repo=repo)
        own = f"- Repository: `{REPO}` (`/r`)\n"
        for good in (failures(), failures(own), failures(own, None), failures("- Repository: `other/other`\n", repo=None)):
            self.assertEqual(good, [])
        for bad in (failures(" - Repository: `other/other`\n"), failures(own + "  - Repository: `other/other`\n", repo=None),
                    failures(own + own), failures("  - Unit: `u2`\n", None), failures("  - Workstream: `x`\n")):
            self.assertNotEqual(bad, [])


class TestTargetScopePureCore(unittest.TestCase):
    """Forge, host with port, Repository, Change number and local base bind a round; nothing is preferred."""

    def test_url_claims_carry_their_forge_and_host(self):
        self.assertEqual(rounds._url_claims(f"https://github.example.com/{REPO}/pull/7"),
                         {("pr", REPO, 7), ("forge", "github", "github.example.com")})
        self.assertEqual(rounds._url_claims("https://gitlab.example.com:8443/g/sub/r/-/merge_requests/3"),
                         {("pr", "g/sub/r", 3), ("forge", "gitlab", "gitlab.example.com:8443")})
        for bad in ("https://github.com/g/sub/r/pull/7", f"http://github.com/{REPO}/pull/7", "#7", 7, None,
                    f"https://github.com/{REPO}/pull/0", f"https://GitHub.com/{REPO}/pull/7"):
            with self.subTest(url=bad):
                self.assertIsNone(rounds._url_claims(bad))

    def test_a_pin_needs_the_registered_forge_and_host(self):
        def pin(scope: rounds.ChangeScope, url: str) -> object:
            return rounds.pin_of(rounds._url_claims(url) | {("head", SHA1)}, scope)
        self.assertEqual(pin(SCOPE, f"https://github.com/{REPO}/pull/7"), (("pr", REPO, 7), SHA1))
        self.assertEqual(pin(GHE, f"https://github.example.com/{REPO}/pull/7"), (("pr", REPO, 7), SHA1))
        self.assertEqual(pin(LAB, f"https://gitlab.example.com:8443/{REPO}/-/merge_requests/7"),
                         (("pr", REPO, 7), SHA1))
        for scope, url in ((SCOPE, f"https://gitlab.com/{REPO}/-/merge_requests/7"),
                           (SCOPE, f"https://github.example.com/{REPO}/pull/7"),
                           (LAB, f"https://gitlab.example.com/{REPO}/-/merge_requests/7"),
                           (LAB, f"https://gitlab.example.com:9443/{REPO}/-/merge_requests/7")):
            with self.subTest(scope=scope, url=url):
                self.assertIsNone(pin(scope, url))
        self.assertIsNone(rounds.pin_of({("pr", REPO, 7), ("head", SHA1)}, None))

    def test_a_local_pin_needs_exactly_one_branch_and_base(self):
        local = {("local",), ("branch", "wt/a"), ("head", SHA1)}
        self.assertEqual(rounds.pin_of(local | {("base", "main")}, SCOPE), (("local", "wt/a", "main"), SHA1))
        self.assertIsNone(rounds.pin_of(local, SCOPE))
        self.assertIsNone(rounds.pin_of(local | {("base", "main"), ("base", "dev")}, SCOPE))
        one, two = (("local", "wt/a", "main"), SHA1), (("local", "wt/b", "main"), SHA2)
        self.assertTrue(rounds.same_change(one, two))
        self.assertFalse(rounds.same_change(one, (("local", "wt/b", "dev"), SHA2)))
        header = rounds.header_claims("- Local branch target: `wt/a` (base=`main`, head=`" + SHA1 + "`)")
        self.assertIn(("base", "main"), header or set())
        self.assertIsNone(rounds.header_claims("- Local branch target: `wt/a` (base=`ma in`, head=`" + SHA1 + "`)"))
        self.assertEqual(rounds.header_claims("- Target base branch: `dev`"), {("base", "dev")})
        for bad in ("- Target base branch: `d ev`", "- Target base branch: dev", f"- Pull Request: `{REPO}#{'1' * 5000}`"):
            self.assertIsNone(rounds.header_claims(bad))

    def test_a_round_completed_only_without_a_contradicting_newest_run(self):
        done, other = run(), {**run(), "outcome": "cancelled"}
        for status, runs, want in (("done", None, True), ("done", [], True), ("done", [other, done], True), ("done", [done, other], False),
                                   ("archived", [done], True), ("archived", [], False), ("running", [done], False)):
            with self.subTest(status=status, runs=runs):
                self.assertIs(rounds.completed_round({"status": status}, runs), want)

    def test_run_claims_and_the_completing_run_alone_pin_a_build(self):
        self.assertEqual(rounds.run_claims({"branch": "wt/a", "base_branch": "main", "head_sha": SHA1}),
                         {("branch", "wt/a"), ("base", "main"), ("head", SHA1)})
        self.assertEqual(rounds.run_claims({"branch": None, "base_branch": None}), set())
        for bad in ({"head_sha": None}, {"base_branch": "a b"}, {"repo": " x"}, {"pr_number": 7},
                    {"repo": REPO, "pr_number": True}, {"published_pr": "#7"}):
            with self.subTest(meta=bad):
                self.assertIsNone(rounds.run_claims(bad))
        build = {**card("t_b", "build", 0)}
        stale_then_local = [run(repo=REPO, pr_number=7, head_sha=SHA1), run(branch="wt/a", base_branch="main",
                                                                             head_sha=SHA2)]
        self.assertEqual(rec.build_pin(build, stale_then_local, scope=SCOPE), (("local", "wt/a", "main"), SHA2))
        self.assertIsNone(rec.build_pin(build, [run(branch="wt/a", base_branch="main", head_sha=SHA2),
                                                {"metadata": "{", "outcome": "completed"}], scope=SCOPE))

    def test_the_completing_change_comes_only_from_agreeing_well_formed_claims(self):
        def change(*runs: dict[str, object], header: str = "", scope: Optional[rounds.ChangeScope] = SCOPE) -> object:
            return rec.completing_change(card("t_b", "build", 0, header=header), list(runs), scope=scope,
                                         default_branch="trunk")
        url, stale = f"https://github.com/{REPO}/pull/7", run(repo=REPO, pr_number=6, head_sha=SHA1)
        numbered = ({"repo": REPO, "number": 7}, None)
        self.assertEqual(change(stale, run(published_pr=url)), numbered)  # a URL alone, no head needed
        self.assertEqual(change(stale, run(branch="wt/a", head_sha=SHA2)),
                         (None, {"branch": "wt/a", "base_branch": "trunk", "head_sha": SHA2}))
        self.assertEqual(change(run(branch="wt/a", base_branch="dev", head_sha=SHA2)),
                         (None, {"branch": "wt/a", "base_branch": "dev", "head_sha": SHA2}))
        good = run(repo=REPO, pr_number=7, head_sha=SHA2)
        self.assertEqual(change(good), numbered)
        for name, got in {
                "no run": change(), "unfinished": change(good, {**good, "outcome": "reclaimed"}),
                "undecodable": change(good, {**good, "metadata": "{"}), "no scope": change(good, scope=None),
                "nothing claimed": change(stale, run(notes=url)), "malformed claim": change(run(published_pr="#7")),
                "conflict": change(run(repo=REPO, pr_number=8, published_pr=url)),
                "foreign": change(run(published_pr=url.replace("github.com", "gitlab.example.com"))),
                "malformed header": change(good, header=f"- Local branch target: `wt/a` (base=`ma in`, head=`{SHA2}`)\n"),
                "header conflict": change(good, header=target_stamp(8, SHA2, 1))}.items():
            with self.subTest(case=name):
                self.assertEqual(got, (None, None))

    def test_recorded_governing_runs_are_read_by_their_exact_run_and_content(self):
        def damaged(records: object, change: object = None) -> list[str]:
            tasks, runs = repeat_round(REOPENED)
            if callable(change):
                change(tasks, runs)
            return rec.damaged_records(records, rec._Rounds(tasks, runs, "u1", SCOPE))
        mine = [r for r in authority(repeat_round(REOPENED)).evidence.records if r["card_id"] == "t_v1"]
        self.assertEqual(damaged(mine), [])
        self.assertEqual(damaged([{**mine[0], "run_id": "99"}, {**mine[0], "card_id": "t_x"}]), ["t_v1", "t_x"])
        newer = {**run("pass", [], head_sha=SHA1), "id": 99}
        self.assertEqual(damaged(mine, lambda _t, r: r["t_v1"].append(newer)), [])  # a newer report is no damage
        for name, change in {
                "emptied": lambda _t, r: r["t_v1"][0].update(metadata="{}"), "truncated": lambda _t, r: r["t_v1"][0].update(metadata="{"),
                "reclaimed": lambda _t, r: r["t_v1"][0].update(outcome="reclaimed"),
                "retargeted": lambda t, _r: t[1].update(body=t[1]["body"].replace("#7", "#8")),
                "unlinked": lambda t, _r: t[1].update(parents=())}.items():
            with self.subTest(case=name):
                self.assertEqual(damaged(mine, change), ["t_v1"])
        for bad in (None, "x", {"card_id": "t_v1"}, ["t_v1"], [None]):
            with self.subTest(records=bad):
                self.assertEqual(len(damaged(bad)), 1)

    def test_change_scope_reads_the_registered_forge_and_host(self):
        self.assertEqual(rounds.change_scope({"repo": REPO}), SCOPE)
        self.assertEqual(rounds.change_scope({"repo": REPO, "forge": "gitlab", "host": " GitLab.Example.com:8443 "}), LAB)
        self.assertEqual(rounds.change_scope({"repo": "local/x", "forge": "local"}),
                         rounds.ChangeScope("local/x", "local", None))
        for bad in (None, {}, {"repo": ""}, {"repo": REPO, "forge": "svn"}):
            with self.subTest(entry=bad):
                self.assertIsNone(rounds.change_scope(bad))


class TestAssessmentResultPureCore(unittest.TestCase):
    """`retry_assessment.assessment_result_failures`: a repeated-defect result owes its diagnosis everywhere."""

    BODY = ("## Factonio Retry Assessment Card\n- Retry assessment: retries 1 of 3\n" + ra.TRIGGER_STAMP
            + "\n\n## Assessment\n")
    RESULT = {"outcome": "verification_problem", "why": "w", "recommendation": "r", **DIAGNOSIS}

    def test_each_diagnosis_field_is_owed_on_a_repeat_and_not_at_the_limit(self):
        self.assertEqual(ra.assessment_result_failures(self.RESULT, self.BODY), [])
        self.assertEqual(ra.assessment_result_failures(self.RESULT, self.BODY, "verification_problem"), [])
        for key in ("diagnosis", "recurrence", "disproof"):
            with self.subTest(missing=key):
                damaged = {k: v for k, v in self.RESULT.items() if k != key}
                self.assertEqual(len(ra.assessment_result_failures(damaged, self.BODY)), 1)
                self.assertEqual(len(ra.assessment_result_failures(damaged, self.BODY, "verification_problem")), 1)
        plain = self.BODY.replace(ra.TRIGGER_STAMP + "\n", "")
        self.assertEqual(ra.assessment_result_failures({"outcome": "spec_conflict", "why": "w",
                                                        "recommendation": "r"}, plain), [])
        self.assertTrue(ra.assessment_result_failures(self.RESULT, self.BODY, "complete_fix"))  # no inventory

    def test_recorded_stop_counts_govern_and_a_contradiction_is_never_shown(self):
        def record(*pair: object) -> dict[str, object]:
            return spawned(**dict(zip(("retries_used", "max_retries"), pair, strict=False)))
        lost = "## Factonio Retry Assessment Card\n\n## A\n"
        for name, body, rows, want in (("agree", self.BODY, [record(1, 3)], (1, 3)), ("line lost", lost, [record(1, 3)], (1, 3)),
                                       ("legacy record", self.BODY, [spawned()], (None, None)), ("legacy", lost, [], (None, None)),
                                       ("line edited", self.BODY, [record(1, 9)], (None, None)),
                                       ("two records", lost, [record(1, 3), record(2, 3)], (None, None)),
                                       ("half record", self.BODY, [record(1)], (None, None)),
                                       ("no number", self.BODY, [record(True, 3)], (None, None)),
                                       ("negative", lost, [record(-1, 3)], (None, None))):
            with self.subTest(case=name):
                self.assertEqual(ra.stop_counts(body, rows), want)
                self.assertEqual(ra.counts_agree(body, rows), want != (None, None) or name.startswith("legacy"))

    def test_stop_counts_never_come_from_the_header_which_only_contradicts_them(self):
        line, whole = "- Retry assessment: retries 1 of 3\n", spawned(**COUNTS)
        for name, shown in {"indented": "  " + line, "spaced end": line.replace("\n", " \n")}.items():
            with self.subTest(readable=name):
                self.assertEqual(ra.stop_counts(self.BODY.replace(line, shown), [whole]), (1, 3))
        for name, shown in {
                "indented contradiction": "  - Retry assessment: retries 7 of 12\n", "negative": line.replace("1", "-1"),
                "partial": "- Retry assessment: retries 1 of\n", "empty": "- Retry assessment:\n", "words": line.replace("3", "many"),
                "oversized": line.replace("3", "9" * 5000), "both": line + line.replace("1", "2")}.items():
            for rows in ([whole], [spawned()]):
                with self.subTest(malformed=name, recorded=rows == [whole]):
                    body = self.BODY.replace(line, shown)
                    self.assertEqual(ra.stop_counts(body, rows), (None, None))
                    self.assertEqual(ra.counts_agree(body, rows), name == "indented contradiction" and rows != [whole])
        for lost in ("retries_used", "max_retries"):  # a newer record always stated both
            newer = {**REPEATED, **COUNTS}
            self.assertFalse(ra.counts_agree(self.BODY, [spawned(**{k: v for k, v in newer.items() if k != lost})]))
            self.assertFalse(ra.counts_agree("## Factonio Retry Assessment Card\n\n## A\n", [spawned(**REPEATED)]))
        for name, bad in (("list", []), ("object", {}), ("text", "1"), ("true", True), ("negative", -1)):
            for field in COUNTS:
                with self.subTest(value=name, field=field):
                    for row in (spawned(**{**COUNTS, field: bad}), spawned(**{**REPEATED, **COUNTS, field: bad})):
                        self.assertEqual((ra.counts_agree(self.BODY, [row]), ra.stop_counts(self.BODY, [row])), (False, (None, None)))
        governed = self.BODY.replace(ra.TRIGGER_STAMP, f"{ra.GOVERNING_LABEL} `x`")  # its record always had both, and exists
        self.assertEqual([ra.counts_agree(governed, rows) for rows in ([], [spawned()], [spawned(**COUNTS)])], [False, False, True])
        self.assertFalse(ra.counts_agree(self.BODY, [spawned(**REPEATED, retries_used=None, max_retries=3)]))
        self.assertTrue(ra.counts_agree(self.BODY.replace("of 3", "of None"), [spawned(**{**COUNTS, "max_retries": None})]))
        self.assertEqual(ra.stop_counts(self.BODY), (None, None))
        self.assertEqual(ra.stop_counts("## Factonio Retry Assessment Card\n\n## A\n"), (None, None))
        twice = self.BODY.replace("## Assessment", "") .replace(ra.TRIGGER_STAMP, ra.TRIGGER_STAMP
                                                                + "\n- Retry assessment: retries 2 of 3")
        self.assertEqual(ra.stop_counts(twice), (None, None))
        below = "## Factonio Retry Assessment Card\n\n## A\n- Retry assessment: retries 1 of 3\n"
        self.assertEqual(ra.stop_counts(below), (None, None))


if __name__ == "__main__":
    unittest.main()
