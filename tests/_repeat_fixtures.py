"""Recorded boards of a repeated blocker below the Retry limit, for the early assessment cases of test_retry_limit."""

from __future__ import annotations

from typing import Any, Callable, Optional

from tests.test_findings_ledger import REPO, SHA1, SHA2, _seed, card, run

BLOCKER = {"rule": "r1", "kind": "code", "severity": "blocking", "location": "a.py:1", "issue": "bad", "input": "i",
           "observed": "o", "expected": "e"}
Board = tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]  # Cards and run metadata by Card id
Edit = Callable[[Board], None]


def _open(*ids: str, status: str = "open") -> list[dict[str, str]]:
    return [{"id": i, "status": status, "evidence": "re-ran"} for i in ids]


def _corrects(*ids: str, proof: str = "p") -> list[dict[str, Any]]:
    return [{"finding_ids": list(ids), "scope": "s", "proof": proof}]


def repeat_board(*edits: Edit, lane: str = "code") -> None:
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
    _seed(list(tasks.values()), {cid: [run(**meta)] for cid, meta in runs.items()})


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
