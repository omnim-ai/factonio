"""Thin shell (read-only): which Verify round decides one landing.

`read_landing_round` reads every recorded round and publication link of the Repository (`trail.db`, append order) and
every Code Check and Behavior Check (`kanban.db`), or `verify_index` hands over the part of them one Change needs. Either
way `landing_history` parses it and `landing_round` asks the Pure Core `verification.rounds` which Unit the landing is
for and which of its rounds governs. The Verify gate, the specialist review and the store-loss rule of every landing path
read that one answer; `round_records` is also how Verify reuse reads its rounds, so both select from the same facts.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing, suppress
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple, Optional

from ..config.config import get_repo, resolve_repo_slug
from ..foundation.store_kanban import (
    load_runs_by_task, open_kanban_ro, resolve_kanban_db_path, select_list, table_columns, task_workstream,
)
from ..foundation.validators import is_full_sha, parse_forge_repo_spec
from ..foundation.vocabulary import VERIFY_PHASES
from ..trail import query_decisions_in_append_order
from ..verification.panel import card_targets, parse_panel_tag, parse_unit_slug
from ..verification.panel_parts.stamps import classify_phase
from ..verification.pause import round_lane_ids
from ..verification.verify_facts import VerifyFacts as VerifyFacts
from ..verification.rounds import (
    RoundRecord, RoundSubject, RoundTarget, SubjectCard, SubjectClaim, foreign_card_ids, governing_round,
    mixed_roster, resolve_subject, subject_rounds,
)
from .roster_index import repo_spellings

Target = Mapping[str, Any]  # {"pr_number": int} or {"branch": str}
CardRuns = list[tuple[dict[str, Any], list[dict[str, Any]]]]
Links = Mapping[str, list[tuple[str, str]]]
ROUND_DECISIONS = ("spawn_verify", "publish_change")
_CARD_COLUMNS = ("id", "title", "status", "workstream", "skills", "body", "result", "created_at", "assignee")


def landing_claim(workstream: Any = None, card_id: Any = None, panel_id: Any = None) -> SubjectClaim:
    """The caller's own claim (a blank value claims nothing). Never pass an inferred Card here."""
    return SubjectClaim(*(v.strip() if isinstance(v, str) and v.strip() else None for v in (workstream, card_id, panel_id)))


def published_branches(rows: Sequence[Mapping[str, Any]], pr_number: int) -> dict[str, list[tuple[str, str]]]:
    """Branch -> every ``(head_sha, base_branch)`` a ``published`` ``publish_change`` row links to Change
    ``pr_number`` (the only proof that a local-first round belongs to that Change)."""
    links: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        ev = row["evidence"]
        if row["decision"] == "publish_change" and row.get("result") == "published" \
                and ev.get("change_id") == pr_number and isinstance(ev.get("branch"), str):
            links.setdefault(ev["branch"], []).append(recorded_revision(ev))
    return links


def recorded_revision(ev: Mapping[str, Any]) -> tuple[str, str]:
    """The ``(head_sha, base_branch)`` a round and the publication of its branch must share."""
    return str(ev.get("head_sha") or "").lower(), str(ev.get("base_branch") or "")


def round_matches(ev: Mapping[str, Any], target: Target, links: Links) -> bool:
    if "branch" in target:
        return ev.get("pr_number") is None and ev.get("branch") == target["branch"]
    if ev.get("pr_number") == target["pr_number"]:
        return True
    branch = ev.get("branch")
    linked = links.get(branch, []) if ev.get("pr_number") is None and isinstance(branch, str) else []
    return recorded_revision(ev) in linked


def recorded_slugs(repo: str) -> set[str]:
    """Every ``repo_slug`` a row of ``repo`` may carry, registered or not."""
    found = {*repo_spellings(get_repo(repo) or {"repo": repo}), repo.strip(), resolve_repo_slug(repo)} - {""}
    with suppress(ValueError):  # a local-only path has no forge spelling
        found.add(parse_forge_repo_spec(repo.strip(), default_host=None)[1])
    return found


def round_records(rows: Sequence[Mapping[str, Any]], repo: str, slug: str, change: Optional[int]) -> list[RoundRecord]:
    """The `RoundRecord` of every ``spawn_verify`` row among the append-ordered ``rows`` recorded under any spelling of
    ``repo``, named ``slug``; a local branch round published as ``change`` carries that link."""
    spellings = recorded_slugs(repo) | {slug}
    mine = [r for r in rows if r["repo_slug"] in spellings]
    links = {} if change is None else published_branches([r for r in mine if not r["is_superseded"]], change)
    records = []
    for row in mine:
        if row["decision"] != "spawn_verify":
            continue
        ev = row["evidence"] if isinstance(row["evidence"], Mapping) else {}
        linked = change is not None and ev.get("pr_number") is None and round_matches(ev, {"pr_number": change}, links)
        records.append(RoundRecord(str(row["id"]), slug, bool(row["is_superseded"]), ev, tuple(round_lane_ids(ev)),
                                   str(row.get("workstream") or ""), parent=str(row.get("card_id") or "") or None,
                                   linked_change=change if linked else None))
    return records


@dataclass(frozen=True)
class LandingRound:
    """The round deciding one landing. ``readable``: both stores were read; ``refusal``: why the caller's claim does not
    name the one ``subject`` (`SubjectDecision`); ``problem``: why the subject's deciding round is unknown or unusable;
    ``row``: that round's `trail.db` row (``None``: none); ``round_ids``: the subject's active rounds, newest first;
    ``retired``: every round it recorded is superseded; ``cards``: the target's Verify Cards not proven another
    Unit's (``foreign``); ``replaced``: when the round is a Panel, the Cards among them of the subject's other recorded
    Panels; ``needs_head``: the round names no head although an earlier one of the subject did."""

    readable: bool = True
    refusal: Optional[str] = None
    problem: Optional[str] = None
    subject: Optional[RoundSubject] = None
    row: Optional[Mapping[str, Any]] = None
    linked: bool = False
    round_ids: tuple[str, ...] = ()
    retired: bool = False
    cards: CardRuns = field(default_factory=list)
    foreign: frozenset[str] = frozenset()
    replaced: frozenset[str] = frozenset()
    on_board: frozenset[str] = frozenset()
    needs_head: bool = False


def verify_cards_on(conn: sqlite3.Connection) -> CardRuns:
    """`read_verify_cards` on a lent connection; read errors propagate."""
    available = table_columns(conn, "tasks", strict=True)
    if not available:
        return []
    cols = select_list(_CARD_COLUMNS, available)
    tasks = [t for t in (dict(r) for r in conn.execute(f"SELECT {cols} FROM tasks")) if classify_phase(t) in VERIFY_PHASES]
    runs = load_runs_by_task(conn, [t["id"] for t in tasks]) if tasks else {}
    return [(t, runs.get(t["id"], [])) for t in tasks]


def read_verify_cards() -> Optional[CardRuns]:
    """Every Verification card on the board (never filtered by a caller-supplied workstream) with its runs; ``[]``
    without a board, ``None`` when the board cannot be read (fail closed). Strictly read-only."""
    try:
        conn = open_kanban_ro(resolve_kanban_db_path(), strict=True)
        if conn is None:
            return []
        with closing(conn):
            return verify_cards_on(conn)
    except (sqlite3.Error, OSError):
        return None


def _read_rows() -> Optional[list[dict[str, Any]]]:
    try:
        return query_decisions_in_append_order(ROUND_DECISIONS, workstream=None)
    except sqlite3.OperationalError as exc:
        # A `trail.db` whose schema is not created yet holds no rows (deliberately narrow: any other error refuses).
        return [] if str(exc).startswith("no such table") else None
    except (sqlite3.Error, OSError, ValueError):
        return None


class Named(NamedTuple):
    """The one target a Verify Card names: a Change, or a local branch."""

    repo: str
    change: Optional[int]
    branch: Optional[str]


class CheckCard(NamedTuple):
    """One Verify Card with its runs and the target it names (``None``: none)."""

    task: dict[str, Any]
    runs: list[dict[str, Any]]
    named: Optional[Named]


def check_card(task: dict[str, Any], runs: list[dict[str, Any]]) -> CheckCard:
    try:
        pr, local = card_targets(dict(task), [dict(r) for r in runs])
    except (TypeError, ValueError):
        return CheckCard(task, runs, None)  # malformed run metadata names no target
    found = pr if local is None else local
    if not found:
        return CheckCard(task, runs, None)
    repo = str(found.get("repo") or "").lower()
    return CheckCard(task, runs, Named(repo, found.get("number"), None) if local is None else Named(repo, None, local["branch"]))


def _on_target(task: Mapping[str, Any], named: Optional[Named], repo: str, where: RoundTarget, linked: frozenset[str]) -> bool:
    """Whether a Verify Card reviews ``where``; a local-first Card reviews the Change its ``linked`` round became."""
    if named is None or named.repo != repo:
        return False
    if named.branch is not None:
        return str(task["id"]) in linked or named.branch == where.branch
    return where.change is not None and named.change == where.change


@dataclass(frozen=True)
class LandingHistory:
    """Everything recorded about one target, parsed: what `landing_round` decides over for any claim."""

    where: RoundTarget
    checks: Sequence[CheckCard]
    subjects: Sequence[SubjectCard]
    records: Sequence[RoundRecord]
    rows: Mapping[str, Mapping[str, Any]]


def landing_history(full_repo: str, where: RoundTarget, checks: Sequence[CheckCard],
                    rows: Sequence[Mapping[str, Any]]) -> LandingHistory:
    records = round_records(rows, full_repo, where.repo_slug, where.change)
    linked = frozenset(i for r in records if r.linked_change is not None for i in r.card_ids)
    subjects = [SubjectCard(str(c.task["id"]), task_workstream(c.task), parse_unit_slug(c.task.get("body")),
                            _on_target(c.task, c.named, full_repo.lower(), where, linked)) for c in checks]
    return LandingHistory(where, checks, subjects, records, {str(r["id"]): r for r in rows})


def read_landing_round(full_repo: str, target: Target, claim: Optional[SubjectClaim] = None) -> LandingRound:
    """The `LandingRound` of ``target`` for ``claim`` (``None``: the caller claims nothing), from one read of each store."""
    cards, rows = read_verify_cards(), _read_rows()
    if cards is None or rows is None:
        return LandingRound(readable=False)
    where = RoundTarget(resolve_repo_slug(full_repo), target.get("pr_number"), target.get("branch"))
    return landing_round(landing_history(full_repo, where, [check_card(t, runs) for t, runs in cards], rows),
                         claim or SubjectClaim())


def landing_round(history: LandingHistory, claim: SubjectClaim) -> LandingRound:
    """Which Unit the landing ``claim`` describes is for, and the round of ``history`` that decides for it."""
    records, subjects = history.records, history.subjects
    decision = resolve_subject(history.where, claim, records, subjects)
    if decision.subject is None:
        return LandingRound(refusal=decision.refusal)
    foreign = foreign_card_ids(decision.subject, records, subjects)
    mine = {c.id for c in subjects if c.on_target} - foreign
    return _governed(decision.subject, records, subjects, LandingRound(
        refusal=decision.refusal, subject=decision.subject, foreign=foreign, on_board=frozenset(c.id for c in subjects),
        cards=[(c.task, c.runs) for c in history.checks if str(c.task["id"]) in mine]), history.rows)


def _replaced_panel_cards(record: RoundRecord, recorded: Sequence[RoundRecord], cards: CardRuns) -> frozenset[str]:
    if not record.evidence.get("panel_id"):
        return frozenset()
    others = {str(r.evidence.get("panel_id")) for r in recorded} - {str(record.evidence["panel_id"])}
    return frozenset(str(t["id"]) for t, _ in cards if (parse_panel_tag(t.get("body")) or {}).get("panel_id") in others)


def _governed(subject: RoundSubject, records: Sequence[RoundRecord], facts: Sequence[SubjectCard], found: LandingRound,
              rows: Mapping[str, Mapping[str, Any]]) -> LandingRound:
    """``found`` with the subject's governing round (`governing_round`)."""
    recorded = subject_rounds(records, subject)
    active = [r for r in recorded if not r.superseded]
    governing = governing_round(records, subject)
    record = governing.record
    if record is None:
        return replace(found, problem=governing.refusal, retired=bool(recorded) and not active)
    headless = not record.evidence.get("head_sha") and any(is_full_sha(r.evidence.get("head_sha")) for r in active)
    return replace(found, problem=mixed_roster(record, facts), row=rows[record.decision_id],
                   linked=record.linked_change is not None, needs_head=headless,
                   replaced=_replaced_panel_cards(record, recorded, found.cards),
                   round_ids=tuple(r.decision_id for r in reversed(active)))
