"""Zero-I/O mutation-hardening cases of the repeated-defect Pure Core (`verification.rounds`,
`verification.recurrence`, `verification.retry_assessment`): `mutation-core` runs this module first, so a mutant dies here in milliseconds
instead of surviving a full `tests.test_retry_limit` run."""

from __future__ import annotations

import functools
import itertools
import sys
import unittest

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import recurrence as rec, retry_assessment as ra, rounds  # noqa: E402
from factonio.verification.findings_ledger import review_reports  # noqa: E402
from tests.test_findings_ledger import REPO, SHA1, SHA2, card, run  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    DIAGNOSIS, LINKED, REOPENED, SCOPE, SIBLING, prior_header, repeat_round, target_stamp,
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
        runs["t_b1"] = [{**runs["t_b1"][0], "metadata": None}]
        self.assertEqual(rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE).status, rec.ABSENT)  # no record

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
                self.assertEqual((out.status, out.unreadable), (rec.ABSENT, ()))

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

    def test_one_decision_holds_refuses_unavailable_or_opens(self):
        unavailable = rec.RepeatEvidence(rec.UNAVAILABLE, [], ("t_v2",))
        repeat = rec.RepeatEvidence(rec.REPEAT, [{"lane": "code"}], ())
        held = {"id": "t_as", "body": f"## Factonio Retry Assessment Card\n{ra.TRIGGER_STAMP}\n\n## A\n"}
        decide = functools.partial(ra.repeat_decision, verdict=ALLOWED)
        self.assertEqual(decide(unavailable, unfinished=[], decision=None, current=None), ra.UNAVAILABLE_EPISODE)
        self.assertEqual(decide(unavailable, unfinished=[], decision=None, current=held), ra.PENDING_EPISODE)
        self.assertIsNone(decide(unavailable, unfinished=["t_v3"], decision=None, current=None))
        self.assertEqual(decide(repeat, unfinished=[], decision=None, current=None), ra.OPEN_EPISODE)
        answer = {"id": "d_000000000001", "choice": "complete_fix", "assessment_card_id": "t_as"}
        self.assertIsNone(decide(unavailable, unfinished=[], decision=answer, current=held))

    def test_a_refusing_allowance_keeps_only_the_hold_and_an_unknown_assessment_is_never_absence(self):
        held = {"id": "t_as", "body": f"## Factonio Retry Assessment Card\n{ra.TRIGGER_STAMP}\n\n## A\n"}
        repeat = rec.RepeatEvidence(rec.REPEAT, [{"lane": "code"}], ())
        unavailable = rec.RepeatEvidence(rec.UNAVAILABLE, [], ("t_v2",))
        for evidence in (repeat, unavailable):
            with self.subTest(evidence=evidence.status):
                for (current, want), unfinished in itertools.product(((held, ra.PENDING_EPISODE), (None, None)),
                                                                     ([], ["t_v3"])):
                    self.assertEqual(ra.repeat_decision(evidence, verdict=LIMIT, unfinished=unfinished, decision=None,
                                                        current=current), want)  # a fresh repeat yields to the limit
                for verdict in (ALLOWED, LIMIT):
                    self.assertEqual(ra.repeat_decision(evidence, verdict=verdict, unfinished=[], decision=None,
                                                        current=None, known=False), ra.INCONSISTENT_EPISODE)
                for awaiting in ("none", "amendment"):  # the owner's own wait governs alone
                    self.assertIsNone(ra.repeat_decision(evidence, verdict={**LIMIT, "awaiting": awaiting},
                                                         unfinished=[], decision=None, current=held, known=False))
        key = ra.assessment_idempotency_key("ws", "u1", "t_b2")
        rows = [{"decision": ra.SPAWN_ASSESSMENT, "card_id": "t_as", "evidence": {"idempotency_key": key}},
                {"decision": ra.SPAWN_ASSESSMENT, "card_id": "t_x", "evidence": {"idempotency_key": key + "0"}},
                {"decision": "spawn_build", "card_id": "t_y", "evidence": {"idempotency_key": key}},
                {"decision": ra.SPAWN_ASSESSMENT, "card_id": "t_z", "evidence": None}, "row"]
        self.assertEqual(ra.recorded_assessments(rows, key), ["t_as"])
        mine = {"id": "t_as", "title": "[assess] u1", "skills": f'["{ra.ASSESS_SKILL}"]',
                "body": f"## Factonio Retry Assessment Card\n- Repository: `{REPO}` (`/r`)\n- Workstream: `ws`\n"
                        "- Unit: `u1`\n\n## A\n"}
        scope = {"repo": REPO, "workstream": "ws", "unit": "u1"}
        self.assertEqual(ra.current_assessment(mine, recorded=[], **scope), (mine, True))
        self.assertEqual(ra.current_assessment(mine, recorded=["t_as"], **scope), (mine, True))
        self.assertEqual(ra.current_assessment(None, recorded=[], **scope), (None, True))  # genuine absence
        self.assertEqual(ra.current_assessment(None, recorded=["t_as"], **scope), (None, False))  # lost Card or key
        for other in ({**mine, "title": "[define] u1", "skills": "[]"}, {**mine, "body": mine["body"].replace("- Unit: `u1`\n", "")}):
            self.assertEqual(ra.current_assessment(other, recorded=[], **scope), (None, False))
        self.assertEqual(ra.current_assessment(mine, recorded=[], **{**scope, "unit": "u2"}), (None, False))


class TestTargetScopePureCore(unittest.TestCase):
    """Forge, host with port, Repository, Change number and local base bind a round; nothing is preferred."""

    def test_url_claims_carry_their_forge_and_host(self):
        self.assertEqual(rec._url_claims(f"https://github.example.com/{REPO}/pull/7"),
                         {("pr", REPO, 7), ("forge", "github", "github.example.com")})
        self.assertEqual(rec._url_claims("https://gitlab.example.com:8443/g/sub/r/-/merge_requests/3"),
                         {("pr", "g/sub/r", 3), ("forge", "gitlab", "gitlab.example.com:8443")})
        for bad in ("https://github.com/g/sub/r/pull/7", f"http://github.com/{REPO}/pull/7", "#7", 7, None,
                    f"https://github.com/{REPO}/pull/0", f"https://GitHub.com/{REPO}/pull/7"):
            with self.subTest(url=bad):
                self.assertIsNone(rec._url_claims(bad))

    def test_a_pin_needs_the_registered_forge_and_host(self):
        def pin(scope: rounds.ChangeScope, url: str) -> object:
            return rounds.pin_of(rec._url_claims(url) | {("head", SHA1)}, scope)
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

    def test_run_claims_and_the_completing_run_alone_pin_a_build(self):
        self.assertEqual(rec._run_claims({"branch": "wt/a", "base_branch": "main", "head_sha": SHA1}),
                         {("branch", "wt/a"), ("base", "main"), ("head", SHA1)})
        self.assertEqual(rec._run_claims({"branch": None, "base_branch": None}), set())
        for bad in ({"head_sha": None}, {"base_branch": "a b"}, {"repo": " x"}, {"pr_number": 7},
                    {"repo": REPO, "pr_number": True}, {"published_pr": "#7"}):
            with self.subTest(meta=bad):
                self.assertIsNone(rec._run_claims(bad))
        build = {**card("t_b", "build", 0)}
        stale_then_local = [run(repo=REPO, pr_number=7, head_sha=SHA1), run(branch="wt/a", base_branch="main",
                                                                             head_sha=SHA2)]
        self.assertEqual(rec.build_pin(build, stale_then_local, scope=SCOPE), (("local", "wt/a", "main"), SHA2))
        self.assertIsNone(rec.build_pin(build, [run(branch="wt/a", base_branch="main", head_sha=SHA2),
                                                {"metadata": "{", "outcome": "completed"}], scope=SCOPE))

    def test_change_scope_reads_the_registered_forge_and_host(self):
        self.assertEqual(ra.change_scope({"repo": REPO}), SCOPE)
        self.assertEqual(ra.change_scope({"repo": REPO, "forge": "gitlab", "host": " GitLab.Example.com:8443 "}), LAB)
        self.assertEqual(ra.change_scope({"repo": "local/x", "forge": "local"}),
                         rounds.ChangeScope("local/x", "local", None))
        for bad in (None, {}, {"repo": ""}, {"repo": REPO, "forge": "svn"}):
            with self.subTest(entry=bad):
                self.assertIsNone(ra.change_scope(bad))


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

    def test_stop_counts_come_only_from_one_stamp(self):
        self.assertEqual(ra.stop_counts(self.BODY), (1, 3))
        self.assertEqual(ra.stop_counts("## Factonio Retry Assessment Card\n\n## A\n"), (None, None))
        twice = self.BODY.replace("## Assessment", "") .replace(ra.TRIGGER_STAMP, ra.TRIGGER_STAMP
                                                                + "\n- Retry assessment: retries 2 of 3")
        self.assertEqual(ra.stop_counts(twice), (None, None))
        below = "## Factonio Retry Assessment Card\n\n## A\n- Retry assessment: retries 1 of 3\n"
        self.assertEqual(ra.stop_counts(below), (None, None))


if __name__ == "__main__":
    unittest.main()
