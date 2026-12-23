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
