"""Recorded histories of a repeated blocker below the Retry limit, for the early assessment cases of test_retry_limit, and
the zero-I/O cases over them that it runs first."""

from __future__ import annotations

import unittest
from typing import Any, Callable, Optional, Sequence

from tests.test_findings_ledger import REPO, SHA1, SHA2, SHA3, _seed, card, run
from factonio.verification import findings_ledger as fl, retry_assessment as ra  # its import puts src/ on the path

BLOCKER = {"rule": "r1", "kind": "code", "severity": "blocking", "location": "a.py:1", "issue": "bad", "input": "i",
           "observed": "o", "expected": "e"}
Board = tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]  # Cards and run metadata by Card id
Edit = Callable[[Board], None]


def _open(*ids: str, status: str = "open") -> list[dict[str, str]]:
    return [{"id": i, "status": status, "evidence": "re-ran"} for i in ids]


def _corrects(*ids: str, proof: str = "p") -> list[dict[str, Any]]:
    return [{"finding_ids": list(ids), "scope": "s", "proof": proof}]


def repeat_facts(*edits: Edit, lane: str = "code") -> Board:
    """Build ``t_b1`` rejected by ``lane`` with ``t_v1#1``; Build ``t_b2`` reports it corrected on a new head of the same
    Change; ``t_v2`` of that lane rejects ``t_b2`` with that id open. ``edits`` change the recorded facts first."""
    tasks = {"t_b1": card("t_b1", "build", 0), "t_v1": card("t_v1", lane, 1), "t_b2": card("t_b2", "build", 2),
             "t_v2": card("t_v2", lane, 3)}
    tasks["t_v1"]["parents"], tasks["t_v2"]["parents"] = ("t_b1",), ("t_b2",)
    change = {"pr_number": 7, "repo": REPO}
    runs: dict[str, dict[str, Any]] = {
        "t_b1": {**change, "head_sha": SHA1}, "t_v1": {"verdict": "reject", "findings": [BLOCKER], "head_sha": SHA1},
        "t_b2": {**change, "head_sha": SHA2, "corrections": _corrects("t_v1#1")},
        "t_v2": {"verdict": "reject", "findings": [], "prior_findings": _open("t_v1#1"), "head_sha": SHA2}}
    for edit in edits:
        edit((tasks, runs))
    from factonio.verification.review_correction import SEED_BRANCH_RE, correction_failures, header_stamp
    for cid, meta in runs.items():
        if cid not in tasks or not tasks[cid]["title"].startswith("[build]"):
            continue
        tasks[cid]["seed_branch"] = header_stamp(SEED_BRANCH_RE, tasks[cid]["body"])
        if meta.get("corrections"):
            if correction_failures(meta, [F1]):
                # A rejected claim never enters the handoff.
                meta.pop("corrections")
            else:
                tasks[cid]["mandatory"] = (F1,)
    return tasks, runs


def repeat_board(*edits: Edit, lane: str = "code") -> None:
    """Record `repeat_facts` in the current Hermes home."""
    tasks, runs = repeat_facts(*edits, lane=lane)
    _seed(list(tasks.values()), {cid: [run(**meta)] for cid, meta in runs.items()})


def confirmed_repeats(*edits: Edit, lane: str = "code", outcome_only: Sequence[str] = ()) -> list[str]:
    """`repeated_blockers` of the same facts, without a board. The ``outcome_only`` Cards record no Verdict field, only
    the outcome ``changes_requested``."""
    facts, metas = repeat_facts(*edits, lane=lane)
    tasks, runs = list(facts.values()), {cid: [run(**meta)] for cid, meta in metas.items()}
    runs.update({cid: [{**run(**{**metas[cid], "verdict": None}), "outcome": "changes_requested"}] for cid in outcome_only})
    from tests._finding_builds import projected
    runs["t_v1"][0]["id"] = 5
    for task in tasks:
        if task.get("mandatory"):
            task["sources"] = {F1: ["5", SHA1]}
    tasks = projected(tasks, runs)
    return ra.repeated_blockers(fl.build_findings_ledger(tasks, runs, [], unit="u1"), fl.review_reports(tasks, runs, unit="u1"),
                                fl.unit_builds(tasks, "u1"), tasks, runs, repo=REPO)


def archive(card_id: str) -> None:
    """Archive one Card as the owner's `hermes kanban archive` does."""
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        assert kanban_db.archive_task(conn, card_id)


def _meta(cid: str, **values: Any) -> Edit:
    return lambda board: board[1][cid].update(values)


def _header(cid: str, line: str) -> Edit:
    return lambda board: board[0][cid].update(body=board[0][cid]["body"].replace("\n", f"\n{line}\n", 1))


def _add(cid: str, kind: str, n: int, parent: Optional[str] = None, header: str = "", **meta: Any) -> Edit:
    def edit(board: Board) -> None:
        board[0][cid] = {**card(cid, kind, n, header=header), "parents": (parent,) if parent else ()}
        board[1][cid] = meta
    return edit


def _local(cid: str, branch: str) -> Edit:
    return _meta(cid, pr_number=None, repo=None, branch=branch)


F1 = "t_v1#1"
FIXED = _open(F1, status="fixed")
_PANEL = "- Verification panel: `vp_abc` (rigor=`high`, vendor=`v`, model=`m`)"
# Recorded histories that confirm the repeat of ``F1`` through other links, each at one Retry used.
LINKED: dict[str, tuple[Edit, ...]] = {
    "a repair two rounds later": (  # its Build follows a pass, so it is not charged
        _meta("t_v2", verdict="pass", prior_findings=[]), _header("t_v2", "- Prior findings: none"),
        _add("t_b3", "build", 5, pr_number=7, repo=REPO, head_sha="3" * 40, corrections=_corrects(F1)),
        _add("t_v3", "code", 6, "t_b3", verdict="reject", prior_findings=_open(F1), head_sha="3" * 40)),
    "a split panel": (_add("t_v2b", "code", 4, "t_b2", verdict="pass", head_sha=SHA2), _header("t_v2", _PANEL),
                      _header("t_v2b", _PANEL)),
    "a seeded local Retry": (
        _local("t_b1", "f/one"), _local("t_b2", "f/two"), _header("t_b2", "- Seed branch: `f/one`"),
        _header("t_v2", f"- Repository: `{REPO}` (`/r`)\n- Local branch target: `f/two` (base=`main`, head=`{SHA2}`)")),
    "a stamped check target": (_header("t_v2", f"- Pull Request: `{REPO}#7`"), _meta("t_v2", pr_number=7, repo="svc")),
}
# Recorded histories that are no confirmed repeat, by what each lacks.
CONTROLS: dict[str, tuple[Edit, ...]] = {
    "same head": (_meta("t_b2", head_sha=SHA1), _meta("t_v2", head_sha=SHA1)),
    "identical wording, earlier cause fixed": (_meta("t_v2", findings=[BLOCKER], prior_findings=FIXED),),
    "carried open without a report": (_meta("t_v2", findings=[BLOCKER], prior_findings=[]),),
    "id reported twice": (_meta("t_v2", prior_findings=_open(F1, F1)),),
    "no correction": (_meta("t_b2", corrections=None),),
    "correction of another id": (_meta("t_b2", corrections=_corrects("t_v1#2")),),
    "correction without proof": (_meta("t_b2", corrections=_corrects(F1, proof=" ")),),
    "malformed correction ids": (_meta("t_b2", corrections=[{"finding_ids": F1, "scope": "s", "proof": "p"}]),),
    "repair not completed": (lambda board: board[0]["t_b2"].update(status="blocked"),),
    "unknown first head": (_meta("t_v1", head_sha=None),), "unknown second head": (_meta("t_v2", head_sha="abc"),),
    "another Change": (_meta("t_b2", pr_number=8),),
    "no recorded Change": (_meta("t_b1", pr_number=None), _meta("t_b2", pr_number=None)),
    "check of another Change": (_header("t_v2", f"- Pull Request: `{REPO}#9`"),),
    "unseeded local branch": (_local("t_b1", "f/one"), _local("t_b2", "f/two")),
    "first Verdict no reject": (_meta("t_v1", verdict="pass"),),
    "second Verdict no reject": (_meta("t_v2", verdict="inconclusive"),),
    "another lane": (_add("t_v2", "behavior", 3, "t_b2", verdict="reject", findings=[BLOCKER], head_sha=SHA2,
                          prior_findings=_open(F1)),),
    "a newer pass governs": (_add("t_v3", "code", 4, "t_b2", "- Prior findings: none\n", verdict="pass",
                                  head_sha=SHA2),),
}


def replaced(*edits: Edit, lane: str = "code", outcome_only: Sequence[str] = ()) -> list[str]:
    """`confirmed_repeats` once PR #8 replaced PR #7: ``t_v2`` and, after the repair ``t_b3`` on a new head, ``t_v3``
    both reject PR #8 with PR #7's ``F1`` open."""
    return confirmed_repeats(
        _meta("t_b2", pr_number=8), _add("t_b3", "build", 10, pr_number=8, repo=REPO, head_sha=SHA3, corrections=_corrects(F1)),
        _add("t_v3", lane, 11, "t_b3", verdict="reject", prior_findings=_open(F1), head_sha=SHA3), *edits, lane=lane,
        outcome_only=outcome_only)


_OTHER_RUN = f"- Prior finding sources: `{F1}`=`99`@`{SHA1}`"
_LATER = (_add("t_b4", "build", 20, pr_number=8, repo=REPO, head_sha="4" * 40, corrections=_corrects(F1)),
          _add("t_v4", "code", 21, "t_b4", verdict="reject", prior_findings=_open(F1), head_sha="4" * 40))
# `replaced` histories that still confirm the repeat of ``F1``, once.
REPLACED: dict[str, tuple[Edit, ...]] = {
    "several earlier rejections": _LATER,
    "a silent round between": (_meta("t_v3", findings=[BLOCKER], prior_findings=[]), *_LATER),
    "the original Change too": (_meta("t_b2", pr_number=7), _meta("t_b3", pr_number=7)),
    "a seeded local Retry": (_local("t_b2", "f/one"), _local("t_b3", "f/two"), _header("t_b3", "- Seed branch: `f/one`")),
}
# `replaced` histories with one link of the pair on PR #8 missing.
REPLACED_CONTROLS: dict[str, tuple[Edit, ...]] = {
    "first carried without a report": (_meta("t_v2", findings=[BLOCKER], prior_findings=[]),),
    "first reported twice": (_meta("t_v2", prior_findings=_open(F1, F1)),),
    "first reported fixed": (_meta("t_v2", findings=[BLOCKER], prior_findings=FIXED),),
    "first on another source run": (_header("t_v2", _OTHER_RUN),),
    "first Verdict no reject": (_meta("t_v2", verdict="inconclusive"),),
    "first superseded by a pass": (_add("t_v2b", "code", 4, "t_b2", verdict="pass", head_sha=SHA2, prior_findings=FIXED),),
    "first in another lane": (_add("t_v2", "behavior", 3, "t_b2", verdict="reject", findings=[BLOCKER], head_sha=SHA2,
                                   prior_findings=_open(F1)),),
    "first on a third PR": (_meta("t_b2", pr_number=9),),
    "first check of another Change": (_header("t_v2", f"- Pull Request: `{REPO}#9`"),),
    "first head unknown": (_meta("t_v2", head_sha="abc"),),
    "same head": (_meta("t_b3", head_sha=SHA2), _meta("t_v3", head_sha=SHA2)),
    "two panel reports of one round": (
        _meta("t_v2", findings=[BLOCKER], prior_findings=[]), _header("t_v3", _PANEL),
        _add("t_v3b", "code", 12, "t_b3", f"{_PANEL}\n", verdict="reject", prior_findings=_open(F1), head_sha="4" * 40)),
    "latest on another source run": (_header("t_v3", _OTHER_RUN),),
    "latest on a third PR": (_meta("t_b3", pr_number=9),),
    "latest Verdict no reject": (_meta("t_v3", verdict="inconclusive"),),
    "latest head unknown": (_meta("t_v3", head_sha=None),),
    "latest repair without a correction": (_meta("t_b3", corrections=None),),
    "correction only before the first": (_meta("t_b2", corrections=_corrects(F1)), _meta("t_b3", corrections=None)),
}


def reran(ended: Optional[int], *edits: Edit, first: int = 11, lane: str = "code") -> list[str]:
    """`confirmed_repeats` once ``t_v1`` has two rejecting runs: 5, then the selected 9, which ``ended`` then. The repair
    Card is created at 102, its first run is ``first`` and a later attempt completes it; ``t_v2`` read run 9."""
    facts, metas = repeat_facts(_header("t_v2", f"- Prior finding sources: `{F1}`=`9`@`{SHA1}`"), *edits, lane=lane)
    tasks, runs = list(facts.values()), {cid: [run(**meta)] for cid, meta in metas.items()}
    runs["t_v1"] = [{**runs["t_v1"][0], "id": 5, "ended_at": 101}, {**runs["t_v1"][0], "id": 9, "ended_at": ended}]
    runs["t_b2"] = [{"id": first, "outcome": "crashed"}, {**runs["t_b2"][0], "id": 12}]
    from tests._finding_builds import projected
    tasks = projected(tasks, runs)
    return ra.repeated_blockers(fl.build_findings_ledger(tasks, runs, [], unit="u1"), fl.review_reports(tasks, runs, unit="u1"),
                                fl.unit_builds(tasks, "u1"), tasks, runs, repo=REPO)


def _issued(value: str) -> Edit:
    def issue(board: Board) -> None:
        repair = board[0]["t_b2"]
        _header("t_b2", f"- Prior finding sources: {value}")(board)
        try:
            sources = fl.parse_prior_sources_stamp(repair["body"]) or {}
        except ValueError:
            sources = {}
        repair["sources"] = {fid: list(pair) for fid, pair in sources.items()}
    return issue


def _told(run_id: int) -> str:
    return f"\n### Finding Evidence\n\n#### `{F1}`\n- group: g\n- source: Card `t_v1`, run \"{run_id}\", finding 1; lane `code`\n"


def _body(text: str) -> Edit:
    return lambda board: board[0]["t_b2"].update(body=board[0]["t_b2"]["body"] + text)


class TestRepeatedBlockerCore(unittest.TestCase):
    """The pure decisions behind `TestEarlyAssessment`; without a board a failfast mutation run ends at once."""

    def test_only_a_decision_on_this_builds_assessment_ends_a_stored_or_fresh_wait(self):
        plain = "## H\n- Unit: `u1`\n- Previous Build Card: `t_b1` (x)\n- Previous Build Card: `t_b2` (x)\n"
        stored, fresh, gov = ["a#1"], ["b#1"], {"assessment_card_id": "t_as"}
        for name, body, build_id, dec, repeats, expected in (
                ("stored outlives a cleared recheck", ra.stamp_repeated_blockers(plain, stored), "t_b2", None, [], stored),
                ("stored wins over fresh", ra.stamp_repeated_blockers(plain, stored), "t_b2", None, fresh, stored),
                ("stored for another Build", ra.stamp_repeated_blockers(plain, stored), "t_b1", None, [], []),
                ("fresh without a stamp", plain, "t_b2", None, fresh, fresh), ("neither", plain, "t_b2", None, [], []),
                ("decided", ra.stamp_repeated_blockers(plain, stored), "t_b2", gov, fresh, []),
                ("decided for another Build", plain, "t_b3", gov, fresh, fresh)):
            with self.subTest(name):
                tasks = [{"id": "t_as", "title": "[assess] x", "body": body, "created_at": 1}]
                self.assertEqual(ra.early_wait(tasks, "u1", build_id, dec, repeats), expected)
                self.assertEqual(ra.build_assessment(tasks, "u1", build_id) is not None, build_id == "t_b2")
        self.assertEqual(ra.early_wait([], "u1", "t_b2", gov, fresh), fresh)

    def test_only_recorded_links_confirm_a_repeat(self):
        for name, edits in {"code": (), **LINKED}.items():
            with self.subTest(name):
                self.assertEqual(confirmed_repeats(*edits), ["t_v1#1"])
        self.assertEqual(confirmed_repeats(lane="behavior"), ["t_v1#1"])
        for name, edits in CONTROLS.items():
            with self.subTest(name):
                self.assertEqual(confirmed_repeats(*edits), [])

    def test_a_rejection_recorded_only_as_an_outcome_confirms_a_repeat(self):
        for lane in ("code", "behavior"):
            for cards in (("t_v1",), ("t_v2",), ("t_v1", "t_v2")):
                with self.subTest(lane=lane, cards=cards):
                    self.assertEqual(confirmed_repeats(lane=lane, outcome_only=cards), [F1])
        self.assertEqual(confirmed_repeats(*LINKED["a split panel"], outcome_only=("t_v2",)), [F1])
        self.assertEqual(replaced(outcome_only=("t_v2", "t_v3")), [F1])  # the pair on the replacement PR
        self.assertEqual(confirmed_repeats(*CONTROLS["a newer pass governs"], outcome_only=("t_v2",)), [])

    def test_a_panel_still_governing_another_lane_revives_no_superseded_reject(self):
        shared = (_header("t_v2", _PANEL), _add("t_h2", "behavior", 4, "t_b2", f"{_PANEL}\n", verdict="pass", head_sha=SHA2))
        self.assertEqual(confirmed_repeats(*shared), [F1])
        self.assertEqual(confirmed_repeats(*shared, _add("t_v3", "code", 5, "t_b2", verdict="pass", head_sha=SHA2)), [])

    def test_only_a_repair_issued_for_the_selected_finding_run_confirms_a_repeat(self):
        current, stale = f"`{F1}`=`9`@`{SHA1}`", f"`{F1}`=`5`@`{SHA1}`"
        for name, expected, seen in (
                ("stamped with the selected run, tied times", [F1], reran(102, _issued(current))),
                ("a stale read inserted after the rerun", [], reran(101, _issued(stale))),
                ("another head", [], reran(101, _issued(f"`{F1}`=`9`@`{SHA2}`"))),
                ("no recorded run", [], reran(101, _issued(f"`{F1}`=none@`{SHA1}`"))),
                ("stamped without the id", [], reran(101, _issued("none"))),
                ("a malformed stamp", [], reran(101, _issued(current), _issued(current))),
                ("without a recorded source even an earlier run proves nothing", [], reran(101)),
                ("admission records the earlier run", [F1], reran(101, _issued(current))),
                ("unstamped, tied", [], reran(102)), ("unstamped, ended later", [], reran(103)),
                ("unstamped, end unknown", [], reran(None)),
                ("unstamped, first attempt began before the rerun", [], reran(101, first=7)),
                ("prose alone names the selected run", [], reran(101, _body(_told(5) + _told(9)))),
                ("an edit cannot replace the issued source", [F1], reran(101, _issued(current), _body(_told(9) + _told(5)))),
                ("unstamped, its evidence names the replaced run", [], reran(101, _body(_told(9) + _told(5)))),
                ("unstamped, evidence cannot settle a tie", [], reran(102, _body(_told(9)))),
                ("behavior, selected run", [F1], reran(102, _issued(current), lane="behavior")),
                ("behavior, replaced run", [], reran(101, _issued(stale), lane="behavior"))):
            with self.subTest(name):
                self.assertEqual(seen, expected)

    def test_a_carried_finding_repeats_between_two_rejections_of_the_replacement(self):
        for lane in ("code", "behavior"):
            with self.subTest(lane):
                self.assertEqual(replaced(lane=lane), [F1])
        for name, edits in REPLACED.items():
            with self.subTest(name):
                self.assertEqual(replaced(*edits), [F1])
        for name, edits in REPLACED_CONTROLS.items():
            with self.subTest(name):
                self.assertEqual(replaced(*edits), [])
