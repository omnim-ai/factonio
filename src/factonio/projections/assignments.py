"""Public review history. Assignments come from the admitted round, not its Trail copy."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .. import ledger
from ..config.config import contract_version_path, get_root_hermes_home_path
from ..foundation.run_files import intact_version
from ..foundation.validators import validate_workstream_slug
from ..verification.review_record import Round, reviews
from ..verification.use_cases import ASSIGNMENT_KEY, assignment_history


def recorded_rounds(histories: Iterable[list[ledger.Event]]) -> dict[tuple[str, str], Round]:
    return {(r.opened.stream, r.opened.data["round_id"]): r for history in histories
            for rounds in reviews(history, whole=False).values() for r in rounds}


def review_rows(rounds: Iterable[Round]) -> Iterable[dict[str, Any]]:
    """Only public review identity and results. Never expose prior findings or private check content."""
    for review in rounds:
        event = review.opened
        data = event.data
        identity = dict(workstream=event.stream, repo_slug=data["slug"], phase="verify")
        initial = [r["attempts"][0]["card_id"] for r in review.roster["reviewers"]]
        yield dict(identity, id=data["round_id"], ts=event.at, actor=event.actor, decision=event.type,
                   result="spawned", why="Review opened", card_id=data["parent"],
                   evidence=dict(unit=data["unit"], cards=[*[c.card for c in review.checks], *filter(None, initial)]))
        for reviewer in review.roster["reviewers"]:
            for attempt in reviewer["attempts"][1:]:
                yield dict(identity, id=attempt["decision_id"], ts=attempt["ts"], actor=attempt["actor"], decision="action.requested",
                           result="spawned", why=f"Another review by {reviewer['name']}: {attempt['why']}", card_id=attempt["card_id"],
                           evidence=dict(unit=data["unit"], reviewer_id=reviewer["id"], attempt=attempt["attempt"], round_id=data["round_id"]))
        for c in (*review.checks, *review.specialists):
            if report := c.report:
                label = f"{c.lane.title()} Check: {c.verdict}" + (" (late)" if c.late else "")
                yield dict(identity, id=report.id, ts=report.at, actor=report.actor, decision=report.type,
                           result=c.verdict, why=label, card_id=c.card,
                           evidence=dict(unit=data["unit"], lane=c.lane, verdict=c.verdict, late=c.late,
                                         vendor=c.vendor, model=c.model))


def with_assignments(rows: Iterable[Mapping[str, Any]], *, rounds: dict[tuple[str, str], Round] | None = None
                     ) -> list[dict[str, Any]]:
    """Check each distinct contract version once, only for rounds on this page."""
    home, seen = get_root_hermes_home_path(), dict[tuple[str, str], bool]()

    def served(row: Mapping[str, Any]) -> dict[str, Any]:
        nonlocal rounds
        if row.get("decision", row.get("code")) not in ("spawn_verify", "round.opened"):
            return dict(row)
        if rounds is None:
            rounds = recorded_rounds(ledger.histories("round.opened").values())
        workstream = str(row.get("workstream") or "")
        review = rounds.get((workstream, str(row["id"])))
        evidence = dict(row.get("evidence") or {})
        evidence.pop(ASSIGNMENT_KEY, None)

        def intact(sha256: str) -> bool:
            try:
                key = (validate_workstream_slug(workstream), sha256)
            except ValueError:
                return False
            if key not in seen:
                seen[key] = intact_version(home, contract_version_path(*key))
            return seen[key]

        if review and (found := assignment_history(review.opened.data, intact)):
            evidence[ASSIGNMENT_KEY] = found
        return {**row, "evidence": evidence}

    return [served(row) for row in rows]
