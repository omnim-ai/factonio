"""Selected-finding Retry pure-core cases (`retry_assessment.select_findings`): which board and
Trail facts make a named finding a reason for a Build Retry. One valid round, then one changed fact per case.

Not a ``test_*`` module: `tests.test_retry_limit` imports these classes, so the full suite and the `mutation-core`
target of `retry_assessment.py` run them. The tool, board and git shells are `tests.test_non_code_findings`
(filter ``test_finding_retry``)."""

from __future__ import annotations

import sys
import unittest
from typing import Any, Callable, Optional

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import findings_ledger as fl, retry_assessment as ra  # noqa: E402  (sys.path set above)
from factonio.verification.review_correction import FindingFacts, ReviewTarget  # noqa: E402
from tests.test_findings_ledger import REPO, SHA1, SHA2, WS, card, run  # noqa: E402

ENTRY = {"repo": REPO, "slug": "acme-svc"}
CODE = {"rule": "r", "kind": "code", "severity": "non-blocking", "location": "a.py:1", "issue": "bad", "repro": "x",
        "attribution": "here", "fix": "y"}
GAP = {"rule": "r", "kind": "verification", "severity": "blocking", "input": "i", "observed": "o", "expected": "e"}
PANEL = "- Verification panel: `vp_a` (rigor=`high`, vendor=`openai`, model=`m`)\n"
Board = dict[str, Any]


def board(*, local: bool = False, unit: Optional[str] = "u1") -> Board:
    """Build ``t_b`` (after an older ``t_a``), its Code Check ``t_c`` (one advisory defect), Behavior Check ``t_h``
    (one gap) and advisory specialist ``t_s`` (one reject finding), every fact consistent."""
    where = {"branch": "feat/x", "base_branch": "main"} if local else {"pr_number": 7}
    tasks = [card("t_a", "build", 0, unit=unit), card("t_b", "build", 1, unit=unit), card("t_c", "code", 2, unit=unit),
             card("t_h", "behavior", 3, unit=unit), card("t_s", "specialist", 4, unit=unit)]
    for t in tasks[2:]:
        t["parents"] = ["t_b"]
    tasks[2].update(change=where.get("pr_number"), head=SHA2)
    tasks[4]["reviewer"] = ("api", "advisory")
    lane = {"head_sha": SHA2}
    target = ("branch", "feat/x", "main", SHA2) if local else ("change", 7, None, SHA2)
    return {
        "tasks": tasks,
        "runs": {"t_a": [run(**where, repo=REPO, head_sha=SHA1)], "t_b": [run(**where, repo=REPO, head_sha=SHA2)],
                 "t_c": [run("pass", [CODE], **lane)], "t_h": [run("inconclusive", [GAP], **lane)],
                 "t_s": [run("reject", ["timeout lost"], **lane)]},
        "rounds": [{"id": "d_1", "card_id": "t_b", "repo_slug": "acme-svc", "is_superseded": False, "evidence": {
            "pr_number": None, "branch": None, "base_branch": None, **where, "head_sha": SHA2,
            **({"unit": unit} if unit else {}), "verify_code_task_id": "t_c", "verify_behavior_task_id": "t_h",
            "specialists": {"reviewers": [{"card_id": "t_s", "role": "advisory"}]}}}],
        "reviewers": {"d_1": [{"id": "api", "role": "advisory", "card_id": "t_s", "state": "reject", "reason": "r",
                               "findings": ["timeout lost"]}]},
        "identities": {i: {"repo": REPO, "workstream": WS, "round_id": None, "target": target}
                       for i in ("t_c", "t_h", "t_s")},
        "unit": unit}


def select(b: Board, *ids: str) -> tuple[ReviewTarget, Any, list[dict[str, Any]]]:
    from tests._finding_builds import projected
    recorded = b.get("recorded")
    if recorded is None:
        recorded = projected(b["tasks"], b["runs"], entry=b.get("entry", ENTRY))
    tasks = recorded
    ledger = fl.build_findings_ledger(tasks, b["runs"], [], unit=b["unit"])
    return ra.select_findings(FindingFacts(
        repo=b.get("entry", ENTRY), workstream=WS, unit=b["unit"], tasks=tasks, runs=b["runs"], rounds=b["rounds"],
        reviewers=b["reviewers"], identities=b["identities"], ledger=ledger, restricted_names=[]), ids)


def task(b: Board, cid: str) -> dict[str, Any]:
    return next(t for t in b["tasks"] if t["id"] == cid)


def handoff(b: Board, cid: str = "t_b", **meta: Any) -> None:
    b["runs"][cid] = [run(**{"repo": REPO, "head_sha": SHA2, **meta})]


def header(b: Board, cid: str, line: str) -> None:
    t = task(b, cid)
    t["body"] = t["body"].replace("\n## Unit", f"{line}\n\n## Unit", 1)


class TestFindingRetryCore(unittest.TestCase):
    def test_only_the_exact_nothing_owed_lines_are_no_delivery_stamp(self):
        head, none, no_source = "## Factonio Build Card\n", "- Mandatory findings: none\n", "- Prior finding sources: none\n"
        for body in ("", none, head, head + none, head + none + no_source, head + "- Workstream: `ws`\n" + no_source,
                     head + none + "## Unit\n- Unit: `u1`\n- Retry decision: `d`\n", None):
            self.assertIs(ra.stamped_delivery_work(body), False, body)
        for prose in ("- Retry decision: `d_0123456789ab`", "- Retry decision: later", "  - Retry decision"):
            self.assertFalse(ra.stamped_delivery_work(head + prose + "\n"))
        for stamp in ("- Mandatory findings: `t_v#1`", "- Mandatory findings:", "- Mandatory findings: None",
                      "- Mandatory findings: none yet", none + none, "- Selected findings: `t_v#1`", "- Selected findings: none",
                      "- Unit: Bad `Unit",
                      "- Seed branch: `b`", "- Target base branch: `b`", "- Stack parent Change: `o/r#1`",
                      "- Change: `o/r#1`"):
            for body in (f"{head}{stamp}\n", f"{head}{none}{no_source}{stamp}\n\n## Unit\nx\n", stamp):
                self.assertIs(ra.stamped_delivery_work(body), True, body)

    def assert_refused(self, change: Callable[[Board], Any], needle: str, *ids: str, **kw: Any) -> None:
        b = board(**kw)
        change(b)
        with self.assertRaisesRegex(ValueError, needle):
            select(b, *(ids or ("t_c#1",)))

    def test_a_consistent_round_yields_its_target_build_and_safe_findings(self):
        target, built, found = select(board(), "t_c#1", "t_s#1")
        self.assertEqual((target, built["id"]), (ReviewTarget(7, None, None, SHA2), "t_b"))
        self.assertEqual([(f["id"], f["by"], f["card_id"]) for f in found],
                         [("t_c#1", "lane `code`", "t_c"), ("t_s#1", "advisory specialist `api`", "t_s")])
        self.assertEqual((found[0]["evidence"]["issue"], found[0]["evidence"]["severity"], found[1]["evidence"]),
                         ("bad", "non-blocking", {"finding": "timeout lost"}))
        self.assertEqual(select(board(local=True), "t_c#1")[0], ReviewTarget(None, "feat/x", "main", SHA2))
        self.assertEqual(select(board(unit=None), "t_c#1")[1]["id"], "t_b")

    def test_valid_neighbours_of_a_refused_fact_still_qualify(self):
        for name, change in {
            "a URL-only handoff": lambda b: handoff(b, published_pr=f"https://github.com/{REPO}/pull/7"),
            "a self-hosted GitLab URL": lambda b: (
                b.update(entry={**ENTRY, "forge": "gitlab", "host": "git.example.com"}),
                handoff(b, pr_url=f"https://git.example.com/{REPO}/-/merge_requests/7")),
            "a slug repository": lambda b: handoff(b, repo="acme-svc", pr_number=7),
            "repository already known at admission": lambda b: (
                b["runs"].update(t_b=[run(head_sha=SHA2, pr_number=7)]),
                header(b, "t_b", f"- Repository: `{REPO}` (`/x`)")),
            "an unlinked round": lambda b: b["rounds"][0].update(card_id=""),
            "a repository-named row": lambda b: b["rounds"][0].update(repo_slug=REPO),
            "a pending advisory": lambda b: (task(b, "t_s").update(status="running"),
                                             b["reviewers"]["d_1"][0].update(state="pending")),
            "a superseded later row": lambda b: b["rounds"].append(
                {**b["rounds"][0], "id": "d_2", "is_superseded": True}),
            "another Unit's later row": lambda b: b["rounds"].append(
                {**b["rounds"][0], "id": "d_2", "evidence": {"unit": "u2", "verify_code_task_id": "t_z"}}),
            "an archived stray review": lambda b: b["tasks"].append(card("t_z", "code", 9, status="archived")),
            "another Unit's review": lambda b: b["tasks"].append(card("t_z", "code", 9, unit="u2", status="running")),
        }.items():
            with self.subTest(name):
                b = board()
                if name == "an archived stray review":
                    from tests._finding_builds import projected
                    b["recorded"] = projected(b["tasks"], b["runs"], entry=ENTRY)
                change(b)
                self.assertEqual(select(b, "t_c#1")[0], ReviewTarget(7, None, None, SHA2))

    def test_the_newest_build_must_be_a_done_exact_delivery(self):
        self.assert_refused(lambda b: b["tasks"].clear(), "no Build to continue")
        for status in ("running", "archived"):
            self.assert_refused(lambda b, s=status: b["tasks"].append(card("t_n", "build", 9, status=s)), "t_n is not done")
        # The worker crashed before handing over a delivery; run status alone cannot revoke one.
        self.assert_refused(lambda b: b["runs"]["t_b"][0].update(outcome="crashed", metadata=None), "t_b is not done")
        self.assert_refused(lambda b: b["runs"].pop("t_b"), "t_b is not done")
        for name, meta in {
            "no target": {}, "two numbers": {"pr_number": 7, "pr_url": f"https://github.com/{REPO}/pull/8"},
            "another repository": {"pr_number": 7, "repo": "acme/other"}, "no repository": {"pr_number": 7, "repo": None},
            "a malformed repository": {"pr_number": 7, "repo": 5},
            "another URL repository": {"pr_url": "https://github.com/acme/other/pull/7"},
            "another host": {"pr_number": 7, "published_pr": f"https://elsewhere.example/{REPO}/pull/7"},
            "another forge": {"pr_number": 7, "pr_url": f"https://gitlab.example/{REPO}/-/merge_requests/7"},
            "a malformed URL": {"pr_number": 7, "published_pr": "see the forge"},
            "a URL that is no text": {"pr_number": 7, "pr_url": 7},
            "a malformed number": {"pr_number": "7"}, "a boolean number": {"pr_number": True},
            "a short head": {"pr_number": 7, "head_sha": SHA2[:12]}, "a branch without a base": {"branch": "feat/x"},
        }.items():
            with self.subTest(name):
                if name == "a branch without a base":
                    # Admission supplies a missing base; an explicitly invalid repository still refuses.
                    b = board(local=True)
                    handoff(b, **meta)
                    self.assertEqual(select(b, "t_c#1")[1]["id"], "t_b")
                else:
                    self.assert_refused(lambda b, m=meta: handoff(b, **m), "Repository|pull request|head_sha|branch")
        for line in ("- Repository: `acme/other` (`/x`)", "- Workstream: `other`", "- Unit: broken stamp"):
            with self.subTest(line):
                b = board()
                header(b, "t_b", line)
                self.assertEqual(select(b, "t_c#1")[0], ReviewTarget(7, None, None, SHA2))

    def test_a_build_change_id_must_agree_with_its_own_delivery(self):
        for local, where, right, wrong in (
            (False, {"pr_number": 7}, (None, 7, "7"),
             (8, "8", "feat/x", "", " 7", 0, -7, 7.0, True, {}, {"id": 7}, [7], f"{REPO}#7")),
            (True, {"branch": "feat/x", "base_branch": "main"}, (None, "feat/x"),
             ("feat/other", "", "feat/x ", 7, True, {}, {"branch": "feat/x"}, ["feat/x"])),
        ):
            for said in right:
                with self.subTest(local=local, right=said):
                    b = board(local=local)
                    handoff(b, **where, change_id=said)
                    self.assertEqual(select(b, "t_c#1")[1]["id"], "t_b")
            for said in wrong:
                with self.subTest(local=local, wrong=said):
                    self.assert_refused(lambda b, s=said, w=where: handoff(b, **w, change_id=s),
                                        "`change_id` is malformed or is not", local=local)
                    self.assert_refused(lambda b, s=said, w=where: (  # even if a run is later corrupted
                        b["rounds"][0].update(card_id=""), handoff(b, "t_a", **w),
                        b["runs"]["t_a"].insert(0, run(**w, change_id=s))),
                        "did not review exactly", local=local)

    def test_the_newest_recorded_round_must_have_reviewed_that_delivery(self):
        def row(**kw: Any) -> Callable[[Board], Any]:
            return lambda b: b["rounds"][0].update(kw)

        def evidence(**kw: Any) -> Callable[[Board], Any]:
            return lambda b: b["rounds"][0]["evidence"].update(kw)

        self.assert_refused(row(is_superseded=True), "no recorded Verify round")
        self.assert_refused(evidence(unit="u2"), "no recorded Verify round")
        for name, change in {
            "an older Build": row(card_id="t_a"), "another repository": row(repo_slug="acme-other"),
            "another Change": evidence(pr_number=8), "another head": evidence(head_sha=SHA1),
            "no head": evidence(head_sha=None), "two targets": evidence(branch="feat/x"),
            "an unlinked twin": lambda b: (row(card_id="")(b), handoff(b, "t_a", pr_number=7)),
        }.items():
            with self.subTest(name):
                self.assert_refused(change, "did not review exactly")
        moved = "Change's head differs from the one that Build delivered, so its findings cannot be selected"
        for local in (False, True):
            self.assert_refused(evidence(head_sha=SHA1), moved, local=local)
        for change in (row(card_id="t_a"), evidence(pr_number=8), evidence(pr_number=8, head_sha=SHA1),
                       lambda b: (row(card_id="")(b), evidence(head_sha=SHA1)(b))):  # the older Build delivered SHA1
            self.assert_refused(change, "run Verify on that Build")
        for change in (evidence(branch="feat/y"), evidence(base_branch="dev")):
            self.assert_refused(change, "did not review exactly", local=True)
        self.assert_refused(evidence(verify_behavior_task_id=None), "incomplete or malformed")
        self.assert_refused(lambda b: b["reviewers"].update(d_1=None), "incomplete or malformed")

    def test_every_required_review_must_be_finished_and_bound(self):
        def verdict(cid: str, value: str, **meta: Any) -> Callable[[Board], Any]:
            return lambda b: b["runs"].update({cid: [run(value, [CODE], **{"head_sha": SHA2, **meta})]})

        for name, change in {
            "a running lane": lambda b: task(b, "t_h").update(status="running"),
            "an archived lane": lambda b: task(b, "t_h").update(status="archived"),
            "a crashed lane": lambda b: b["runs"]["t_h"].append({"metadata": None, "outcome": "crashed"}),
            "a missing Card": lambda b: b["tasks"].remove(task(b, "t_h")),
            "an unrecorded newer review": lambda b: b["tasks"].append(card("t_z", "code", 9)),
            "a Card on two rounds": lambda b: b["rounds"].insert(0, {**b["rounds"][0], "id": "d_0"}),
            "a Card of another Build": lambda b: task(b, "t_c").update(parents=["t_b", "t_a"]),
            "a Card older than the Build": lambda b: task(b, "t_c").update(created_at=1),
            "another identity": lambda b: b["identities"]["t_c"].update(workstream="other"),
            "an unreadable identity": lambda b: b["identities"].update(t_c=None),
            "a duplicated Unit stamp": lambda b: header(b, "t_c", "- Unit: `u1`"),
            "a swapped lane": lambda b: b["rounds"][0]["evidence"].update(verify_code_task_id="t_h",
                                                                          verify_behavior_task_id="t_c"),
            "an unrecorded panel": lambda b: header(b, "t_c", PANEL.strip()),
            "no Verdict": lambda b: b["runs"].update(t_c=[run(head_sha=SHA2, findings=[CODE])]),
            "a Verdict its lane never gives": verdict("t_c", "inconclusive"),
            "another reported head": verdict("t_c", "pass", head_sha=SHA1),
            "another reported Change": verdict("t_c", "pass", pr_number=8),
            "another reported repository": verdict("t_c", "pass", repo="acme/other"),
            "a required reviewer without a result": lambda b: (
                b["rounds"][0]["evidence"]["specialists"]["reviewers"][0].update(role="required"),
                b["reviewers"]["d_1"][0].update(state="malformed")),
        }.items():
            with self.subTest(name):
                if name in {"a running lane", "a missing Card", "an unrecorded newer review", "a swapped lane", "no Verdict",
                            "a Verdict its lane never gives", "a required reviewer without a result"}:
                    self.assert_refused(change, "unfinished or not bound")
                else:
                    self.assert_recorded(change)
        for name, meta in {"another branch": {"branch": "feat/y"}, "another base": {"base_branch": "dev"},
                           "a Change": {"pr_number": 7}, "a malformed Change": {"pr_number": "x"}}.items():
            with self.subTest(name):
                self.assert_recorded(verdict("t_c", "pass", **meta), local=True)

    def assert_recorded(self, change: Callable[[Board], Any], *, local: bool = False) -> None:
        from tests._finding_builds import projected
        b = board(local=local)
        expected = select(b, "t_c#1")
        b["recorded"] = projected(b["tasks"], b["runs"], entry=ENTRY)
        change(b)
        self.assertEqual(select(b, "t_c#1"), expected)

    def test_a_specialist_completion_that_names_another_target_is_not_bound(self):
        def said(role: str = "advisory", **meta: Any) -> Callable[[Board], Any]:
            from factonio.verification.review_correction import contradicts_change

            def submit(b: Board) -> None:
                where = b["rounds"][0]["evidence"]
                where["specialists"]["reviewers"][0].update(role=role)
                task(b, "t_s")["reviewer"] = ("api", role)
                target = ReviewTarget(where["pr_number"], where["branch"], where["base_branch"], SHA2)
                if contradicts_change(meta, ENTRY, target):
                    b["runs"]["t_s"] = []
                else:
                    b["runs"]["t_s"] = [run("reject", ["timeout lost"], head_sha=SHA2)]
            return submit

        url = "https://github.com/%s/pull/%d"
        for local, wrong, right in (
            (False, ({"repo": "acme/other"}, {"repo": 5}, {"pr_number": 8}, {"pr_number": "7"}, {"change_id": 8},
                     {"change_id": "8"}, {"change_id": True}, {"published_pr": url % ("acme/other", 7)},
                     {"published_pr": url % (REPO, 8)}, {"pr_url": "see the forge"}, {"head_sha": SHA1},
                     {"head_sha": ""}, {"repo": REPO, "pr_number": 7, "published_pr": url % (REPO, 8)}),
             ({"repo": REPO, "pr_number": 7, "change_id": 7, "published_pr": url % (REPO, 7)}, {"repo": "acme-svc"},
              {"repo": "acme-svc", "published_pr": url % (REPO, 7)}, {"change_id": "7"}, {"head_sha": SHA2.upper()}, {"head_sha": None})),
            (True, ({"branch": "feat/y"}, {"base_branch": "dev"}, {"change_id": "feat/y"}, {"pr_number": 7}),
             ({"branch": "feat/x", "base_branch": "main", "change_id": "feat/x"},)),
        ):
            for meta in wrong:
                with self.subTest(local=local, wrong=meta):
                    self.assert_refused(said(**meta), "t_s#1 is not from the current .* reports another target",
                                        "t_c#1", "t_s#1", local=local)
                    self.assert_refused(said("required", **meta), "required review t_s is unfinished or not bound", local=local)
                    b = board(local=local)
                    said(**meta)(b)
                    self.assertEqual(select(b, "t_c#1")[2][0]["id"], "t_c#1")  # an unselected advisory never blocks
            for meta in right:
                with self.subTest(local=local, right=meta):
                    b = board(local=local)
                    said(**meta)(b)
                    self.assertEqual(select(b, "t_s#1")[2][0]["id"], "t_s#1")

    def test_a_panel_round_names_every_lane(self):
        b = board()
        evidence = b["rounds"][0]["evidence"]
        evidence.update(rigor="high", panel_id="vp_a", panel_lanes=[
            {"verify_code_task_id": c, "verify_behavior_task_id": h} for c, h in (("t_c", "t_h"), ("t_c2", "t_h2"))])
        for n, (cid, kind, verdict, found) in enumerate((("t_c2", "code", "pass", CODE), ("t_h2", "behavior", "pass", GAP))):
            b["tasks"].append(card(cid, kind, 5 + n))
            b["runs"][cid] = [run(verdict, [found], head_sha=SHA2)]
            b["identities"][cid] = b["identities"]["t_c"]
        for cid in ("t_c", "t_h", "t_c2", "t_h2"):
            header(b, cid, PANEL.strip().replace("openai", "anthropic") if cid.endswith("2") else PANEL.strip())
        b["tasks"].append(b["tasks"].pop(4))  # Keep the panel together before the specialist.
        self.assertEqual([f["id"] for f in select(b, "t_c2#1", "t_c#1")[2]], ["t_c2#1", "t_c#1"])
        from tests._finding_builds import projected
        b["recorded"] = projected(b["tasks"], b["runs"], entry=ENTRY)
        task(b, "t_c2")["body"] = task(b, "t_c2")["body"].replace("vp_a", "vp_b")
        self.assertEqual([f["id"] for f in select(b, "t_c2#1", "t_c#1")[2]], ["t_c2#1", "t_c#1"])

    def test_a_panel_round_of_one_card_lanes_names_every_card(self):
        b = board()
        b["tasks"].append(card("t_c2", "code", 5))
        b["runs"]["t_c2"] = [run("pass", [CODE], head_sha=SHA2)]
        b["identities"]["t_c2"] = b["identities"]["t_c"]
        ids = ["t_c", "t_c2", "t_h"]
        evidence = b["rounds"][0]["evidence"]
        evidence.update(rigor="high", panel_id="vp_a", expected_lane_ids=ids, panel_lanes=[
            {"verify_code_task_id": c, "verify_behavior_task_id": h} for c, h in (("t_c", None), ("t_c2", None), (None, "t_h"))])
        for cid in ids:
            header(b, cid, PANEL.strip().replace("openai", "anthropic") if cid.endswith("2") else PANEL.strip())
        b["tasks"].append(b["tasks"].pop(4))  # Keep the panel together before the specialist.
        self.assertEqual([f["id"] for f in select(b, "t_c2#1", "t_c#1")[2]], ["t_c2#1", "t_c#1"])
        evidence["expected_lane_ids"] = ids[:2]
        with self.assertRaisesRegex(ValueError, "record is incomplete or malformed"):
            select(b, "t_c#1")

    def test_only_open_code_findings_and_concrete_specialist_rejects_are_eligible(self):
        def found(cid: str, item: Any) -> Callable[[Board], Any]:
            return lambda b: b["runs"].update({cid: [run("pass" if cid == "t_c" else "inconclusive", [item], head_sha=SHA2)]})

        self.assert_refused(lambda b: None, "t_h#1 is a verification finding", "t_c#1", "t_h#1")
        self.assert_refused(lambda b: None, "t_c#2 is past the findings", "t_c#1", "t_c#2")
        self.assert_refused(lambda b: None, "t_a#1 is not from the current Verify round", "t_a#1")
        self.assert_refused(lambda b: b["runs"].update(t_c=[run("pass", None, head_sha=SHA2)]), "past the findings")
        for item in ("text", {**CODE, "kind": None}, {**CODE, "kind": "Code"}, {**CODE, "severity": "minor"},
                     {**CODE, "issue": " "}, {k: v for k, v in CODE.items() if k != "kind"}):
            with self.subTest(item=item):
                self.assert_refused(found("t_c", item), "not an open, valid `code` finding")
        # A later assigned fix closes the finding and supersedes its source review, whatever the Trail says.
        from tests._finding_builds import projected
        b = board()
        b["tasks"].append(dict(card("t_z", "code", 9), prior={"t_c#1": ("code", "non-blocking")}))
        b["runs"]["t_z"] = [run("pass", [], prior_findings=[{"id": "t_c#1", "status": "fixed", "evidence": "ran it"}])]
        b["rounds"].append({"id": "d_9", "is_superseded": True, "evidence": {"verify_code_task_id": "t_z"}})
        entries = fl.build_findings_ledger(projected(b["tasks"], b["runs"]), b["runs"], [], unit=b["unit"])["entries"]
        self.assertEqual([e["status"] for e in entries if e["id"] == "t_c#1"], ["fixed"])
        with self.assertRaisesRegex(ValueError, "required review t_c, t_h is unfinished or not bound"):
            select(b, "t_c#1")
        self.assert_refused(lambda b: b["reviewers"]["d_1"][0].update(state="pass"), "not a concrete finding", "t_s#1")
        for item in ("  ", {"rule": "x"}):
            self.assert_refused(lambda b, item=item: b["runs"].update(t_s=[run("reject", [item])]), "invalid specialist fields: findings", "t_s#1")
        b = board()
        header(b, "t_s", "- Unit: `u1`")
        self.assertEqual(select(b, "t_s#1")[2][0]["id"], "t_s#1")
