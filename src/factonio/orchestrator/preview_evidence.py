"""The one read behind publish previews (#473): what each Unit of a Workstream delivered and which exact revisions passed
verification, by the rules Publish and the Merge Gate apply themselves (`repos.publish_verify`, `repos.specialist_gate`).

Both stores are read once, in one snapshot each, and indexed once (`repos.verify_index`), however many reviews, Units or
rounds there are. Nothing here is written, and no summary of the board decides what counts as verified.

Two questions are asked of that, and neither answers the other. What may be shown or offered is judged by what decides
now. What replaced a review is judged by history (`preview_history`), alike for a local branch and a Change: a
revision that passed while its round governed did replace it, whatever was verified, failed or required since.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping, NamedTuple, Optional, Sequence

from ..config.config import list_repos
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, query_workstream_cards
from ..foundation.validators import is_full_sha
from ..foundation.vocabulary import RERUN_SPECIALIST_DECISION, contains_holdout_reference
from ..projections import specialists
from ..repos import local_round_id
from ..repos.build_records import readable_handoffs, recorded_target
from ..repos.rebase_provenance import UPDATE_DECISIONS, RebaseRequest, recorded_updates
from ..repos.roster_index import repo_spellings
from ..repos.round_scope import ROUND_DECISIONS, verify_cards_on
from ..repos.verify_index import TrailRows, VerifyIndex
from ..trail import merge_only_rows_on, rows_in_append_order_on
from ..trail.countersign import SPECIALIST_COUNTERSIGN_DECISION
from ..verification.land_gate import SPECIALIST_CLEAR_STATES
from ..verification.panel import parse_unit_slug
from ..verification.panel_parts.stamps import REPO_LINE_RE, card_header_block
from ..verification.pause import build_handoff, card_phase
from ..verification.preview import CLOSED, Attempt, Candidate, Review, UnitRef, Verified
from .preview_history import FAULTS, Delivery, Registry, Target, local_verdict, replacements
from .preview_target import Proof


class Evidence(NamedTuple):
    """One Workstream. ``known``: the board has a Card of it; ``archived``: only archived ones. ``builds``: Card id -> its
    place in creation order. ``newest``: what each Unit's last Build on the board delivered. ``verified``: every
    delivery that passed while its round governed and may replace its open review or that offer. ``proofs``: what decides
    now for each reviewed or offered local revision, ``None`` when it could not be judged."""

    known: bool = False
    archived: bool = False
    builds: Mapping[str, int] = {}
    newest: Mapping[UnitRef, Delivery] = {}
    verified: Mapping[UnitRef, tuple[Verified, ...]] = {}
    proofs: Mapping[Target, Optional[Proof]] = {}
    rows: Sequence[Mapping[str, Any]] = ()

    def proof(self, entry: Optional[Mapping[str, Any]], candidate: Candidate) -> Optional[Proof]:
        return self.proofs.get(_pinned(entry, candidate))


def _pinned(entry: Optional[Mapping[str, Any]], c: Candidate) -> Target:
    return Target(str((entry or {}).get("repo") or ""), c.branch, None, c.head_sha, c.base)


def read_evidence(workstream: str, reviews: Collection[Review], board: Optional[sqlite3.Connection],
                  trail: Optional[sqlite3.Connection]) -> Evidence:
    """The `Evidence` of ``workstream`` for what it offers now and for every attempt of ``reviews``, read on the lent
    snapshots (``None``: that store is absent). A store that cannot be read raises."""
    if board is None:
        return Evidence()
    status, cards, runs = query_workstream_cards(Path(), workstream=workstream, conn=board)
    if status != "ok":
        raise ValueError("the board cannot be read")
    rows = [] if trail is None else rows_in_append_order_on(trail, (
        *ROUND_DECISIONS, *UPDATE_DECISIONS, SPECIALIST_COUNTERSIGN_DECISION, RERUN_SPECIALIST_DECISION))
    order = {str(c["id"]): at for at, c in enumerate(cards)}
    registry, recorded = list_repos(), TrailRows(rows)
    history = _deliveries(workstream, cards, _finished(board, workstream), runs, recorded, registry)
    newest = {ref: kept[-1] for ref, found in history.items() if (kept := [d for d in found if not d.archived])}
    attempts = {r.ref: [a for a in r.attempts if a.state != CLOSED] for r in reviews}
    offers = {ref: d for ref, d in newest.items() if any(t.branch is not None for t in d.targets)}
    newer = {ref: _since(found, attempts.get(ref, []), offers.get(ref), order) for ref, found in history.items()}
    pins = [_pinned(registry.get(ref.repo), a.candidate) for ref, mine in attempts.items() for a in mine]
    wanted = list(dict.fromkeys([*pins, *(t for d in offers.values() for t in d.targets)]))
    changes = _change_facts(board, trail) if any(t.number is not None for ds in newer.values() for d in ds for t in d.targets) else {}
    index = VerifyIndex(workstream, cards, runs, recorded, **changes)
    verified = replacements(history, newer, index, registry, board)
    return Evidence(bool(cards), bool(cards) and all(c["status"] == "archived" for c in cards), order, newest, verified,
                    _judged(wanted, index, registry, board, trail), rows)


def _finished(board: sqlite3.Connection, workstream: str) -> frozenset[str]:
    """The Cards of ``workstream`` that were completed and not reopened, also when they were archived since."""
    return frozenset(str(row[0]) for row in board.execute(
        f"SELECT id FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ? AND (status = 'done' OR "
        "status = 'archived' AND completed_at IS NOT NULL)", (workstream,)))


def _change_facts(board: sqlite3.Connection, trail: Optional[sqlite3.Connection]) -> dict[str, Any]:
    """What only a Change needs."""
    try:
        merge_only: Optional[list[dict[str, Any]]] = [] if trail is None else merge_only_rows_on(trail)
    except ValueError:  # one unreadable record withholds the proof of every Change, not of a local branch
        merge_only = None
    return {"merge_only": merge_only, "checks": verify_cards_on(board)}


# --- what was delivered ------------------------------------------------------------------------------------------


def _deliveries(workstream: str, cards: Iterable[Mapping[str, Any]], finished: Collection[str],
                runs: Mapping[str, list[dict[str, Any]]], recorded: TrailRows, registry: Registry) -> dict[UnitRef, list[Delivery]]:
    """Every ``finished`` Build, archived since or not, by the Unit it belongs to, oldest first."""
    found: dict[UnitRef, list[Delivery]] = {}
    for card in cards:
        if str(card["id"]) not in finished or card_phase(card) != "build":
            continue
        try:
            ref, delivery = _delivery(workstream, card, runs.get(str(card["id"])) or [], recorded, registry)
        except (TypeError, ValueError):  # a malformed handoff names no revision and no Unit
            continue
        if ref is not None:
            found.setdefault(ref, []).append(delivery._replace(archived=card["status"] == "archived"))
    return found


def _delivery(workstream: str, card: Mapping[str, Any], runs: list[dict[str, Any]], recorded: TrailRows,
              registry: Registry) -> tuple[Optional[UnitRef], Delivery]:
    """The Unit is the ``- Unit:`` stamp, else the exact branch the Build's newest handoff names, also when it delivered
    a Change. Without either it is ``None``: an unknown Unit is never matched with another."""
    build, unit = str(card["id"]), parse_unit_slug(card.get("body"))
    handoff, _, target = recorded_target(card, runs)
    if _unreadable_since(readable_handoffs(runs)):
        handoff, target = {}, {}
    entry = _repository(card, target.get("repo"), registry)
    if entry is None:
        return None, Delivery(build, ())
    branch = handoff.get("branch")
    named = f"unit:{unit}" if unit else f"branch:{branch.strip()}" if isinstance(branch, str) and branch.strip() else None
    ref = None if named is None else UnitRef(str(entry["slug"]), workstream, named)
    return ref, Delivery(build, _targets(workstream, build, entry, handoff, target, recorded))


def _unreadable_since(recorded: list[Optional[dict[str, Any]]]) -> bool:
    """Whether a run after the Build's last readable handoff recorded one that cannot be read: an older handoff does not
    speak for it."""
    last = max((at for at, m in enumerate(recorded) if m is None), default=None)
    return last is not None and not build_handoff([m or {} for m in recorded[last + 1:]])


def _repository(card: Mapping[str, Any], named: Any, registry: Registry) -> Optional[Mapping[str, Any]]:
    """The one registered Repository the Card's stamps and its handoff name."""
    stamps = REPO_LINE_RE.findall(card_header_block(card.get("body")))
    known = {name.lower(): entry for entry in registry.values() for name in repo_spellings(entry)}
    entries = [known.get(str(r).strip().lower()) for r in {*stamps, *([named] if named else [])}]
    slugs = {e["slug"] if e else None for e in entries}
    return entries[0] if len(slugs) == 1 else None


def _targets(workstream: str, build: str, entry: Mapping[str, Any], handoff: Mapping[str, Any],
             target: Mapping[str, Any], recorded: TrailRows) -> tuple[Target, ...]:
    repo, head = str(entry["repo"]), str(target.get("head_sha") or "")
    if not is_full_sha(head) or str(handoff.get("head_sha") or "").strip().lower() != head:
        return ()
    number, branch = target["pr_number"], target["branch"]
    if number is None:
        return (Target(repo, branch, None, head, target["base_branch"]),) \
            if branch and not contains_holdout_reference(branch) else ()
    updates = recorded_updates(RebaseRequest(repo, number, workstream, build, head), entry, recorded.updates(number, head))
    heads = [head, *(u.new_head_sha for u in updates if u.new_head_sha)]
    return tuple(Target(repo, None, number, sha) for sha in dict.fromkeys(reversed(heads)))


def _since(history: list[Delivery], attempts: Iterable[Attempt], offered: Optional[Delivery], order: Mapping[str, int]
           ) -> list[Delivery]:
    """What may have replaced any of the open ``attempts`` or the ``offered`` local revision: every other revision that was
    delivered since one of them. Without either nothing can be replaced."""
    held = [(a.candidate.build, a.candidate.branch, a.candidate.head_sha) for a in attempts]
    held += [(offered.build, t.branch or "", t.head_sha) for t in offered.targets] if offered is not None else []
    known = [(order[build], branch, head) for build, branch, head in held if build in order]
    return [d for d in history if any(order[d.build] >= at and any(
        t.head_sha != head or t.branch not in (None, branch) for t in d.targets) for at, branch, head in known)]


# --- what is verified now ------------------------------------------------------------------------------------------


def _judged(wanted: Sequence[Target], index: VerifyIndex, registry: Registry, board: sqlite3.Connection,
            trail: Optional[sqlite3.Connection]) -> dict[Target, Optional[Proof]]:
    """Every ``wanted`` local revision as Publish's own verification rule judges it now, then one read of the required
    specialist reviews of them all, each bound to the round that decided. ``None``: it could not be judged."""
    judged: dict[Target, tuple[bool, Optional[str]]] = {}
    requests: dict[str, dict[str, Any]] = {}
    for at, target in enumerate(wanted):
        assert target.branch is not None
        facts = index.local(target.branch, target.head_sha)
        try:
            verified, status = local_verdict(target, facts)
        except FAULTS:
            continue
        base = target.base or status.get("base_branch")  # a Build that named no base is published onto its one verified base
        judged[target] = verified, base
        requests[str(at)] = {
            "repo": target.repo, "live_head": target.head_sha, "target_base": base, "target": {"branch": target.branch},
            "verify_round_id": local_round_id(status, branch=target.branch, workstream=index.workstream, facts=facts)}
    reviews = specialists.decide({index.workstream: requests}, registry, trail_conn=trail, kanban_conn=board)[index.workstream]
    return {t: None if t not in judged else Proof(judged[t][0], reviews[str(at)]["state"] in SPECIALIST_CLEAR_STATES, judged[t][1])
            for at, t in enumerate(wanted)}
