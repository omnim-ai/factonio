"""When a recorded Verify round had the specialist clearance it asked for (read-only).

`specialist_gate` answers whether a revision is clear now, under today's policy. This answers what the round itself had
recorded: its own required roster and policy revision, the attempt that counted at each time and the owner countersign
that covered it. A later policy therefore neither takes that clearance away nor supplies it, and a round recorded without a
required reviewer asked for none.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..config.config.specialists import parse_roster, required_policy_revision, stored_policy, validate_policy
from ..foundation.vocabulary import RERUN_SPECIALIST_DECISION
from ..trail.countersign import SPECIALIST_COUNTERSIGN_DECISION, specialist_countersign_covers
from ..verification.rounds import effective_roster
from .roster_index import repo_spellings
from .specialist_gate import RepoRounds, recorded_decision, recorded_expectation, repo_index, read_cards, roster_card_ids

Row = Mapping[str, Any]


class Clearance(NamedTuple):
    """One way a round was clear: once every one of ``cards`` had completed and, if ``signed``, from that place in the
    Trail on, but never after any of the rows ``until``."""

    cards: tuple[str, ...] = ()
    signed: Optional[int] = None
    until: tuple[Row, ...] = ()


class _Signs(NamedTuple):
    by_round: dict[str, list[Row]]
    by_id: dict[str, Row]


def asks_for_review(entry: Row) -> bool:
    """Whether the stored policy requires a specialist now (an invalid one does): what Cards of no round are held to."""
    try:
        return required_policy_revision(validate_policy(stored_policy(entry))) is not None
    except ValueError:
        return True


def recorded_clearances(entry: Row, rows: Sequence[Row], wanted: Mapping[str, Row], board: sqlite3.Connection
                        ) -> dict[str, list[Clearance]]:
    """Every `Clearance` of the ``wanted`` rounds (round id -> the target it is judged for), from one pass over the Trail
    ``rows`` (append order) and one read of their specialists' Cards."""
    spellings = repo_spellings(entry)
    mine = [r for r in rows if r["repo_slug"] in spellings]
    index = repo_index(entry, [*(dict(r) for r in reversed(mine) if r["decision"] != RERUN_SPECIALIST_DECISION and not r["is_superseded"]),
                               *(dict(r) for r in mine if r["decision"] == RERUN_SPECIALIST_DECISION)])
    rounds = {str(r["id"]): r for r in mine if str(r["id"]) in wanted}
    ids = roster_card_ids([(r, index.roster_of(r)) for r in rounds.values()])
    cards = read_cards(ids, index.owners(), board)
    signs = _signs(mine)
    return {rid: list(_clearances(entry, wanted[rid], row, index, cards, signs)) for rid, row in rounds.items()}


def _signs(rows: Sequence[Row]) -> _Signs:
    found = _Signs({}, {})
    for row in rows:
        if row["decision"] == SPECIALIST_COUNTERSIGN_DECISION:
            found.by_id[str(row["id"])] = row
            found.by_round.setdefault(str(row["evidence"].get("round_id")), []).append(row)
    return found


def _clearances(entry: Row, target: Row, row: Row, index: RepoRounds, cards: Row, signs: _Signs) -> Iterator[Clearance]:
    """Each accepted rerun ends what the attempts before it had cleared, and may clear the round again."""
    roster = parse_roster(row["evidence"].get("specialists"))
    if roster is None:
        return
    if roster["policy_revision"] is None:
        yield Clearance()
        return
    lost = [r for r in index.reruns_of(None) if r["seq"] > row["seq"] and r.get("workstream") in (row.get("workstream"), "", None)][:1]
    reruns = index.reruns_of(str(row["id"]))
    for at in range(len(reruns) + 1):
        folded = effective_roster(row, roster, reruns[:at], repo=index.repo)
        if folded["attempts_error"] is not None:
            return
        until = (*reruns[at:at + 1], *lost)
        shown, decision = recorded_decision(index.repo, (dict(row), folded, 1), cards)
        asked = tuple(str(r["card_id"]) for r in shown["reviewers"] if r["role"] == "required")
        if decision.state == "pass":
            yield Clearance(asked, None, until)
        elif (expected := recorded_expectation(entry, target, shown, decision)) is not None:
            for sign in signs.by_round.get(str(row["id"]), ()):
                ended = [signs.by_id.get(str(i)) for i in sign["superseded_by"]]
                if None not in ended and specialist_countersign_covers({**sign, "is_superseded": False}, expected):
                    yield Clearance(asked, sign["seq"], (*until, *(r for r in ended if r is not None)))
