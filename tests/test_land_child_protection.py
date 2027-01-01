"""Landing a parent protects its open stacked children (#737): public `land_change` over stateful gh / glab / Git
fixtures. Every live tool is replaced by a runner that keeps forge state and the history of what changed it."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._repo_fixtures import _cli, _commit, _git, _git_env, _trail_rows, seed_local_verification
from tests.test_land_stacked_parent import PARENT, REPO, pull

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

HEAD = "a" * 40
KEPT, MOVED = "branch_kept", "retargeted"
UNPROTECTED = {"name": PARENT, "branchProtectionRule": None, "refUpdateRule": None, "rules": {"totalCount": 0}}


def _done(argv: list[str], data: Any = "", rc: int = 0) -> subprocess.CompletedProcess:
    text = data if isinstance(data, str) else json.dumps(data)
    return subprocess.CompletedProcess(argv, rc, text if rc == 0 else "", "" if rc == 0 else text)


class Gh:
    """One GitHub repository: #725 (``stack/parent`` onto ``base``) plus ``children`` ``{number: field overrides}``.
    ``history`` lists every state or base change in order; ``after_merge`` runs right after the merge."""

    def __init__(self, children: dict[int, dict[str, Any]], *, base: str = "main", **parent: Any) -> None:
        self.prs = {725: {**pull(725, PARENT, base, HEAD), "headRef": UNPROTECTED, **parent}}
        for n, fields in children.items():
            self.prs[n] = {**pull(n, f"child/{n}", PARENT, f"{n:x}".rjust(40, "0")), **fields}
        self.history: list[tuple[str, int, str]] = []
        self.calls: list[list[str]] = []
        self.after_merge: Callable[[Gh], None] = lambda gh: None
        self.lists: list[Any] = []  # a scripted answer per `pr list` call (None: the live state)
        self.denied: set[int] = set()
        self.ignored: set[int] = set()  # edits that report success and change nothing
        self.unreadable: set[int] = set()
        self.merge_state = "MERGED"
        self.merge_rc = 0

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        if argv[0] != "gh":
            raise AssertionError(f"unexpected tool {argv}")
        args = argv[1:]
        self.calls.append(args)
        if args[:2] == ["api", "graphql"]:
            number = next(int(a.split("=")[1]) for a in args if a.startswith("number="))
            repo = {"defaultBranchRef": {"name": "main"}, "pullRequest": self.prs[number]}
            return _done(argv, {"data": {"repository": repo}})
        return getattr(self, f"_{args[1]}")(argv, args)

    def _merge(self, argv: list[str], args: list[str]) -> subprocess.CompletedProcess:
        if self.merge_rc:
            return _done(argv, "merge refused", rc=self.merge_rc)
        if self.merge_state == "MERGED":
            self.prs[725].update(state="MERGED", mergedAt="2026-12-23T12:00:00Z", mergeCommit={"oid": "d" * 40})
            self.history.append(("merge", 725, self.prs[725]["baseRefName"]))
            self.after_merge(self)
        return _done(argv)

    def _list(self, argv: list[str], args: list[str]) -> subprocess.CompletedProcess:
        scripted = self.lists.pop(0) if self.lists else None
        if scripted is not None:
            return _done(argv, scripted, rc=1 if isinstance(scripted, str) else 0)
        base = args[args.index("--base") + 1]
        return _done(argv, [p for p in self.prs.values() if p["state"] == "OPEN" and p["baseRefName"] == base])

    def _view(self, argv: list[str], args: list[str]) -> subprocess.CompletedProcess:
        number = int(args[2])
        return _done(argv, "/home/me/secret: boom", rc=1) if number in self.unreadable else _done(argv, self.prs[number])

    def _edit(self, argv: list[str], args: list[str]) -> subprocess.CompletedProcess:
        number, base = int(args[2]), args[args.index("--base") + 1]
        if number in self.denied:
            return _done(argv, "HTTP 403 token=/home/me/secret", rc=1)
        if number not in self.ignored:
            self.prs[number]["baseRefName"] = base
            self.history.append(("edit", number, base))
        return _done(argv)

    def edits(self) -> list[int]:
        return [int(c[2]) for c in self.calls if c[:2] == ["pr", "edit"]]

    def state(self, *numbers: int) -> list[tuple[str, str]]:
        return [(self.prs[n]["state"], self.prs[n]["baseRefName"]) for n in numbers]


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.home = self.enterContext(isolated_hermes_home(stores=True))

    def land(self, forge: Any, repo: str = REPO, number: Any = 725, **kw: Any) -> dict[str, Any]:
        from factonio.foundation.git_cli import use_runner
        from factonio.repos import land_change

        from factonio import ledger
        from tests._repo_fixtures import seed_review
        from tests.test_merge_method_and_ask_defaults import _register

        if not ledger.read("t-parent"):
            if repo == REPO:
                _register(Path(os.environ["HERMES_HOME"]), repo, checkout=False)
            base = forge.prs[number]["baseRefName"] if isinstance(forge, Gh) else "main"
            seed_review("t-parent", {"code": "t_parent_code", "behavior": "t_parent_behavior"}, repository=repo, change=number,
                        head=HEAD, base=base, verdicts={"code": "pass", "behavior": "pass"})
        with use_runner(forge):
            return land_change(repo, number, **{"expected_head_sha": HEAD, "check_trunk_drift": False, **kw})

    def landed(self, forge: Any, **kw: Any) -> dict[str, Any]:
        """The ``child_protection`` of a confirmed landing, equal in the result and in its one Trail row."""
        res = self.land(forge, **kw)
        self.assertEqual((res["ok"], res["merged"]), (True, True), res)
        (row,) = _trail_rows("land_change")
        self.assertEqual(row["evidence"]["child_protection"], res["child_protection"])
        self.assertFalse(any("--delete-branch" in c for c in getattr(forge, "calls", [])))
        return res["child_protection"]

    def outcomes(self, report: dict[str, Any]) -> list[tuple[int, str, Optional[str]]]:
        for child in report["children"]:
            self.assertEqual(set(child), {"change_id", "outcome", "base_branch", "reason"})
            self.assertTrue(child["reason"])
        return [(c["change_id"], c["outcome"], c["base_branch"]) for c in report["children"]]


class TestInventory(_Case):
    def test_inventory_moves_every_open_direct_child_and_nothing_else(self) -> None:
        gh = Gh({1000: {"isDraft": True}, 731: {}, 730: {"isCrossRepository": True, "headRefName": PARENT},
                 732: {"baseRefName": "child/731"}, 733: {"baseRefName": "main"}, 734: {"state": "CLOSED"},
                 735: {"state": "MERGED"}})
        heads = {n: p["headRefOid"] for n, p in gh.prs.items()}
        report = self.landed(gh)
        self.assertEqual(self.outcomes(report), [(730, MOVED, "main"), (731, MOVED, "main"), (1000, MOVED, "main")])
        self.assertEqual((report["branch_action"], report["discovery"]), ("kept", "complete"))
        self.assertIn("no forge delete rules that out", report["reason"])
        self.assertEqual(gh.history, [("merge", 725, "main"), ("edit", 730, "main"), ("edit", 731, "main"),
                                      ("edit", 1000, "main")])
        self.assertEqual(gh.state(732, 733, 734, 735),
                         [("OPEN", "child/731"), ("OPEN", "main"), ("CLOSED", PARENT), ("MERGED", PARENT)])
        self.assertEqual({n: p["headRefOid"] for n, p in gh.prs.items()}, heads)

    def test_inventory_follows_a_parent_onto_its_approved_non_default_base(self) -> None:
        gh = Gh({730: {}}, base="release")
        self.assertEqual(self.outcomes(self.landed(gh, allow_stacked_merge=True)), [(730, MOVED, "release")])
        self.assertEqual(gh.state(730), [("OPEN", "release")])

    def test_inventory_that_is_not_complete_is_never_reported_as_an_empty_stack(self) -> None:
        row = pull(730, "child/730", PARENT, "b" * 40)
        blank = {**row, "baseRefName": ""}
        for label, lists, moved in (
            ("unreadable", ["boom", "boom"], []), ("overflow", [[row] * 1001] * 2, []), ("not a list", [{}, {}], []),
            ("malformed row", [[row, blank]] * 2, []), ("only before", [None, "boom"], [730]),
            ("only after", ["boom", None], [730]),
        ):
            with self.subTest(label), isolated_hermes_home(stores=True):
                gh = Gh({730: {}})
                gh.lists = list(lists)
                report = self.landed(gh)
                self.assertEqual((report["discovery"], report["branch_action"]), ("incomplete", "kept"))
                self.assertIn("no complete list", report["reason"])
                self.assertEqual((gh.edits(), [c[0] for c in self.outcomes(report)]), (moved, moved))
                self.assertEqual(gh.state(730), [("OPEN", "main" if moved else PARENT)])

    def test_inventory_never_matches_a_same_named_branch_of_a_fork_or_unknown_parent(self) -> None:
        for label, parent in (("fork", {"isCrossRepository": True, "headRepository": {"nameWithOwner": "me/sample"}}),
                              ("unknown", {"isCrossRepository": None}),
                              ("contradictory", {"headRepository": {"nameWithOwner": "me/sample"}})):
            with self.subTest(label), isolated_hermes_home(stores=True):
                gh = Gh({730: {}}, **parent)
                report = self.landed(gh)
                self.assertEqual((report["discovery"], report["children"], gh.edits()), ("incomplete", [], []))
                self.assertEqual(report["reason"].count("not confirmed to be in this repository"), 1)
                self.assertNotIn("protected", report["reason"])

    def test_inventory_of_a_permanent_source_branch_is_reported_but_not_moved(self) -> None:
        gh = Gh({730: {"baseRefName": "main"}}, base="release", headRefName="main")
        report = self.landed(gh, allow_stacked_merge=True)
        self.assertEqual((self.outcomes(report), gh.edits()), ([(730, KEPT, "main")], []))
        self.assertIn("permanent branch", report["reason"])

    def test_inventory_of_a_long_lived_release_branch_keeps_every_base(self) -> None:
        protected = "protected on the forge, so it is a long-lived branch"
        unknown = "did not say whether the source branch is protected"
        for label, head_ref, why in (
            ("classic rule", {**UNPROTECTED, "branchProtectionRule": {"id": "BPR_1"}}, protected),
            ("rule seen without admin access", {**UNPROTECTED, "refUpdateRule": {"pattern": "release"}}, protected),
            ("ruleset", {**UNPROTECTED, "rules": {"totalCount": 1}}, protected),
            ("not said", {"name": "release"}, unknown), ("no branch", None, unknown),
        ):
            with self.subTest(label), isolated_hermes_home(stores=True):
                gh = Gh({730: {"baseRefName": "release"}, 731: {"baseRefName": "release"}}, headRefName="release",
                        headRef=head_ref)
                report = self.landed(gh, delete_branch=True)
                self.assertEqual(self.outcomes(report), [(730, KEPT, "release"), (731, KEPT, "release")])
                self.assertEqual((gh.edits(), gh.state(730, 731)), ([], [("OPEN", "release")] * 2))
                for text in (report["reason"], *(c["reason"] for c in report["children"])):
                    self.assertIn(why, text)
                self.assertEqual(report["branch_action"], "unknown" if head_ref is None else "kept")

    def test_inventory_moves_no_child_when_the_protection_read_fails(self) -> None:
        gh = Gh({730: {}})
        answer = gh.__call__

        def forge(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
            if any("branchProtectionRule" in a for a in argv):
                return _done(argv, "HTTP 403 token=/home/me/secret", rc=1)
            return answer(argv, **kwargs)
        report = self.landed(forge)
        self.assertEqual((self.outcomes(report), gh.edits()), ([(730, KEPT, PARENT)], []))
        self.assertIn("did not say whether the source branch is protected", report["reason"])
        self.assertNotIn("secret", json.dumps(report))


class TestOutcomes(_Case):
    def test_outcomes_survive_each_childs_own_failure(self) -> None:
        gh = Gh({n: {} for n in (730, 731, 732, 733)})
        gh.denied, gh.ignored, gh.unreadable = {731}, {732}, {733}
        report = self.landed(gh)
        self.assertEqual(self.outcomes(report), [(730, MOVED, "main"), (731, KEPT, PARENT), (732, KEPT, PARENT),
                                                 (733, KEPT, None)])
        self.assertIn("3 child Change(s) were not moved", report["reason"])
        self.assertEqual(report["branch_action"], "kept")
        self.assertNotIn("secret", json.dumps(report))
        self.assertEqual(gh.state(730, 731, 732, 733), [("OPEN", "main")] + [("OPEN", PARENT)] * 3)
        self.assertEqual(sum(c[:2] == ["pr", "merge"] for c in gh.calls), 1)

    def test_outcomes_after_the_edit_are_what_the_forge_reads_back(self) -> None:
        def edited(gh: Gh, change: Callable[[], Any]) -> None:
            original = gh._edit

            def edit(argv: list[str], args: list[str]) -> subprocess.CompletedProcess:
                original(argv, args)
                change()
                return _done(argv, "HTTP 502", rc=1)
            gh._edit = edit  # type: ignore[method-assign]

        for label, change, expected in (
            ("the edit reported an error but landed", lambda gh: None, (730, MOVED, "main")),
            ("the result is unreadable", lambda gh: gh.unreadable.add(730), (730, KEPT, None)),
            ("closed under the edit", lambda gh: gh.prs[730].update(state="CLOSED"), (730, KEPT, "main")),
        ):
            with self.subTest(label), isolated_hermes_home(stores=True):
                gh = Gh({730: {}})
                edited(gh, lambda gh=gh, change=change: change(gh))
                self.assertEqual(self.outcomes(self.landed(gh)), [expected])

    def test_outcomes_report_what_the_forge_did_itself(self) -> None:
        def forge_cleanup(gh: Gh) -> None:  # GitHub's "Automatically delete head branches"
            gh.prs[725]["headRef"] = None
            gh.prs[730]["baseRefName"] = "main"
            gh.prs[731]["state"] = "CLOSED"
            gh.prs[732]["baseRefName"] = "elsewhere"
            gh.prs[733]["state"] = "MERGED"

        gh = Gh({n: {} for n in (730, 731, 732, 733)})
        gh.after_merge = forge_cleanup
        report = self.landed(gh)
        self.assertEqual(self.outcomes(report), [(730, MOVED, "main"), (731, KEPT, PARENT), (732, KEPT, "elsewhere"),
                                                 (733, KEPT, PARENT)])
        self.assertIn("closed", report["children"][1]["reason"])
        self.assertEqual((gh.edits(), report["branch_action"]), ([], "unknown"))
        self.assertIn("Factonio did not delete it", report["reason"])

    def test_outcomes_name_an_existing_branch_and_a_child_that_cannot_target_the_destination(self) -> None:
        gh = Gh({730: {"headRefName": "release"}, 731: {"headRefName": "release", "isCrossRepository": True}},
                base="release")
        report = self.landed(gh, allow_stacked_merge=True)
        self.assertEqual(self.outcomes(report), [(730, KEPT, PARENT), (731, MOVED, "release")])
        self.assertEqual(report["branch_action"], "kept")

    def test_outcomes_say_when_the_trail_row_could_not_be_written(self) -> None:
        with mock.patch("factonio.trail.record_transition", return_value=None):
            gh = Gh({730: {}})
            res = self.land(gh)
            from factonio.trail import landings
            self.assertEqual((res["ok"], res["merged"], len(landings())), (True, True, 1))
            self.assertNotIn("warning", res)
            self.assertEqual(self.outcomes(res["child_protection"]), [(730, MOVED, "main")])
            replay = self.land(Gh({}))
        self.assertEqual(replay["child_protection"], res["child_protection"])
        self.assertEqual(len(landings()), 1)

    def test_outcomes_are_printed_after_the_landing_line(self) -> None:
        from factonio.foundation.git_cli import use_runner

        gh = Gh({730: {}, 731: {}})
        gh.denied, gh.unreadable = {730}, {731}
        from tests.test_merge_method_and_ask_defaults import _register
        _register(self.home, REPO, checkout=False)
        from tests._repo_fixtures import seed_review
        seed_review("t-parent", {"code": "t_c", "behavior": "t_b"}, repository=REPO, change=725,
                    head=HEAD, verdicts={"code": "pass", "behavior": "pass"})
        with use_runner(gh), mock.patch("factonio.trail.record_transition", return_value=None):
            code, out, err = _cli(owner=True)("land-change", REPO, "725", "--expected-head-sha", HEAD)
        lines = out.splitlines()
        self.assertEqual((code, lines[0]), (0, f"Landed {REPO}#725 at {HEAD} (squash)"), (out, err))
        self.assertIn("source branch kept: Factonio kept the source branch: 2 child Change(s) were not moved", lines[1])
        self.assertIn(f"child 730 {KEPT} on {PARENT}: ", lines[2])
        self.assertIn(f"child 731 {KEPT} on an unknown base: ", lines[3])
        self.assertNotIn("Warning:", err)  # the ledger receipt is independent of Trail writes


class TestBoundaries(_Case):
    def test_boundaries_a_late_child_keeps_its_base(self) -> None:
        gh = Gh({730: {}})
        gh.after_merge = lambda gh: gh.prs.update({740: pull(740, "late/confirm", PARENT, "e" * 40)})
        original = gh._edit

        def edit(argv: list[str], args: list[str]) -> subprocess.CompletedProcess:
            gh.prs.setdefault(741, pull(741, "late/edit", PARENT, "f" * 40))  # after the last listing
            return original(argv, args)
        gh._edit = edit  # type: ignore[method-assign]
        report = self.landed(gh)
        self.assertEqual(self.outcomes(report), [(730, MOVED, "main"), (740, MOVED, "main")])
        self.assertEqual((gh.state(741), report["branch_action"]), ([("OPEN", PARENT)], "kept"))

    def test_boundaries_an_explicit_keep_reports_children_without_editing_them(self) -> None:
        gh = Gh({730: {}, 731: {}})

        def closed_and_gone(gh: Gh) -> None:
            gh.prs[731]["state"] = "CLOSED"
            gh.unreadable.add(731)
        gh.after_merge = closed_and_gone
        report = self.landed(gh, delete_branch=False)
        self.assertEqual((self.outcomes(report), gh.edits()), ([(730, KEPT, PARENT), (731, KEPT, None)], []))
        self.assertIn("asked to keep the source branch", report["reason"])

    def test_boundaries_nothing_is_edited_without_a_confirmed_merge(self) -> None:
        for label, setup, kw, queued in (
            ("refused", {}, {"expected_head_sha": "c" * 40}, False), ("failed", {"merge_rc": 1}, {}, False),
            ("queued", {"merge_state": "OPEN"}, {}, True), ("stacked", {"base": "release"}, {}, False),
        ):
            with self.subTest(label), isolated_hermes_home(stores=True):
                gh = Gh({730: {}}, base=str(setup.pop("base", "main")))
                vars(gh).update(setup)
                res = self.land(gh, **kw)
                self.assertEqual((res["merged"], res["queued"]), (False, queued), res)
                self.assertNotIn("child_protection", res)
                self.assertNotIn("child_protection", _trail_rows("land_change")[0]["evidence"])
                self.assertEqual((gh.history, gh.edits(), gh.state(730)), ([], [], [("OPEN", PARENT)]))

    def test_boundaries_an_unexpected_or_unknown_destination_edits_nothing(self) -> None:
        for base, why in (("release", "another branch than the approved one"), (None, "did not confirm which branch")):
            with self.subTest(base=base), isolated_hermes_home(stores=True):
                gh = Gh({730: {}})
                gh.after_merge = lambda gh, base=base: gh.prs[725].update(baseRefName=base)
                res = self.land(gh, expected_base_branch="main")
                self.assertEqual((res["merged"], res["ok"], gh.edits()), (True, base is None, []), res)
                self.assertEqual(self.outcomes(res["child_protection"]), [(730, KEPT, PARENT)])
                self.assertIn(why, res["child_protection"]["reason"])

    def test_boundaries_a_childs_own_pause_is_honored(self) -> None:
        from factonio.foundation.vocabulary import StateUnknown
        from factonio.orchestrator.pause_actions import pause_workstream
        from tests.test_workstream_pause import WS, _board
        from tests.test_workstream_pause_forge import _built

        with _board() as conn:
            _built(conn, "[build] child", branch="child/730", head_sha="b" * 40, pr_number=730)
        self.assertTrue(pause_workstream(WS)["ok"])
        gh = Gh({730: {}, 731: {}})
        report = self.landed(gh)
        self.assertEqual((self.outcomes(report), gh.edits()), ([(730, KEPT, PARENT), (731, MOVED, "main")], [731]))
        self.assertEqual(report["children"][0]["reason"], "its Workstream is paused")
        gate = "factonio.repos.land_children.forge_pause_refusal"
        for answer, why in (({"return_value": {"blocked_by": "state_unknown"}}, "could not be read"),
                            ({"side_effect": StateUnknown("lost")}, "could not be read")):
            with self.subTest(why=why), isolated_hermes_home(stores=True), mock.patch(gate, **answer):
                gh = Gh({730: {}})
                self.assertIn(why, self.landed(gh)["children"][0]["reason"])
                self.assertEqual(gh.edits(), [])

    def test_boundaries_a_pause_is_honored_when_the_build_recorded_only_its_branch(self) -> None:
        from factonio.orchestrator.pause_actions import pause_workstream
        from factonio.repos.pause_gate import forge_pause_refusal
        from tests.test_workstream_pause import WS, _board
        from tests.test_workstream_pause_forge import _built

        with _board() as conn:
            _built(conn, "[build] child", branch="child/730", head_sha="b" * 40)
        self.assertEqual(self.outcomes(self.landed(Gh({730: {}}))), [(730, MOVED, "main")])  # not paused yet
        with isolated_hermes_home(stores=True):
            with _board() as conn:
                _built(conn, "[build] child", branch="child/730", head_sha="b" * 40)
            self.assertTrue(pause_workstream(WS)["ok"])
            self.assertIsNone(forge_pause_refusal(None, REPO, 730, "retargeting"))
            self.assertIsNotNone(forge_pause_refusal(None, REPO, "child/730", "retargeting"))
            # 731 is a fork's own `child/730`, 732 has no record, 733 names no head branch
            gh = Gh({730: {}, 731: {"headRefName": "child/730", "isCrossRepository": True}, 732: {},
                     733: {"headRefName": ""}})
            report = self.landed(gh)
        self.assertEqual(self.outcomes(report), [(730, KEPT, PARENT), (731, MOVED, "main"), (732, MOVED, "main"),
                                                 (733, KEPT, PARENT)])
        self.assertEqual((gh.edits(), gh.state(730)), ([731, 732], [("OPEN", PARENT)]))
        self.assertEqual(report["children"][0]["reason"], "its Workstream is paused")
        self.assertIn("could not be read", report["children"][3]["reason"])

    def test_boundaries_an_unknown_pause_state_of_the_head_branch_keeps_the_child(self) -> None:
        from factonio.foundation.vocabulary import StateUnknown

        def gate(workstream: Any, repo: Any, change: Any, action: str) -> None:
            if change == "child/730":
                raise StateUnknown("lost")
        gh = Gh({730: {}, 731: {}})
        with mock.patch("factonio.repos.land_children.forge_pause_refusal", gate):
            report = self.landed(gh)
        self.assertEqual((self.outcomes(report), gh.edits()), ([(730, KEPT, PARENT), (731, MOVED, "main")], [731]))
        self.assertIn("could not be read", report["children"][0]["reason"])

    def test_boundaries_a_paused_parent_lands_nothing(self) -> None:
        from factonio.orchestrator.pause_actions import pause_workstream
        from tests.test_workstream_pause import WS, _board
        from tests.test_workstream_pause_forge import _built

        with _board() as conn:
            _built(conn, "[build] parent", branch=PARENT, head_sha=HEAD, pr_number=725)
        self.assertTrue(pause_workstream(WS)["ok"])
        gh = Gh({730: {}})
        res = self.land(gh)
        self.assertEqual((res["check"], gh.calls), ("workstream_paused", []), res)


class Glab:
    """One GitLab project: !21 (``stack/parent`` onto ``main``) and its open children."""

    def __init__(self, *children: int) -> None:
        self.mrs = {21: self.mr(21, PARENT, "main", HEAD), **{n: self.mr(n, f"child/{n}", PARENT, "b" * 40)
                                                              for n in children}}
        self.calls: list[list[str]] = []
        self.branch: tuple[int, str] = (0, "{}")

    @staticmethod
    def mr(iid: int, head: str, base: str, sha: str) -> dict[str, Any]:
        return {"iid": iid, "state": "opened", "sha": sha, "source_branch": head, "target_branch": base,
                "source_project_id": 1, "target_project_id": 1, "detailed_merge_status": "mergeable",
                "web_url": f"https://gitlab.com/grp/sample/-/merge_requests/{iid}",
                "head_pipeline": {"id": 9, "sha": sha, "status": "success"}}

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        if argv[:3] != ["glab", "api", "--method"]:
            raise AssertionError(f"unexpected tool {argv}")
        self.calls.append(argv)
        method, (path, _, query) = argv[3], argv[4].removeprefix("projects/grp%2Fsample").partition("?")
        if method == "PUT":
            assert path == "/merge_requests/21/merge", argv
            self.mrs[21].update(state="merged", merge_commit_sha="d" * 40, merged_at="2026-12-23T12:00:00Z")
            return _done(argv, {})
        if path.startswith("projects/1/repository/branches/"):
            return _done(argv, self.branch[1], rc=self.branch[0])
        if path == "/merge_requests":
            return _done(argv, [m for m in self.mrs.values() if m["state"] == "opened"
                                and m["target_branch"] == PARENT and "target_branch=stack%2Fparent" in query])
        if path.endswith("/approvals"):
            return _done(argv, {"approved": True})
        if path.endswith("/jobs"):
            return _done(argv, [{"name": "ci", "status": "success"}])
        if path.count("/") == 3:  # discussions, pipelines
            return _done(argv, [])
        return _done(argv, self.mrs[int(path.rsplit("/", 1)[1])])


class TestForges(_Case):
    def test_forges_gitlab_never_asks_to_remove_the_source_and_reports_each_child(self) -> None:
        from factonio.repos import add_repo

        for keep in (False, True):
            for branch, action in (((0, "{}"), "kept"), ((1, "HTTP 404"), "unknown"), ((1, "HTTP 500"), "kept")):
                with self.subTest(keep=keep, branch=branch), isolated_hermes_home(stores=True) as home:
                    (home / "dev").mkdir()
                    add_repo("https://gitlab.com/grp/sample", local_path=str(home / "dev"), clone=False,
                             inspect_remote=False)
                    glab = Glab(31, 30)
                    glab.branch = branch
                    report = self.landed(glab, repo="grp-sample", number=21, delete_branch=not keep)
                    self.assertEqual(self.outcomes(report), [(30, KEPT, PARENT), (31, KEPT, PARENT)])
                    self.assertEqual((report["discovery"], report["branch_action"]), ("complete", action))
                    (put,) = [c for c in glab.calls if "PUT" in c]
                    self.assertIn("should_remove_source_branch=false", put)
                    self.assertFalse(any("DELETE" in c for c in glab.calls))

    @contextlib.contextmanager
    def _local(self) -> Iterator[tuple[Path, str]]:
        from factonio.repos import add_repo

        with isolated_hermes_home(stores=True) as home, _git_env():
            repo = home / "dev" / "app"
            repo.mkdir(parents=True)
            _git(repo, "init", "-q", "-b", "main")
            _commit(repo, {"a.txt": "a\n"}, "init")
            _git(repo, "checkout", "-q", "-b", "feat/x")
            sha = _commit(repo, {"x.txt": "x\n"}, "x")
            _git(repo, "checkout", "-q", "-b", "feat/y")
            _commit(repo, {"y.txt": "y\n"}, "y")
            _git(repo, "checkout", "-q", "main")
            add_repo("local/app", local_path=str(repo))
            seed_local_verification("local/app", "feat/x", sha)
            yield repo, sha

    def test_forges_a_local_landing_reports_its_own_branch_and_leaves_others(self) -> None:
        from factonio.repos import land_change

        def refs(repo: Path) -> dict[str, str]:
            lines = _git(repo, "for-each-ref", "--format=%(refname:lstrip=2) %(objectname)", "refs/heads").splitlines()
            return dict(line.split() for line in lines)

        def dirty(repo: Path) -> None:
            _git(repo, "worktree", "add", "-q", str(repo / ".worktrees" / "t_0a1b2c"), "feat/x")
            (repo / ".worktrees" / "t_0a1b2c" / "notes.txt").write_text("wip\n", encoding="utf-8")

        for label, setup, delete, action, why in (
            ("released", None, True, "deleted", "exact landed commit"), ("kept", None, False, "kept", "asked to keep"),
            ("held", dirty, True, "kept", "untracked file"),
        ):
            with self.subTest(label), self._local() as (repo, sha):
                other = refs(repo)["feat/y"]
                if setup is not None:
                    setup(repo)
                res = land_change("local-app", "feat/x", expected_head_sha=sha, workstream="t-pub", delete_branch=delete)
                self.assertTrue(res["merged"], res)
                report = res["child_protection"]
                self.assertEqual((report["branch_action"], report["discovery"], report["children"]),
                                 (action, "not_applicable", []), res)
                self.assertIn(why, report["reason"])
                self.assertEqual(refs(repo)["feat/y"], other)
                self.assertEqual("feat/x" in refs(repo), action == "kept")
                self.assertEqual(_trail_rows("land_change")[0]["evidence"]["child_protection"], report)

    def test_forges_a_local_release_is_never_guessed(self) -> None:
        from factonio.repos.child_protection import local_report

        empty = {"held": [], "errors": [], "branches_deleted": []}
        for exists in (None, False):
            report = local_report("feat/x", empty, delete_requested=True, branch_exists=exists)
            self.assertEqual(report["branch_action"], "unknown")
        failed = local_report("feat/x", empty, delete_requested=True, branch_exists=True)
        self.assertEqual(failed["branch_action"], "kept")
        self.assertIn("release failed", failed["reason"])
        self.assertNotIn(os.sep + "home", failed["reason"])


if __name__ == "__main__":
    unittest.main()
