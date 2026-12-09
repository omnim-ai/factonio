"""Pure core of the workstream-first sidebar summary (`GET /workstreams`): zero I/O.

Mirrors the Desktop sidebar's collapsed-workstream projection (`src/desktop/pure/workstreams.ts`, `panels.ts`,
`publish.ts`, `checks.ts`, `summaries.ts`, `sidebar.ts`) over one workstream's serialized Thread Cards, its
`GET /cards` ``workstreams[workstream]`` meta and its `trail.db` rows, so a collapsed workstream renders exactly as
it would from its full card set. It also owns the delivery-unit key and unit-scoped attention rules shared
with `metrics.cards`.
"""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Any, Container, Iterable, Mapping, Optional, Sequence

from ..foundation.validators import FULL_SHA_RE, WORKSTREAM_RE, validate_change_id, validate_default_branch, validate_repo_path
from ..foundation.vocabulary import (
    INCONCLUSIVE_VERDICTS,
    REJECT_VERDICTS,
    canonical_or_legacy,
    contains_holdout_reference,
    normalize_card_phase,
)
from ..trail.countersign import COUNTERSIGN_ACTORS, COUNTERSIGN_DECISION, countersign_covers

Card = Mapping[str, Any]

UNIT_PHASES = frozenset({"build", "verify-code", "verify-behavior"})
_ATTENTION_STATUSES = frozenset({"blocked", "triage"})
_OPEN_VERDICTS = REJECT_VERDICTS | INCONCLUSIVE_VERDICTS
EMPTY_COUNTS = {"all": 0, "active": 0, "attention": 0, "done": 0, "unresolved_attention": 0, "total_cards": 0}
MAX_NAME_CHARS = 55
MAX_HEADLINE_CHARS = 80


# --- Small wire helpers --------------------------------------------------------------------------------------


def norm_phase(card: Card) -> Any:
    """``card["phase"]`` with canonical / legacy spellings folded onto the canonical key (raw value otherwise)."""
    phase = card.get("phase")
    try:
        return normalize_card_phase(phase)
    except ValueError:
        return phase


def barrier_str(value: Any) -> Optional[str]:
    """``value`` when it is a non-blank string that does not mention holdout (desktop `barrierStr`)."""
    if isinstance(value, str) and value.strip() and not contains_holdout_reference(value):
        return value
    return None


def positive_int(value: Any) -> Optional[int]:
    return value if type(value) is int and value >= 1 else None


def _low(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def verdict_tone(verdict: Any) -> Optional[str]:
    """Desktop `verdictTone`: ``reject`` / ``pass`` / ``warn`` (inconclusive) / ``None``."""
    v = verdict.lower() if isinstance(verdict, str) else ""
    if v in REJECT_VERDICTS:
        return "reject"
    return {"pass": "pass", "inconclusive": "warn"}.get(v)


def needs_input(card: Card) -> bool:
    return card.get("status") == "blocked" and card.get("block_kind") == "needs_input"


def _num(value: Any) -> float:
    return float(value) if type(value) in (int, float) and value == value else 0.0


def chrono_key(card: Card) -> tuple[float, str]:
    return (_num(card.get("created_at")), str(card.get("id")))


def _latest(cards: Iterable[Card]) -> Optional[Card]:
    return max(cards, key=chrono_key, default=None)


def ts_seconds(value: Any) -> Optional[float]:
    """Trail ``ts`` (ISO-8601 string or epoch number) as epoch seconds; ``None`` when absent or unparseable."""
    if type(value) in (int, float):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _newest_row(rows: Iterable[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    return max(rows, key=lambda d: ts_seconds(d.get("ts")) or 0.0, default=None)


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _is_str_in(value: Any, table: Any) -> bool:
    """``value in table`` for a string ``value`` only (an unhashable or non-string wire value never matches)."""
    return isinstance(value, str) and value in table


def _strip_tag(title: Any) -> str:
    return re.sub(r"^\s*\[[^\]]+\]\s*", "", str(title or ""), count=1)


# --- Delivery units (desktop `deliveryUnitKey`) ---------------------------------------------------------------


def _pr_unit_key(card: Card) -> Optional[str]:
    pr = card.get("pr")
    if isinstance(pr, Mapping) and positive_int(pr.get("number")) is not None:
        return f"pr:{(barrier_str(pr.get('repo')) or '').strip().lower()}#{pr['number']}"
    return None


def _target_unit_key(card: Card) -> Optional[str]:
    """``pr:<repo_lower>#<n>``, else ``local:<branch>``, else ``None``."""
    pr_key = _pr_unit_key(card)
    if pr_key:
        return pr_key
    local = card.get("local_target")
    branch = barrier_str(local.get("branch")) if isinstance(local, Mapping) else None
    return f"local:{branch}" if branch else None


def _unit_slug(card: Card) -> Optional[str]:
    raw = barrier_str(card.get("unit"))
    return raw.strip().lower() if raw else None


def _can_inherit_parent(node: Card, parent: Card, active_unit: Optional[str]) -> bool:
    """Distinct slugs never fold; build -> build needs equal slugs, or (both unstamped) a parent with no target."""
    parent_unit = _unit_slug(parent)
    if active_unit and parent_unit and active_unit != parent_unit:
        return False
    if norm_phase(node) != "build" or norm_phase(parent) != "build":
        return True
    if active_unit or parent_unit:
        return active_unit == parent_unit
    return _target_unit_key(parent) is None


def _next_unit_parent(node: Card, parents: Iterable[Any], cards_by_id: Mapping[str, Card], seen: set[str],
                      active_unit: Optional[str]) -> Optional[Card]:
    for pid in parents:
        parent = cards_by_id.get(str(pid))
        if (
            parent is not None
            and norm_phase(parent) in UNIT_PHASES
            and str(parent.get("id")) not in seen
            and _can_inherit_parent(node, parent, active_unit)
        ):
            return parent
    return None


def parse_pr_unit_key(unit_key: Optional[str]) -> Optional[tuple[str, int]]:
    """``(repo_lower, number)`` of a ``pr:<repo_lower>#<n>`` unit key, else ``None``."""
    if not isinstance(unit_key, str) or not unit_key.startswith("pr:"):
        return None
    repo, _, number = unit_key[3:].rpartition("#")
    return (repo, int(number)) if number.isdigit() and int(number) >= 1 else None


def _merged_pr_matches(entry: Any, repo: str, number: int) -> bool:
    """A ``merged_prs`` ``{number, repo}`` entry names PR ``number``; a blank repo on either side matches."""
    if not isinstance(entry, Mapping) or positive_int(entry.get("number")) != number:
        return False
    other = _low(entry.get("repo"))
    return not repo or not other or other == repo


def key_is_merged(unit_key: Optional[str], merged_prs: Iterable[Any]) -> bool:
    ref = parse_pr_unit_key(unit_key)
    return ref is not None and any(_merged_pr_matches(entry, *ref) for entry in merged_prs)


def _landed_local_matches(entry: Any, target: Mapping[str, Any]) -> bool:
    """A landed local branch entry (``number`` ``None``) at exactly the target's branch and head; the target's repo
    and destination branch must agree when the target names them."""
    if not isinstance(entry, Mapping) or entry.get("number") is not None:
        return False
    if entry.get("change_id") != target.get("branch") or _low(entry.get("head_sha")) != _low(target.get("head_sha")):
        return False
    repo, base = _low(target.get("repo")), target.get("base_branch")
    return (not repo or _low(entry.get("repo")) == repo) and (not base or entry.get("base_branch") == base)


def local_target_landed(card: Card, merged_prs: Iterable[Any]) -> bool:
    """``card``'s local branch target already landed at its exact head (a merged local ``land_change`` row)."""
    target = card.get("local_target")
    if not isinstance(target, Mapping) or not barrier_str(target.get("branch")):
        return False
    if not FULL_SHA_RE.fullmatch(_low(target.get("head_sha"))):
        return False
    return any(_landed_local_matches(entry, target) for entry in merged_prs)


def _local_round_landed(cards: Iterable[Card], merged_prs: Sequence[Any]) -> bool:
    """A local unit's current round (its newest card targeting a not-yet-seen head) landed at exactly its head and
    no newer card is in flight, so older landings on a kept/reused branch never settle a newer target. A late card
    targeting an already-seen head belongs to that earlier round: it never clears a later round's cards."""
    current: Optional[Card] = None
    later: list[Card] = []
    heads: set[tuple[Any, Any, str]] = set()
    for card in sorted(cards, key=chrono_key):
        target = card.get("local_target")
        if not isinstance(target, Mapping):
            later.append(card)
        elif (head := (target.get("branch"), target.get("base_branch"), _low(target.get("head_sha")))) not in heads:
            heads.add(head)
            current, later = card, []
    return (current is not None and local_target_landed(current, merged_prs)
            and all(c.get("status") == "done" for c in later))


def unit_is_settled(unit_key: str, unit_cards: Iterable[Card], merged_prs: Sequence[Any]) -> bool:
    """A merged PR unit, or a local unit whose current round landed: its leftover attention is settled."""
    if unit_key.startswith("local:"):
        return _local_round_landed(unit_cards, merged_prs)
    return key_is_merged(unit_key, merged_prs)


def _accept_inherited_key(node: Card, key: str, merged_prs: Sequence[Any]) -> bool:
    """Never ``unlinked``; a targetless Build never folds into an already-merged PR unit."""
    if key == "unlinked":
        return False
    return not (norm_phase(node) == "build" and key_is_merged(key, merged_prs))


def _exhausted_unit_key(node: Card) -> str:
    return f"card:{node.get('id')}" if norm_phase(node) == "build" else "unlinked"


def card_unit_key(card: Card, cards_by_id: Mapping[str, Card], *, merged_prs: Iterable[Any] = ()) -> str:
    """Delivery unit of ``card``: target key -> cycle-safe parent unit -> ``card:<id>`` (build) -> ``unlinked``.

    Iterative depth-first walk over ``parents`` with one shared ``seen`` set (no recursion limit); each hop must
    pass `_can_inherit_parent` against the first ``unit`` slug on the walk. Non-unit phases get
    ``other:<phase>`` so they never share a unit with delivery cards.
    """
    if norm_phase(card) not in UNIT_PHASES:
        return f"other:{card.get('phase')}"
    merged = tuple(merged_prs) if merged_prs else ()
    seen: set[str] = set()
    stack: list[tuple[Card, Optional[Iterable[Any]], Optional[str]]] = [(card, None, _unit_slug(card))]
    resolved: Optional[str] = None
    while stack:
        node, parents, active_unit = stack[-1]
        if parents is None:
            resolved = _target_unit_key(node)
            if resolved:
                stack.pop()
                continue
            seen.add(str(node.get("id")))
            raw = node.get("parents")
            parents = iter(raw if isinstance(raw, list) else ())
            stack[-1] = (node, parents, active_unit)
        elif resolved is not None:
            if _accept_inherited_key(node, resolved, merged):
                stack.pop()
                continue
            resolved = None
        parent = _next_unit_parent(node, parents, cards_by_id, seen, active_unit)
        if parent is not None:
            stack.append((parent, None, active_unit or _unit_slug(parent)))
            continue
        stack.pop()
        resolved = _exhausted_unit_key(node)
    return resolved or "unlinked"


# --- Unit-scoped attention (desktop `isAttention` / `isSupersededVerdict` / `isSupersededBlock`) --------------


def _is_superseded_in_unit(card: Card, unit_cards: Iterable[Card]) -> bool:
    """A Build of a later round than ``card`` (its linked Build, else the newest Build created no later than it, so a
    same-second Build never supersedes whatever the id order) or a strictly newer same-phase card of ``card``'s
    unit exists (panel peers never count)."""
    cards = list(unit_cards)
    panel_id = card.get("panel_id")
    mine = chrono_key(card)
    phase = norm_phase(card)
    builds = sorted((c for c in cards if norm_phase(c) == "build"), key=chrono_key)
    round_of = {str(b.get("id")): i for i, b in enumerate(builds)}
    linked = [round_of[str(p)] for p in card.get("parents") or () if str(p) in round_of]
    my_round = round_of[str(card.get("id"))] if phase == "build" and str(card.get("id")) in round_of else \
        max(linked) if linked else \
        max((j for j, b in enumerate(builds) if _num(b.get("created_at")) <= _num(card.get("created_at"))), default=-1)

    def supersedes(other: Card) -> bool:
        if other.get("id") == card.get("id") or (panel_id and other.get("panel_id") == panel_id):
            return False
        if norm_phase(other) == "build" and phase != "build":
            return round_of.get(str(other.get("id")), -1) > my_round
        return norm_phase(other) == phase and chrono_key(other) > mine

    return any(supersedes(other) for other in cards)


def is_superseded_verdict(card: Card, unit_cards: Iterable[Card]) -> bool:
    return card.get("verdict") in _OPEN_VERDICTS and _is_superseded_in_unit(card, unit_cards)


def _is_hard_block(card: Card) -> bool:
    status = card.get("status")
    return status == "triage" or (status == "blocked" and card.get("block_kind") != "needs_input")


def is_superseded_block(card: Card, unit_cards: Iterable[Card]) -> bool:
    return _is_hard_block(card) and norm_phase(card) in UNIT_PHASES and _is_superseded_in_unit(card, unit_cards)


def _is_block_peer_slug(peer: Optional[str], mine: Optional[str], unlinked: bool) -> bool:
    if unlinked:
        return mine is not None and peer == mine
    return peer is None or mine is None or peer == mine


def _block_peers(card: Card, unit_key: str, unit_cards: Sequence[Card]) -> list[Card]:
    mine = _unit_slug(card)
    unlinked = unit_key == "unlinked"
    return [other for other in unit_cards if _is_block_peer_slug(_unit_slug(other), mine, unlinked)]


def _unresolved_block(card: Card, unit_key: str, unit_cards: Sequence[Card]) -> bool:
    return card.get("status") in _ATTENTION_STATUSES and not is_superseded_block(
        card, _block_peers(card, unit_key, unit_cards)
    )


def _unresolved_verdict(card: Card, unit_cards: Sequence[Card], tone: str) -> bool:
    return verdict_tone(card.get("verdict")) == tone and not is_superseded_verdict(card, unit_cards)


def card_needs_attention(card: Card, unit_key: str, unit_cards: Sequence[Card], covered: Container[str] = ()) -> bool:
    """An unresolved block, or an unsuperseded reject / inconclusive verdict no countersign ``covered`` (card ids)."""
    if _unresolved_block(card, unit_key, unit_cards):
        return True
    return (_is_str_in(card.get("verdict"), _OPEN_VERDICTS) and str(card.get("id")) not in covered
            and not is_superseded_verdict(card, unit_cards))


def _unresolved_count(cards: Sequence[Card], merged_prs: Sequence[Any], covered: Container[str]) -> int:
    by_id = {str(c.get("id")): c for c in cards}
    keyed = [(c, card_unit_key(c, by_id, merged_prs=merged_prs)) for c in cards]
    units: dict[str, list[Card]] = {}
    for card, key in keyed:
        units.setdefault(key, []).append(card)
    return sum(
        1 for card, key in keyed
        if not unit_is_settled(key, units[key], merged_prs) and card_needs_attention(card, key, units[key], covered)
    )


def workstream_unresolved_attention(workstream_cards: Sequence[Card], merged_prs: Sequence[Any] = (),
                                    governing_rows: Optional[Sequence[Mapping[str, Any]]] = None,
                                    coverage_cards: Optional[Sequence[Card]] = None) -> int:
    """Cards of one workstream needing attention, each counted once; merged PR / landed local units are settled and
    verdicts covered by an owner countersign in ``governing_rows`` (`countersigned_card_ids`) are resolved.
    Coverage is decided over ``coverage_cards`` (default ``workstream_cards``): the complete workstream when
    ``workstream_cards`` is a page, so an off-page pending / failing lane still voids the countersign."""
    covered = countersigned_card_ids(workstream_cards if coverage_cards is None else coverage_cards,
                                     governing_rows, None, merged_prs)
    return _unresolved_count(workstream_cards, merged_prs, covered)


class _Scope:
    """One workstream's cards with lazily resolved unit keys, merge-aware (``merged=True``) or not; ``covered`` maps
    the card ids an owner countersign covers to that countersign (`countersigned_card_ids`)."""

    def __init__(self, cards: Sequence[Card], merged_prs: Sequence[Any],
                 covered: Optional[Mapping[str, Mapping[str, Any]]] = None) -> None:
        self.cards = list(cards)
        self.by_id = {str(c.get("id")): c for c in self.cards}
        self.merged_prs = tuple(merged_prs)
        self.covered: Mapping[str, Mapping[str, Any]] = covered or {}
        self._keys: dict[bool, dict[int, str]] = {}
        self._units: dict[bool, dict[str, list[Card]]] = {}

    def _index(self, merged: bool) -> dict[int, str]:
        if merged not in self._keys:
            prs = self.merged_prs if merged else ()
            keys = {id(c): card_unit_key(c, self.by_id, merged_prs=prs) for c in self.cards}
            units: dict[str, list[Card]] = {}
            for card in self.cards:
                units.setdefault(keys[id(card)], []).append(card)
            self._keys[merged], self._units[merged] = keys, units
        return self._keys[merged]

    def key(self, card: Card, merged: bool = True) -> str:
        return self._index(merged)[id(card)]

    def unit_cards(self, card: Card, merged: bool = True) -> list[Card]:
        key = self.key(card, merged)
        return self._units[merged][key]

    def in_merged_unit(self, card: Card) -> bool:
        return unit_is_settled(self.key(card), self.unit_cards(card), self.merged_prs)

    def unresolved(self, card: Card, kind: str, merged: bool = False) -> bool:
        """``kind``: ``reject`` / ``inconclusive`` (unsuperseded verdict) or ``block`` (any unresolved block)."""
        unit = self.unit_cards(card, merged)
        if kind == "block":
            return _unresolved_block(card, self.key(card, merged), unit)
        tone = "reject" if kind == "reject" else "warn"
        return str(card.get("id")) not in self.covered and _unresolved_verdict(card, unit, tone)

    def is_attention(self, card: Card, merged: bool = False) -> bool:
        return card_needs_attention(card, self.key(card, merged), self.unit_cards(card, merged), self.covered)

    def bucket(self, card: Card) -> str:
        """Desktop `statusBucket`: merged unit -> done, attention, done / superseded hard block, else active."""
        if self.in_merged_unit(card):
            return "done"
        if self.is_attention(card, True):
            return "attention"
        return "done" if card.get("status") == "done" or _is_hard_block(card) else "active"


# --- Verification panels (desktop `computeWorkstreamPanels`) --------------------------------------------------

PANEL_SEVERITY = {"reject": 3, "inconclusive": 2, "pending": 1, "pass": 0}
_SPAWN_LANE_KEYS = ("verify_code_task_id", "verify_behavior_task_id", "verify_diff_task_id",
                    "verify_blackbox_task_id", "task_id")


def _lane_bucket(verdict: Any) -> Optional[str]:
    v = str(verdict if verdict is not None else "").strip().lower()
    if not v:
        return None
    return "reject" if v in REJECT_VERDICTS else "pass" if v == "pass" else "inconclusive"


def _known_vendor(value: Any) -> Optional[str]:
    v = str(value or "").strip().lower()
    return v if v and v not in ("unknown", "none") else None


def _bucket_lanes(lanes: Sequence[Card]) -> tuple[dict[str, list[Card]], list[str], bool]:
    buckets: dict[str, list[Card]] = {"pass": [], "reject": [], "inconclusive": [], "pending": []}
    vendors: list[str] = []
    incomplete = False
    for lane in lanes:
        vendor = _known_vendor(lane.get("panel_vendor"))
        if vendor and vendor not in vendors:
            vendors.append(vendor)
        bucket = _lane_bucket(lane.get("verdict"))
        complete = lane.get("status") == "done" and bucket is not None
        incomplete = incomplete or not complete
        buckets[bucket if bucket is not None and (complete or bucket != "pass") else "pending"].append(lane)
    return buckets, vendors, incomplete


def _live_consensus(buckets: Mapping[str, list[Card]], incomplete: bool, lanes: int, vendors: int) -> str:
    if buckets["reject"]:
        return "reject"
    if buckets["inconclusive"]:
        return "inconclusive"
    if incomplete:
        return "pending"
    return "pass" if lanes >= 2 and vendors >= 2 else "inconclusive"


def _lane_id(lane: Any) -> Optional[str]:
    if isinstance(lane, list):
        lane = lane[0] if lane else None
    elif isinstance(lane, Mapping):
        lane = lane.get("task_id") if lane.get("task_id") is not None else lane.get("id")
    return None if lane is None or lane == "" else str(lane)


def _lane_ids(value: Any) -> list[str]:
    return [i for i in (_lane_id(x) for x in value) if i] if isinstance(value, list) else []


def _lane_count(value: Any) -> int:
    return positive_int(value) or 0


def _spawn_lanes(ev: Mapping[str, Any], ids: set[str]) -> int:
    for lane in _list(ev.get("panel_lanes")):
        if isinstance(lane, Mapping):
            ids.update(str(lane[k]) for k in _SPAWN_LANE_KEYS if lane.get(k))
    ids.update(_lane_ids(ev.get("expected_lane_ids")) + _lane_ids(ev.get("lanes")))
    return _lane_count(ev.get("expected_lane_count"))


def _expected_lanes(spawn_rows: Sequence[Mapping[str, Any]], row: Optional[Mapping[str, Any]]
                    ) -> tuple[set[str], int, Optional[set[str]]]:
    ids: set[str] = set()
    count = max((_spawn_lanes(d["evidence"], ids) for d in spawn_rows), default=0)
    recorded: Optional[set[str]] = None
    if row is not None:
        ev = row["evidence"]
        own = _lane_ids(ev.get("lanes")) + _lane_ids(ev.get("lane_fingerprint"))
        recorded = set(own) or None
        ids.update(own + _lane_ids(ev.get("expected_lane_ids")) + _lane_ids(ev.get("missing_lane_ids")))
        count = max(count, _lane_count(ev.get("expected_lane_count")), _lane_count(ev.get("lane_count")))
    return ids, max(count, len(ids)), recorded


def _combined_consensus(live: str, recorded: Optional[str], stale: bool) -> str:
    consensus = "pending" if live == "pass" and (not recorded or stale) else live
    return recorded if recorded and PANEL_SEVERITY[recorded] > PANEL_SEVERITY[consensus] else consensus


def _dissent_lead(buckets: Mapping[str, list[Card]]) -> Optional[str]:
    worst = "reject" if buckets["reject"] else "inconclusive"
    others = [b for b in ("pass", "reject", "inconclusive") if b != worst and buckets[b]]
    if not buckets[worst] or not others:
        return None

    def names(lanes: list[Card]) -> str:
        return ", ".join(dict.fromkeys(str(lane.get("panel_vendor") or "unknown") for lane in lanes))

    return f"{names(buckets[worst])} {worst} vs " + ", ".join(f"{names(buckets[b])} {b}" for b in others)


def _panel_row(rows: Sequence[Mapping[str, Any]], panel_id: str) -> Optional[Mapping[str, Any]]:
    return _newest_row(d for d in rows if d["evidence"].get("panel_id") == panel_id)


def _build_panel(panel_id: str, lanes: list[Card], consensus_rows: Sequence[Mapping[str, Any]],
                 spawn_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    lanes = sorted(lanes, key=chrono_key)
    buckets, vendors, incomplete = _bucket_lanes(lanes)
    live = _live_consensus(buckets, incomplete, len(lanes), len(vendors))
    row = _panel_row(consensus_rows, panel_id)
    result = row.get("result") if row is not None else None
    recorded = result if _is_str_in(result, PANEL_SEVERITY) and result != "pending" else None
    expected, count, recorded_ids = _expected_lanes(
        [d for d in spawn_rows if str(d["evidence"].get("panel_id") or "") == panel_id], row)
    live_ids = {str(lane.get("id")) for lane in lanes}
    stale = recorded == "pass" and recorded_ids is not None and recorded_ids != live_ids
    consensus = _combined_consensus(live, recorded, stale)
    short = bool(expected - live_ids) or count > len(lanes)
    decided = [b for b in ("pass", "reject", "inconclusive") if buckets[b]]
    disagree = len(decided) > 1 or bool(row is not None and row["evidence"].get("has_disagreement"))
    summary = row["evidence"].get("disagreement_summary") if row is not None else None
    lead = (str(summary) if summary else _dissent_lead(buckets)) if disagree else None
    return {"id": panel_id, "consensus": "inconclusive" if short and consensus != "reject" else consensus,
            "has_disagreement": disagree, "dissent_lead": lead,
            "created_at": max((_num(lane.get("created_at")) for lane in lanes), default=0.0)}


Panels = dict[str, dict[str, Any]]


def compute_panels(cards: Sequence[Card], trail_rows: Optional[Sequence[Mapping[str, Any]]]) -> Panels:
    """``{panel_id: {id, consensus, has_disagreement, dissent_lead, created_at}}`` newest panel first, from the
    panel lanes and the `trail.db` ``verify_panel_consensus`` / ``spawn_verify`` rows."""
    groups: dict[str, list[Card]] = {}
    for card in cards:
        if card.get("panel_id"):
            groups.setdefault(str(card["panel_id"]), []).append(card)
    rows = [d for d in trail_rows or () if isinstance(d, Mapping) and isinstance(d.get("evidence"), Mapping)]
    consensus = [d for d in rows if d.get("decision") == "verify_panel_consensus" and not d.get("is_superseded")]
    spawn = [d for d in rows if d.get("decision") == "spawn_verify"]
    built = [_build_panel(pid, lanes, consensus, spawn) for pid, lanes in groups.items()]
    built.sort(key=lambda p: (p["created_at"], p["id"]), reverse=True)
    return {p["id"]: p for p in built}


# --- Local publish eligibility (desktop `publishEligibility`) -------------------------------------------------


def _is_verify(card: Card) -> bool:
    return norm_phase(card) in ("verify-code", "verify-behavior")


def _is_repo_path(repo: str) -> bool:
    try:
        validate_repo_path(repo)
    except ValueError:
        return False
    return True


def publish_target(card: Card) -> Optional[tuple[str, str, str]]:
    """``(repo, branch, head_sha)`` of an unpublished local Build target with a known repo, else ``None``."""
    target = card.get("local_target")
    if not isinstance(target, Mapping) or card.get("pr") or _is_verify(card):
        return None
    branch, sha, repo = barrier_str(target.get("branch")), _low(target.get("head_sha")), barrier_str(target.get("repo"))
    if not branch or not FULL_SHA_RE.fullmatch(sha) or not repo or not _is_repo_path(repo):
        return None
    return repo, branch, sha


def _is_local_lane(card: Card, repo: str, branch: str, sha: str) -> bool:
    lt = card.get("local_target")
    if not isinstance(lt, Mapping) or not _is_verify(card):
        return False
    lane_repo = _low(lt.get("repo"))
    return lt.get("branch") == branch and _low(lt.get("head_sha")) == sha and (not lane_repo or lane_repo == _low(repo))


def _standard_verified(standard: Sequence[Card]) -> bool:
    def passed(phase: str) -> bool:
        return any(norm_phase(c) == phase and c.get("status") == "done" and verdict_tone(c.get("verdict")) == "pass"
                   for c in standard)

    clean = all(c.get("status") == "done" and verdict_tone(c.get("verdict")) == "pass" for c in standard)
    return passed("verify-code") and passed("verify-behavior") and clean


def _newer_build_on_branch(card: Card, repo: str, branch: str, cards: Sequence[Card]) -> bool:
    """A chronologically newer Build card targets the same ``(repo, branch)`` (repo case-insensitive), whether it
    moved to a newer head or was promoted to its Change: ``card`` is an obsolete round of that branch."""
    mine, repo = chrono_key(card), _low(repo)
    for other in cards:
        lt = other.get("local_target")
        if (norm_phase(other) == "build" and isinstance(lt, Mapping) and lt.get("branch") == branch
                and _low(lt.get("repo")) == repo and chrono_key(other) > mine):
            return True
    return False


def can_publish(card: Card, cards: Sequence[Card], panels: Panels) -> bool:
    """The newest local Build target of its ``(repo, branch)``, verified at exactly its head (standard lanes pass,
    or its panel passed)."""
    target = publish_target(card)
    if target is not None and _newer_build_on_branch(card, target[0], target[1], cards):
        return False
    lanes = [c for c in cards if target is not None and _is_local_lane(c, *target)]
    if not lanes:
        return False
    standard = [c for c in lanes if not c.get("panel_id")]
    if any(verdict_tone(c.get("verdict")) in ("reject", "warn") for c in standard):
        return False
    panel_ids = {str(c["panel_id"]) for c in lanes if c.get("panel_id")}
    if panel_ids:
        newest = next((p for pid, p in panels.items() if pid in panel_ids), None)
        return newest is not None and newest["consensus"] == "pass"
    return _standard_verified(standard)


# --- Mechanical Verification hold (desktop `resolveUnitMechanicalVerification`) -------------------------------

_CHECK_STATUSES = frozenset({"pass", "fail", "pending", "skipped"})


def _check_status(value: Any, default: str, live: bool = False) -> str:
    if live and _is_str_in(value, ("queued", "running")):
        return str(value)
    return str(value) if _is_str_in(value, _CHECK_STATUSES) else default


def _repo_key(repo: Any) -> str:
    return re.sub(r"^-+|-+$", "", re.sub(r"[^a-z0-9-]+", "-", _low(repo)))[:64]


def _gate_matches(gate: Mapping[str, Any], unit: Mapping[str, Any]) -> bool:
    want = _repo_key(unit.get("repo"))
    if want and _repo_key(gate.get("repo_slug") or gate.get("repo")) != want:
        return False
    if unit.get("kind") == "pr":
        number = positive_int(unit.get("number"))
        return gate.get("target_mode") == "pr" and number is not None and gate.get("pr_number") == number
    branch = gate.get("branch")
    return unit.get("kind") == "local" and gate.get("target_mode") == "local" and branch == unit.get("branch")


def _harness_status(mc: Any) -> Any:
    """Desktop `mechanicalChecksStatus`: failed sub-checks or a non-``True`` historical ``cqs_ok`` fail closed."""
    if not isinstance(mc, Mapping):
        return mc if isinstance(mc, str) else None
    failed = mc.get("failed_sub_checks", [])
    cqs_failed = "cqs_ok" in mc and mc["cqs_ok"] is not True
    return mc.get("status") if isinstance(failed, list) and not failed and not cqs_failed else "fail"


def _gate_status(gate: Mapping[str, Any], live: bool) -> str:
    if live:
        return "running"
    harness = _harness_status(canonical_or_legacy(gate, "mechanical_checks", "local_layer_a"))
    status = _check_status(gate.get("status"), "pending")
    if gate.get("harness_present") is False:
        if status not in ("pass", "skipped"):
            return status
        ci = gate.get("ci_gate")
        ci_state = _check_status(ci.get("status") if isinstance(ci, Mapping) else None, "pending")
        return "fail" if harness == "fail" else ci_state if ci_state in ("fail", "pending") else "skipped"
    bound = _check_status(harness, "pending")
    return bound if status == "pass" and bound in ("fail", "pending") else status


def unit_checks(unit: Mapping[str, Any], gates: Any) -> Optional[dict[str, Any]]:
    """``{status, blocked, live, receipt}`` of the Unit's Mechanical Verification (``receipt``: the one repo-scoped
    receipt it was decided from), else ``None`` (no receipt, or its newest Build started after the receipt: a Retry
    whose checks have not run yet)."""
    gate = next((g for g in _list(gates) if isinstance(g, Mapping) and _gate_matches(g, unit)), None)
    if gate is None:
        return None
    build = _latest(c for c in unit["cards"] if norm_phase(c) == "build")
    gate_at = ts_seconds(gate.get("ts"))
    if build is not None and gate_at is not None and _num(build.get("created_at")) > gate_at:
        return None
    live = gate.get("live") is True and gate.get("status") == "running"
    status = _gate_status(gate, live)
    return {"status": status, "blocked": status in ("fail", "pending"), "live": live, "receipt": gate}


# --- Live Merge Gate hold (desktop `ci.ts` `resolveUnitMergeGate` + `workstreams.ts` `gateStatus`) ------------

_REMOTE_FORGES = frozenset({"github", "gitlab"})
_ISO_DATE_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
_CHECK_ROWS = frozenset({"fail", "running", "queued", "pass", "skipped"})
_CI_CLEAR = frozenset({"pass", "none"})


def _full_sha(value: Any) -> Optional[str]:
    return value.lower() if isinstance(value, str) and FULL_SHA_RE.fullmatch(value.lower()) else None


def _iso_seconds(value: Any) -> Optional[float]:
    """Desktop `trailMs(isoOrNull(v))` in seconds: an ISO-8601 date-time string only."""
    return ts_seconds(value) if isinstance(value, str) and _ISO_DATE_TIME.match(value) else None


def unit_head(cards: Sequence[Card]) -> Optional[str]:
    """Desktop `unitHeadSha`: the newest card (by creation, later wins ties) carrying a full head SHA on its PR."""
    best: Optional[tuple[float, str]] = None
    for card in cards:
        pr = card.get("pr")
        sha = _full_sha(pr.get("head_sha")) if isinstance(pr, Mapping) else None
        at = _num(card.get("created_at"))
        if sha and (best is None or at >= best[0]):
            best = (at, sha)
    return best[1] if best else None


def _build_at(cards: Sequence[Card]) -> Optional[float]:
    """Desktop `latestBuildAt`: the newest Build card's start (else creation), epoch seconds.
    shortcut: only numeric timestamps count (served cards never carry string epochs); widen if the wire changes."""
    starts = (c.get("started_at") if c.get("started_at") is not None else c.get("created_at")
              for c in cards if norm_phase(c) == "build")
    return max((float(t) for t in starts if isinstance(t, (int, float)) and not isinstance(t, bool)
                and math.isfinite(t)), default=None)


def _error_fits_head(snap: Mapping[str, Any], head: Optional[str]) -> bool:
    if snap.get("head_sha") is None:
        return True
    sha = _full_sha(snap.get("head_sha"))
    return sha is not None and (head is None or sha == head)


def _snapshot_at(raw: Any, number: int, repo: str, head: Optional[str]) -> Optional[float]:
    """A usable snapshot's ``checked_at`` (epoch seconds), else ``None`` (desktop `snapshotFor` + `errorFitsHead`)."""
    if not isinstance(raw, Mapping) or raw.get("forge") not in _REMOTE_FORGES:
        return None
    same = type(raw.get("change_id")) is int and raw.get("change_id") == number
    same = same and _repo_key(raw.get("repo_slug") or raw.get("repo")) == _repo_key(repo)
    fits = raw.get("ok") is True or _error_fits_head(raw, head)
    return _iso_seconds(raw.get("checked_at")) if same and fits else None


def _pick_snapshot(snapshots: Any, number: int, repo: str, head: Optional[str]) -> Optional[Mapping[str, Any]]:
    """Desktop `pickSnapshot`: the newest matching snapshot by ``checked_at`` (the first wins ties)."""
    best: Optional[tuple[float, Mapping[str, Any]]] = None
    for raw in _list(snapshots):
        at = _snapshot_at(raw, number, repo, head)
        if at is not None and (best is None or at > best[0]):
            best = (at, raw)
    return best[1] if best else None


def _unit_forge(cards: Sequence[Card]) -> Optional[str]:
    for card in cards:
        change = card.get("change")
        forge = change.get("forge") if isinstance(change, Mapping) else None
        if forge in ("github", "gitlab", "local"):
            return str(forge)
    return None


def _outdated(snap: Mapping[str, Any], head: Optional[str], build_at: Optional[float]) -> bool:
    """Desktop `isSnapshotOutdated`: no full head on either side, a head mismatch, or checked before the Build."""
    snap_head = _full_sha(snap.get("head_sha"))
    if not snap_head or not head or snap_head != head:
        return True
    checked = ts_seconds(snap.get("checked_at"))
    return build_at is not None and (checked is None or build_at > checked)


def _ci_state(snap: Mapping[str, Any]) -> str:
    """Desktop `deriveCiCell(...).state` of a pinned snapshot (skipped checks never count)."""
    raw = snap.get("ci")
    ci: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    rows = [r for r in _list(ci.get("checks")) if isinstance(r, Mapping) and _is_str_in(r.get("status"), _CHECK_ROWS)]
    counted = [r["status"] for r in rows if r["status"] != "skipped"]
    truncated = ci.get("checks_truncated") is True
    if not counted and not truncated:
        return "none" if snap.get("has_required_checks") is False else "pending"
    if any(r["status"] == "fail" and r.get("optional") is not True for r in rows):
        return "fail"
    if truncated:
        return "unknown"
    if "running" in counted:
        return "running"
    return "pending" if "queued" in counted or ci.get("head_rollup_state") in ("EXPECTED", "PENDING") else "pass"


def unit_gate_hold(unit: Mapping[str, Any], snapshots: Any) -> Optional[dict[str, Any]]:
    """The status a live ``change_gates`` snapshot imposes on an open remote Change's Unit, else ``None``: an
    unreachable forge reads ``CI unavailable``, failing CI ``Blocked``, and CI running, waiting, unknown or not
    pinned to the Unit's current full head and Build ``Waiting on CI`` (desktop `gateStatus`)."""
    gate = unit_gate_snapshot(unit, snapshots)
    if gate is None or gate["snapshot"].get("state") in ("merged", "closed"):
        return None
    if gate["snapshot"].get("ok") is not True:
        return _status("attention", "warn", "CI unavailable")
    ci = "outdated" if gate["stale"] else gate["ci"]
    if ci == "fail":
        return _status("attention", "bad", "Blocked")
    return None if ci in _CI_CLEAR else _status("gate_wait", "warn", "Waiting on CI")


def unit_gate_snapshot(unit: Mapping[str, Any], snapshots: Any) -> Optional[dict[str, Any]]:
    """``{snapshot, head_sha, stale, ci}`` of an open remote Change Unit's newest usable stored Merge Gate snapshot
    (the one `unit_gate_hold` reads), else ``None``: ``stale`` when it is not pinned to the Unit's current full head
    or predates its newest Build; ``ci`` is the desktop `deriveCiCell` state."""
    cards, number = unit["cards"], unit["number"]
    if unit["kind"] != "pr" or unit["merged"] or number is None or _unit_forge(cards) == "local":
        return None
    head = unit_head(cards)
    snap = _pick_snapshot(snapshots, number, unit["repo"], head)
    if snap is None:
        return None
    return {"snapshot": snap, "head_sha": head, "stale": _outdated(snap, head, _build_at(cards)),
            "ci": _ci_state(snap)}


# --- One delivery unit (desktop `buildUnit`) ------------------------------------------------------------------


def _round_index(card: Card, round_of: Mapping[str, int], builds: Sequence[Card]) -> int:
    linked = [round_of[str(p)] for p in card.get("parents") or () if str(p) in round_of]
    if linked:
        return max(linked)
    index = 0
    for j, build in enumerate(builds):
        if _num(build.get("created_at")) <= _num(card.get("created_at")):
            index = j
    return index


def unit_rounds(cards: Sequence[Card]) -> list[list[Card]]:
    """A unit's rounds oldest first (desktop `computeUnitRounds`): each Build card then the verify cards linked to
    it (else created after it), chronological; a unit without a Build is one round of all its cards."""
    ordered = sorted(cards, key=chrono_key)
    builds = [c for c in ordered if norm_phase(c) == "build"]
    if not builds:
        return [ordered] if ordered else []
    round_of = {str(c.get("id")): i for i, c in enumerate(builds)}
    rounds: list[list[Card]] = [[b] for b in builds]
    for card in ordered:
        if norm_phase(card) != "build":
            rounds[_round_index(card, round_of, builds)].append(card)
    return rounds


def _last_round_verify(cards: Sequence[Card]) -> list[Card]:
    """The verify cards of a unit's newest round."""
    rounds = unit_rounds(cards)
    return [c for c in rounds[-1] if norm_phase(c) != "build"] if rounds else []


def _active_panel_ids(verify_cards: Sequence[Card]) -> list[str]:
    out: list[str] = []
    for phase in ("verify-code", "verify-behavior"):
        newest = _latest(c for c in verify_cards if norm_phase(c) == phase)
        if newest is not None and newest.get("panel_id") and str(newest["panel_id"]) not in out:
            out.append(str(newest["panel_id"]))
    return out


_HOLD_RANK = {"reject": 3, "inconclusive": 2, "pending": 1}


def _panel_hold(panel_ids: Sequence[str], panels: Panels) -> Optional[str]:
    hold: Optional[str] = None
    for pid in panel_ids:
        consensus = (panels.get(pid) or {}).get("consensus")
        h = None if consensus == "pass" else consensus if _is_str_in(consensus, _HOLD_RANK) else "pending"
        if h and (not hold or _HOLD_RANK[h] > _HOLD_RANK[hold]):
            hold = h
    return hold


# --- Owner countersigns (desktop `countersign.ts` + `workstreams.ts` `countersignCoverage`) ---------------------


def _card_heads(card: Card) -> set[str]:
    """The lowercase full head SHAs ``card``'s ``pr`` / ``local_target`` name (abbreviated or absent heads: none)."""
    heads = set()
    for field in ("pr", "local_target"):
        ref = card.get(field)
        head = _low(ref.get("head_sha")) if isinstance(ref, Mapping) else ""
        if FULL_SHA_RE.fullmatch(head):
            heads.add(head)
    return heads


def unit_change(key: str, cards: Sequence[Card]) -> Optional[tuple[str, int | str]]:
    """``(repo, change_id)`` of a PR unit (its number) or a local unit (its branch, repo from a local target): the
    Change an owner countersign of the unit pins and revokes (`POST /countersign`)."""
    kind = key.partition(":")[0]
    if kind == "pr":
        number, repo = _unit_pr(key, cards)
        return (repo, number) if number is not None and repo else None
    if kind != "local":
        return None
    targets = [c.get("local_target") for c in cards]
    local_repo = next((r for t in targets if isinstance(t, Mapping) for r in (barrier_str(t.get("repo")),) if r), None)
    return (local_repo, key[len("local:"):]) if local_repo else None


def _failing_set(cards: Sequence[Card], panels: Panels) -> Optional[tuple[list[str], Optional[str], list[Card]]]:
    """``(failing card ids, failing panel id, covered cards)`` of a unit's current round, else ``None``.

    Only a settled round has one: every current-round verify card ``done``, no pending panel and at most one
    rejecting / inconclusive panel. Failing cards are the unsuperseded reject / inconclusive verdicts outside that
    panel; the covered cards add the panel's lanes. An empty failing set is ``None``.
    """
    verify = _last_round_verify(cards)
    if any(c.get("status") != "done" for c in verify):
        return None
    holds = {pid: _panel_hold([pid], panels) for pid in _active_panel_ids(verify)}
    failing_panels = [pid for pid, hold in holds.items() if hold]
    if "pending" in holds.values() or len(failing_panels) > 1:
        return None
    panel = failing_panels[0] if failing_panels else None
    lanes = [c for c in cards if panel is not None and c.get("panel_id") == panel]
    failing = [c for c in cards if not (panel is not None and c.get("panel_id") == panel)
               and verdict_tone(c.get("verdict")) in ("reject", "warn") and not is_superseded_verdict(c, cards)]
    if not failing and panel is None:
        return None
    return sorted(str(c.get("id")) for c in failing), panel, failing + lanes


def _unit_countersign(key: str, cards: Sequence[Card], rows: Sequence[Mapping[str, Any]], panels: Panels
                      ) -> Optional[tuple[Mapping[str, Any], list[Card]]]:
    """The newest countersign covering the unit's current failing set (`countersign_covers`) and the cards it
    covers. A covered card's full head must equal the countersign's (two distinct heads never match)."""
    change, failing = unit_change(key, cards), _failing_set(cards, panels)
    if change is None or failing is None:
        return None
    card_ids, panel, covered = failing
    heads = set().union(*(_card_heads(c) for c in covered))
    if len(heads) > 1:
        return None

    def covers(row: Mapping[str, Any]) -> bool:
        ev = row.get("evidence")
        head = next(iter(heads)) if heads else ev.get("head_sha") if isinstance(ev, Mapping) else None
        return countersign_covers(row, repo=change[0], change_id=change[1], head_sha=head,
                                  failing_card_ids=card_ids, panel_id=panel)

    row = _newest_row(r for r in rows if covers(r))
    return (row, covered) if row is not None else None


def countersign_target(key: str, cards: Sequence[Card], panels: Panels) -> Optional[dict[str, Any]]:
    """``{repo, change_id, head_sha, verify_card_ids, panel_id}`` an owner countersign of the unit's settled failing
    round must pin (`POST /countersign`), else ``None`` (no Change, no settled failing set, or not one full head)."""
    change, failing = unit_change(key, cards), _failing_set(cards, panels)
    if change is None or failing is None:
        return None
    card_ids, panel, covered = failing
    heads = set().union(*(_card_heads(c) for c in covered))
    if len(heads) != 1:
        return None
    return {"repo": change[0], "change_id": change[1], "head_sha": heads.pop(), "verify_card_ids": card_ids,
            "panel_id": panel}


def countersigned_card_ids(cards: Sequence[Card], governing_rows: Optional[Sequence[Mapping[str, Any]]],
                           panels: Optional[Panels], merged_prs: Sequence[Any] = ()) -> dict[str, Mapping[str, Any]]:
    """``{card id: countersign row}`` of every card whose reject / inconclusive an owner ``countersign_rejection``
    in ``governing_rows`` covers: per merge-aware delivery unit, the newest unsuperseded countersign pinned to the
    unit's repo, Change, head and exact current-round failing set (`_unit_countersign`). ``panels`` defaults to
    `compute_panels` over ``governing_rows``. The single source of the summary's Countersigned state."""
    rows = [r for r in governing_rows or () if isinstance(r, Mapping) and r.get("decision") == COUNTERSIGN_DECISION]
    if not rows:
        return {}
    cards = [c for c in cards if isinstance(c, Mapping)]
    by_id = {str(c.get("id")): c for c in cards}
    units: dict[str, list[Card]] = {}
    for card in sorted(cards, key=chrono_key):
        if norm_phase(card) in UNIT_PHASES:
            units.setdefault(card_unit_key(card, by_id, merged_prs=merged_prs), []).append(card)
    panels = compute_panels(cards, governing_rows) if panels is None else panels
    out: dict[str, Mapping[str, Any]] = {}
    for key, unit in units.items():
        found = _unit_countersign(key, unit, rows, panels)
        if found is not None:
            out.update((str(c.get("id")), found[0]) for c in found[1])
    return out


def _status(state: str, tone: Optional[str], badge: str) -> dict[str, Any]:
    return {"state": state, "tone": tone, "badge": badge}


def _attention_status(scope: _Scope, cards: Sequence[Card]) -> Optional[dict[str, Any]]:
    for kind, tone, badge in (("reject", "bad", "Rejected"), ("block", "bad", "Blocked"),
                              ("inconclusive", "warn", "Inconclusive")):
        if any(scope.unresolved(c, kind, merged=True) for c in cards):
            return _status("attention", tone, badge)
    return None


def _settled_status(cards: Sequence[Card], f: Mapping[str, Any]) -> dict[str, Any]:
    if f["checks"] == "fail":
        return _status("attention", "bad", "Blocked")
    if f["checks"] == "pending":
        return _status("gate_wait", "warn", "Waiting on CI")
    if f["panel_hold"] in ("reject", "inconclusive"):
        return _status("attention", "bad" if f["panel_hold"] == "reject" else "warn",
                       "Rejected" if f["panel_hold"] == "reject" else "Inconclusive")
    running = _latest(c for c in cards if c.get("status") == "running")
    if running is not None:
        return _status("running", "info", "Building" if norm_phase(running) == "build" else "Verifying")
    if f["checks_running"]:
        return _status("running", "info", "Verifying")
    if f["countersigned"]:
        return _status("countersigned", "muted", "Countersigned")
    if f["panel_hold"]:
        return _status("queued", None, "Pending")
    return _status("done", "ok", "Passed") if f["all_done"] and f["verified"] else _status("queued", None, "Queued")


def _unit_status(scope: _Scope, cards: Sequence[Card], f: Mapping[str, Any]) -> dict[str, Any]:
    if f["human"]:
        return _status("human", "warn", "Ready to publish")  # the Signal Spine `spineUnit` view
    if f["merged"]:
        return _status("merged", "muted", "Countersigned") if f["countersigned"] else _status("merged", "ok", "Merged")
    if any(needs_input(c) for c in cards):
        return _status("needs_input", "warn", "Needs reply")
    return _attention_status(scope, cards) or _settled_status(cards, f)


def _is_complete(status: Mapping[str, Any], f: Mapping[str, Any]) -> bool:
    if f["human"] or status["state"] in ("needs_input", "countersigned"):
        return False
    return bool(f["merged"] or (f["all_done"] and f["verified"] and not f["panel_hold"] and not f["checks"]
                                and not f["checks_running"]))


def _unit_pr(key: str, cards: Sequence[Card]) -> tuple[Optional[int], str]:
    pr = next((c["pr"] for c in cards if _pr_unit_key(c) == key), None)
    return (positive_int(pr.get("number")), barrier_str(pr.get("repo")) or "") if pr else (None, "")


def _countersign_panel_id(countersign: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The Verification Panel an owner countersign covers, else ``None`` (Desktop `countersignPanelId`)."""
    ev = countersign.get("evidence") if countersign else None
    pid = ev.get("panel_id") if isinstance(ev, Mapping) else None
    return pid if isinstance(pid, str) and pid else None


def build_unit(key: str, cards: list[Card], scope: _Scope, meta: Mapping[str, Any],
               panels: Panels) -> dict[str, Any]:
    """One delivery unit's status facts (``state``/``badge``/``tone``/``merged``/``is_complete`` and holds)."""
    kind = key.partition(":")[0] if ":" in key else key
    number, repo = _unit_pr(key, cards)
    merged = kind == "pr" and number is not None and key_is_merged(f"pr:{repo.lower()}#{number}", scope.merged_prs)
    merged = merged or (kind == "local" and _local_round_landed(cards, scope.merged_prs))
    verify = _last_round_verify(cards)
    panel_ids = _active_panel_ids(verify)
    gates = canonical_or_legacy(meta, "mechanical_verifications", "deterministic_gates")
    branch = key[len("local:"):] if kind == "local" else None
    # A local unit's receipt is scoped to its local target's repository, like a PR unit's to its PR's.
    scoped = str((unit_change(key, cards) or ("",))[0]) if kind == "local" else repo
    checks = unit_checks({"kind": kind, "number": number, "repo": scoped, "branch": branch, "cards": cards}, gates)
    countersign = next((scope.covered[i] for i in (str(c.get("id")) for c in cards) if i in scope.covered), None)
    facts = {
        "human": kind == "local" and not merged and any(
            can_publish(c, scope.cards, panels) and not local_target_landed(c, scope.merged_prs) for c in cards),
        "merged": merged,
        "all_done": all(scope.bucket(c) == "done" for c in cards),
        "panel_hold": None if merged or countersign else _panel_hold(panel_ids, panels),
        "checks": checks["status"] if checks and checks["blocked"] and not merged else None,
        "verified": bool(verify),
        "checks_running": bool(checks and not merged and checks["live"] and checks["status"] == "running"),
        "countersigned": countersign is not None,
    }
    status = _unit_status(scope, cards, facts)
    complete = _is_complete(status, facts)
    if status["state"] in ("done", "countersigned"):
        held = unit_gate_hold({"kind": kind, "number": number, "repo": repo, "merged": merged, "cards": cards},
                              meta.get("change_gates"))
        status, complete = (held, False) if held else (status, complete)
    title_card = next((c for c in cards if norm_phase(c) == "build"), cards[0])
    return {
        "key": key, "kind": kind, "number": number, "repo": repo,
        "title": barrier_str(_strip_tag(title_card.get("title"))) or "",
        **status, "merged": merged, "is_complete": complete,
        "countersigned": countersign is not None, "countersign_id": countersign.get("id") if countersign else None,
        "covered_panel_id": _countersign_panel_id(countersign),
        "cards": cards, "panel_ids": panel_ids, "panel_hold": facts["panel_hold"], "checks": checks,
    }


# --- Workstream projection ------------------------------------------------------------------------------------


def _shared_step(scope: _Scope, cards: Sequence[Card]) -> Optional[str]:
    last = _latest(cards)
    if last is None:
        return None
    if scope.is_attention(last):
        return "attention"
    if last.get("status") == "running":
        return "running"
    return "done" if last.get("status") == "done" else "queued"


_APPROVE_DESIGN = frozenset({"approve_design", "design_approved"})
_DESIGN_DECISIONS = _APPROVE_DESIGN | {"request_design_revision", "design_revision_requested"}


def design_awaiting(card: Card, cards: Sequence[Card], trail_rows: Optional[Sequence[Mapping[str, Any]]]) -> bool:
    """Desktop `designApprovalState(...) === 'awaiting'` (``trail_rows`` ``None``: trail unknown, never awaiting)."""
    if trail_rows is None or card.get("phase") != "design" or card.get("arena_role") == "candidate":
        return False
    if card.get("status") not in ("done", "review"):
        return False
    if any(
        isinstance(d, Mapping) and not d.get("is_superseded") and _low(d.get("decision")) in _DESIGN_DECISIONS
        and (d.get("card_id") == card.get("id") or (not d.get("card_id") and _low(d.get("phase")) == "design"))
        for d in trail_rows
    ):
        return False
    created = _num(card.get("created_at"))
    return not any(norm_phase(c) == "build" and _num(c.get("created_at")) >= created and c.get("id") != card.get("id")
                   for c in cards)


def _framing(scope: _Scope, shared: Sequence[Card], has_units: bool,
             trail_rows: Optional[Sequence[Mapping[str, Any]]]) -> dict[str, Optional[str]]:
    design_cards = [c for c in shared if c.get("phase") == "design"]
    define = _shared_step(scope, [c for c in shared if c.get("phase") == "define"])
    if not design_cards:
        return {"define": define, "design": "skipped" if has_units and define else None}
    awaiting = any(design_awaiting(c, scope.cards, trail_rows) for c in design_cards)
    return {"define": define, "design": "awaiting" if awaiting else _shared_step(scope, design_cards)}


def _ws_state(scope: _Scope) -> str:
    buckets = {scope.bucket(c) for c in scope.cards}
    return "attention" if "attention" in buckets else "active" if "active" in buckets else "completed"


def _unit_hold(unit: Mapping[str, Any]) -> Optional[str]:
    if unit["merged"]:
        return None
    checks = unit["checks"]
    return unit["panel_hold"] or (checks["status"] if checks and checks["blocked"] else None)


def initiative_state(state: str, units: Sequence[Mapping[str, Any]]) -> str:
    """Desktop `initiativeState`: an all-done workstream stays open while a unit is held or unfinished."""
    if state != "completed":
        return state
    holds = [h for h in (_unit_hold(u) for u in units) if h]
    if any(h != "pending" for h in holds) or any(u["state"] in ("attention", "needs_input") for u in units):
        return "attention"
    live = any(not u["merged"] and (u["checks"] or {}).get("live") is True for u in units)
    unfinished = any(not u["is_complete"] and u["state"] != "human" for u in units)
    return "active" if holds or live or unfinished else state


def _human_badge(scope: _Scope, publishable: bool, awaiting: bool) -> Optional[str]:
    if any(needs_input(c) and not scope.in_merged_unit(c) for c in scope.cards):
        return "Needs reply"
    return "Ready to publish" if publishable else "Approve design" if awaiting else None


def _shared_attention(scope: _Scope, shared: Sequence[Card]) -> Optional[str]:
    for kind in ("reject", "block", "inconclusive"):
        if any(scope.unresolved(c, kind) for c in shared):
            return kind
    return None


def _repo_gate_merged(gate: Mapping[str, Any], merged_prs: Sequence[Any]) -> bool:
    number = positive_int(gate.get("pr_number"))
    repo = gate.get("repo_slug") or gate.get("repo")

    def same_repo(other: Any) -> bool:
        if not other or not repo or not isinstance(other, str) or not isinstance(repo, str):
            return True
        return re.sub(r"[^a-z0-9]+", "-", _low(other)) == re.sub(r"[^a-z0-9]+", "-", _low(repo))

    return number is not None and any(
        isinstance(e, Mapping) and e.get("number") == number and same_repo(e.get("repo")) for e in merged_prs)


def has_live_checks(meta: Mapping[str, Any]) -> bool:
    """A running live Mechanical Verification run on a PR that is not merged yet (desktop `hasLiveChecks`)."""
    gates = canonical_or_legacy(meta, "mechanical_verifications", "deterministic_gates")
    merged = _list(meta.get("merged_prs"))
    return any(isinstance(g, Mapping) and g.get("live") is True and g.get("status") == "running"
               and not _repo_gate_merged(g, merged) for g in _list(gates))


# --- Collapsed attention subtitle (desktop `collapsedWorkstreamAttentionSubtitle`) ----------------------------


def served_line(value: Any, limit: int) -> Optional[str]:
    """A served summary string: trimmed, non-blank, one line, at most ``limit`` code points, barrier-clean."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or len(s) > limit or contains_holdout_reference(s):
        return None
    if any(ch != " " and unicodedata.category(ch)[0] in "CZ" for ch in s):
        return None
    return s


def clip_line(value: Any, limit: int) -> Optional[str]:
    """One collapsed line of raw text: whitespace folded, barrier-checked, ellipsized past ``limit`` code points."""
    if not isinstance(value, str) or contains_holdout_reference(value):
        return None
    folded = "".join(" " if ch.isspace() or unicodedata.category(ch)[0] == "C" else ch for ch in value)
    s = re.sub(" +", " ", folded).strip()
    return f"{s[:limit - 1].rstrip()}…" if len(s) > limit else s or None


def _attention_line(value: Any) -> Optional[str]:
    """The headline of a ready ``{headline, detail}`` summary, else ``None``."""
    if not isinstance(value, Mapping):
        return None
    headline = served_line(value.get("headline"), MAX_HEADLINE_CHARS)
    return headline if headline and served_line(value.get("detail"), 320) else None


def _token(value: Any) -> Optional[str]:
    s = value.strip() if isinstance(value, str) else ""
    return s if s and not any(ch.isspace() or unicodedata.category(ch)[0] == "C" for ch in s) else None


def _meta_map(meta: Mapping[str, Any], field: str) -> Mapping[str, Any]:
    value = meta.get(field)
    return value if isinstance(value, Mapping) else {}


def _open_panels(unit: Mapping[str, Any], panels: Panels) -> list[dict[str, Any]]:
    """The unit's active governing panels (newest first) that still disagree, reject or are inconclusive, minus
    the panel its owner countersign covers (settled: it never leads attention)."""
    return [p for pid, p in panels.items() if pid in unit["panel_ids"] and pid != unit["covered_panel_id"]
            and (p["has_disagreement"] or p["consensus"] in ("reject", "inconclusive"))]


def _gate_summary(unit: Mapping[str, Any], meta: Mapping[str, Any]) -> Any:
    repo = _token(unit["repo"])
    if unit["kind"] != "pr" or unit["merged"] or not repo or not unit["number"]:
        return None
    return _meta_map(meta, "gate_summaries").get(f"{repo.lower()}#{unit['number']}")


def _subtitle_sources(units: Sequence[Mapping[str, Any]], meta: Mapping[str, Any], panels: Panels
                      ) -> tuple[list[Any], list[Any]]:
    """Ready panel then Merge Gate summaries, and dissent then Mechanical Verification leads, of attention units."""
    attention = [u for u in units if u["state"] in ("attention", "needs_input")]
    panel_map = _meta_map(meta, "panel_summaries")
    summaries = [panel_map.get(p["id"]) for u in attention for p in _open_panels(u, panels)]
    summaries += [_gate_summary(u, meta) for u in attention]
    leads: list[Any] = [p["dissent_lead"] for u in attention for p in _open_panels(u, panels)]
    leads += ["AI checks held" for u in attention if u["checks"] and u["checks"]["status"] == "fail"]
    return summaries, leads


def _headline(cards: Sequence[Card], summaries: Sequence[Any], fallbacks: Sequence[Any]) -> Optional[str]:
    ready = [c.get("watchdog_alert") for c in cards] + [c.get("attention_summary") for c in cards] + list(summaries)
    line = next((h for h in map(_attention_line, ready) if h), None)
    if line:
        return line
    verdicts = [c for c in cards if verdict_tone(c.get("verdict")) in ("reject", "warn")]
    raw = [c.get("block_reason") for c in cards] + [c.get("last_error") for c in cards] + list(fallbacks)
    raw += [(c.get("attention_summary") or {}).get("headline") if isinstance(c.get("attention_summary"), Mapping)
            else None for c in verdicts] + [c.get("summary") for c in verdicts]
    return next((s for s in (clip_line(r, MAX_HEADLINE_CHARS) for r in raw) if s), None)


def attention_subtitle(scope: _Scope, state: str, units: Sequence[Mapping[str, Any]], meta: Mapping[str, Any],
                       panels: Panels) -> Optional[dict[str, str]]:
    """``{text, tone}`` for a collapsed ``attention`` workstream, else ``None`` (merged units are history)."""
    if state != "attention":
        return None
    settled = {id(c) for u in units if u["merged"] for c in u["cards"]}
    cards = [c for c in scope.cards if id(c) not in settled and scope.is_attention(c)]
    text = _headline(cards, *_subtitle_sources(units, meta, panels))
    if not text:
        return None
    bad = any(scope.unresolved(c, "reject") or _is_hard_block(c) and c.get("status") == "blocked" for c in cards)
    return {"text": text, "tone": "bad" if bad or not cards else "warn"}


# --- Public projection ----------------------------------------------------------------------------------------

# Opt-in meta fields copied verbatim from `GET /cards` ``workstreams[workstream]`` (``mode`` is projected explicitly).
_META_FIELDS = ("read_only", "report_exists", "planned_units", "max_retries", "closed", "closed_reason",
                "merged_prs")


def _latest_activity(cards: Sequence[Card]) -> float:
    return max((_num(c.get("started_at")) or _num(c.get("created_at")) for c in cards), default=0.0)


def _created_at(cards: Sequence[Card]) -> Optional[float]:
    """Workstream creation time: the smallest positive finite card ``created_at``, else ``None``."""
    return min((t for c in cards if 0 < (t := _num(c.get("created_at"))) < math.inf), default=None)


# --- Completion duration (desktop `workstreamCompletion`) ---------------------------------------------------

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_LANDING_DECISIONS = ("land_change", "merge_pr")
# Extended ISO-8601 date-time with an explicit ``Z`` / ``±HH:MM`` offset (offset-less local times never count).
# Offsets are range-checked (00-23 : 00-59) because `fromisoformat` normalizes ``+00:60`` where `Date.parse` rejects it.
_OFFSET_TS_RE = re.compile(
    r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)\Z", re.ASCII
)


def _finite(value: Any) -> Optional[Fraction]:
    """A non-bool finite JSON number as an exact rational (no float overflow on scaling or summing), else ``None``.

    Floats go through ``str`` (the shortest round-trip decimal, as serialized in JSON) so decimal sums such as
    0.3 + 0.7 are exactly 1 rather than the binary 0.99999...; ints stay exact."""
    if type(value) is int:
        return Fraction(value)
    return Fraction(str(value)) if type(value) is float and math.isfinite(value) else None


def _positive_seconds(value: Any) -> Optional[Fraction]:
    t = _finite(value)
    return t if t is not None and t > 0 else None


def _offset_ts_ms(value: Any) -> Optional[int]:
    """Epoch milliseconds (sub-millisecond digits truncated, as JS `Date.parse`) of an offset-explicit ISO string."""
    if not isinstance(value, str) or not _OFFSET_TS_RE.match(value):
        return None
    try:
        dt = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return (dt - _EPOCH) // timedelta(milliseconds=1)


def _landing_ms(row: Any) -> Optional[int]:
    """The ``ts`` of an unsuperseded merged ``land_change`` / ``merge_pr`` row, else ``None``."""
    if not isinstance(row, Mapping) or row.get("is_superseded") is True or row.get("result") != "merged":
        return None
    return _offset_ts_ms(row.get("ts")) if _is_str_in(row.get("decision"), _LANDING_DECISIONS) else None


def _wall_seconds(cards: Sequence[Card], trail_rows: Sequence[Any]) -> Optional[int]:
    # Exact start (not `_created_at`, whose float projection rounds integers above 2**53 and overflows on 10**400).
    start = min((t for c in cards if (t := _positive_seconds(c.get("created_at"))) is not None), default=None)
    ends = [t * 1000 for c in cards if (t := _positive_seconds(c.get("completed_at"))) is not None]
    ends += [Fraction(ms) for row in trail_rows if (ms := _landing_ms(row)) is not None]
    if start is None or not ends:
        return None
    return math.floor(max(Fraction(0), max(ends) - start * 1000) / 1000)


def completion_durations(cards: Sequence[Card], trail_rows: Optional[Sequence[Any]]
                         ) -> tuple[Optional[int], Optional[int]]:
    """``(wall_seconds, active_seconds)`` of a workstream: wall runs from the smallest card ``created_at`` to the
    latest card ``completed_at`` or merged landing ``ts`` (``None`` when either end is missing or the trail is
    unknown, ``trail_rows is None``); active is the floored sum of valid ``active_duration_seconds`` (``None`` when
    no card has one)."""
    wall = None if trail_rows is None else _wall_seconds(cards, trail_rows)
    active = [a for c in cards if (a := _finite(c.get("active_duration_seconds"))) is not None and a >= 0]
    return wall, (math.floor(sum(active)) if active else None)


def _kebab(text: str) -> str:
    """`make_workstream`'s lowercase kebab base (desktop `kebabSlug`: ``Acme/My.API`` -> ``acme-my-api``)."""
    return re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")


def _ws_repo(workstream: str, meta: Mapping[str, Any], repos: Iterable[str]) -> Optional[str]:
    """`GET /cards` ``workstreams[workstream].repo`` when served (authoritative: ``null``, invalid or tainted fail
    closed), else the longest public repo whose kebab ``owner-name-`` prefix names ``workstream`` (desktop `wsName`)."""
    if "repo" in meta:
        resolved = meta["repo"]
        return resolved if isinstance(resolved, str) and _is_repo_path(resolved) else None
    prefixed = ((len(base), repo) for repo in repos if isinstance(repo, str) and _is_repo_path(repo)
                for base in (_kebab(repo) + "-",) if workstream.lower().startswith(base)
                and len(workstream) > len(base))
    return max(prefixed, default=(0, None))[1]


# --- Pre-PR fallback topic (desktop `workstreamFallbackTopic`) -----------------------------------------------

# `validators.make_workstream` keeps 24 characters of the label and 64 of the whole slug.
_TAIL_MAX = 24
_SLUG_MAX = 64
_FRAMING_PHASES = frozenset({"define", "design"})


def strip_tags(title: Any) -> str:
    """``title`` without ALL leading ``[...]`` tags (desktop `stripTag`); a non-string title reads as ``""``."""
    return re.sub(r"^(?:\s*\[[^\]]+\])+\s*", "", title) if isinstance(title, str) else ""


def _name_parts(workstream: str, repos: Iterable[str]) -> tuple[Optional[str], str]:
    """Desktop `wsName`: ``(repo name, slug)`` with the FIRST matching ``<owner>-<repo>-`` prefix stripped."""
    low = workstream.lower()
    for repo in repos:
        owner, _, rest = repo.partition("/")
        name = rest.split("/", 1)[0]
        o, n = _kebab(owner), _kebab(name)
        prefix = f"{o}-{n}-"
        if o and n and low.startswith(prefix) and len(workstream) > len(prefix):
            return name, workstream[len(prefix):]
    return None, workstream


def _repo_candidates(repo: Optional[str], arenas: Sequence[Mapping[str, Any]], cards: Sequence[Card]) -> list[str]:
    """Desktop `workstreamRepoCandidates`: the row repo, this workstream's arena repos, then card PR / local repos."""
    raw: list[Any] = [repo, *(a.get("repo") for a in arenas)]
    for card in cards:
        for key in ("pr", "local_target"):
            ref = card.get(key)
            raw.append(ref.get("repo") if isinstance(ref, Mapping) else None)
    return list(dict.fromkeys(r for r in map(barrier_str, raw) if r is not None))


def _topic(cards: Sequence[Card], arenas: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The first barrier-clean arena title, else the oldest framing card's tag-stripped barrier-clean title."""
    for arena in arenas:
        if title := barrier_str(arena.get("title")):
            return title
    framing = sorted((c for c in cards if norm_phase(c) in _FRAMING_PHASES), key=chrono_key)
    return next((t for c in framing if (t := barrier_str(strip_tags(c.get("title")))) is not None), None)


def _slug_hides_topic(workstream: str, repo_name: Optional[str], slug: str, k: str) -> bool:
    """Desktop `slugHidesTopic`: an unstripped ``<owner>-<repo>-<topic>`` slug (repo unknown), or a tail
    hard-truncated to a strict prefix of the kebabized topic ``k``."""
    def cut(tail: str) -> bool:
        return k != tail and k.startswith(tail) and (len(tail) >= _TAIL_MAX or len(workstream) >= _SLUG_MAX)

    if repo_name is not None:
        return cut(slug.lower())
    parts = workstream.lower().split("-")
    return any(tail == k or cut(tail) for tail in ("-".join(parts[i:]) for i in range(2, len(parts))))


def workstream_fallback_name(workstream: str, repo: Optional[str], cards: Sequence[Card],
                             arenas: Iterable[Any]) -> Optional[str]:
    """The barrier-clean topic the expanded desktop header shows instead of a slug that hides it, else ``None``."""
    own = [a for a in arenas if isinstance(a, Mapping) and a.get("workstream") == workstream]
    topic = _topic(cards, [a for a in own if barrier_str(a.get("arena_id"))])
    k = _kebab(topic or "")
    repo_name, slug = _name_parts(workstream, _repo_candidates(repo, own, cards))
    return topic if k and _slug_hides_topic(workstream, repo_name, slug, k) else None


def _partition(scope: _Scope, meta: Mapping[str, Any], panels: Panels
               ) -> tuple[list[Card], list[dict[str, Any]]]:
    groups: dict[str, list[Card]] = {}
    for card in sorted(scope.cards, key=chrono_key):
        if norm_phase(card) in UNIT_PHASES:
            groups.setdefault(scope.key(card), []).append(card)
    shared = [c for c in scope.cards if norm_phase(c) not in UNIT_PHASES]
    # Groups are inserted in first-card chrono order, so reversing yields newest Unit first (tie: id DESC).
    return shared, [build_unit(key, cards, scope, meta, panels) for key, cards in reversed(groups.items())]


def _human_turn(scope: _Scope, panels: Panels, trail_rows: Optional[Sequence[Mapping[str, Any]]],
                units: Sequence[Mapping[str, Any]]) -> tuple[bool, bool]:
    """Publication candidates come only from unsettled units: a superseded round of a landed unit never asks."""
    settled = {id(c) for u in units if u["merged"] for c in u["cards"]}
    publishable = any(id(c) not in settled and c.get("local_target") and not local_target_landed(c, scope.merged_prs)
                      and can_publish(c, scope.cards, panels) for c in scope.cards)
    awaiting = any(design_awaiting(c, scope.cards, trail_rows) for c in scope.cards)
    return publishable, awaiting


WorkstreamProjection = tuple[dict[str, Any], list[dict[str, Any]], Panels]


def summarize_workstream(workstream: str, cards: Sequence[Card], meta: Optional[Mapping[str, Any]],
                         trail_rows: Optional[Sequence[Mapping[str, Any]]], *, repos: Iterable[str] = (),
                         arenas: Iterable[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """One collapsed workstream summary from its live serialized cards, meta, trail rows (``None``: unknown) and
    the session's arena summaries (only this workstream's are read)."""
    return workstream_projection(workstream, cards, meta, trail_rows, repos=repos, arenas=arenas)[0]


def workstream_projection(workstream: str, cards: Sequence[Card], meta: Optional[Mapping[str, Any]],
                          trail_rows: Optional[Sequence[Mapping[str, Any]]], *, repos: Iterable[str] = (),
                          arenas: Iterable[Mapping[str, Any]] = ()) -> WorkstreamProjection:
    """``(summary, units, panels)``: the `summarize_workstream` summary plus the full `build_unit` facts of every
    unit (newest first, with their ``cards``) and the governing panels they were decided against."""
    meta = meta if isinstance(meta, Mapping) else {}
    merged_prs = _list(meta.get("merged_prs"))
    live = [c for c in cards if isinstance(c, Mapping)]
    panels = compute_panels(live, trail_rows)
    scope = _Scope(live, merged_prs, countersigned_card_ids(live, trail_rows, panels, merged_prs))
    shared, units = _partition(scope, meta, panels)
    raw_state = _ws_state(scope)
    state = initiative_state(raw_state, units)
    human_badge = _human_badge(scope, *_human_turn(scope, panels, trail_rows, units))
    running = sum(1 for c in scope.cards if c.get("status") == "running")
    settled = {id(c) for u in units if u["merged"] for c in u["cards"]}
    held_attention = int(state != raw_state and state == "attention")
    wall, active = completion_durations(scope.cards, trail_rows) if state == "completed" else (None, None)
    display_name = served_line(meta.get("display_name"), MAX_NAME_CHARS)
    repo = _ws_repo(workstream, meta, repos)
    summary: dict[str, Any] = {
        "workstream": workstream,
        "display_name": display_name,
        "fallback_name": None if display_name else workstream_fallback_name(workstream, repo, live, arenas),
        "repo": repo,
        "mode": meta.get("mode"),
        **{field: meta.get(field) for field in _META_FIELDS},
        "read_only": meta.get("read_only") is True,
        "report_exists": meta.get("report_exists") is True,
        "closed": meta.get("closed") is True,
        "merged_prs": merged_prs,
        "card_count": len(scope.cards),
        "running_count": running,
        "can_archive": bool(WORKSTREAM_RE.fullmatch(workstream)) and bool(scope.cards) and running == 0,
        "latest_activity_at": _latest_activity(scope.cards),
        "created_at": _created_at(scope.cards),
        "has_live_checks": has_live_checks(meta),
        "state": state,
        "human_turn": human_badge is not None,
        "human_badge": human_badge,
        "unresolved_attention": _unresolved_count(scope.cards, merged_prs, scope.covered) + held_attention,
        "attention_subtitle": attention_subtitle(scope, state, units, meta, panels),
        "framing": _framing(scope, shared, bool(units), trail_rows),
        "shared_attention": _shared_attention(scope, shared),
        "has_stray_running": any(c.get("status") == "running" and id(c) not in settled for c in scope.cards),
        "completion_wall_seconds": wall,
        "completion_active_seconds": active,
        "units": [{k: u[k] for k in ("key", "kind", "title", "state", "badge", "tone", "merged", "is_complete",
                                     "countersigned")}
                  for u in units],
    }
    return summary, units, panels


def order_workstreams(workstreams: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Newest first by ``created_at`` (``None`` last), then ``workstream`` ASC; status never affects position."""
    return sorted(workstreams, key=lambda w: (-(w.get("created_at") or 0), w["workstream"]))


def session_counts(workstreams: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Session ``{all, active, attention, done, unresolved_attention, total_cards}`` over workstream summaries."""
    states = [w["state"] for w in workstreams]
    return {
        "all": len(states),
        "active": sum(1 for s in states if s != "completed"),
        "attention": states.count("attention"),
        "done": states.count("completed"),
        "unresolved_attention": sum(int(w["unresolved_attention"]) for w in workstreams),
        "total_cards": sum(int(w["card_count"]) for w in workstreams),
    }


# --- Public governing-trail projection (`GET /cards` ``workstreams[ws].governing_trail``) ---------------------

# Exactly the row keys and the per-decision ``evidence`` keys the panel (`compute_panels`, Desktop `panels.ts`),
# design-approval (`design_awaiting`, `designApprovalState`) and merged-PR (`isUnitMerged`) readers use. Every value
# must also pass a strict grammar (safe ID, path-free text, non-negative count, canonical repo / PR URL); anything
# else (``why`` / ``actor`` outside ``countersign_rejection`` rows, supersession links, host paths anywhere inside a
# string) never leaves the server.
_GOVERNING_ROW_KEYS = ("id", "ts", "workstream", "repo_slug", "phase", "card_id", "decision", "result")
_SAFE_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
# Any slash, backslash or tilde (``/srv/x``, ``file://``, ``~/``, ``C:\``, ``\\host``) or control character.
_UNSAFE_TEXT_RE = re.compile(r"[/\\~\x00-\x1f\x7f-\x9f\u2028\u2029]")
# A forge change URL: GitHub ``/pull/<n>`` or GitLab ``/-/merge_requests/<n>`` on any host (nested group paths).
_CHANGE_URL_RE = re.compile(
    r"\Ahttps://[a-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9_.-]+){2,}/(?:pull|-/merge_requests)/[1-9][0-9]{0,9}\Z"
)
_REPO_PATH_RE = re.compile(r"\A[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+\Z")
_LANE_REF_KEYS = ("task_id", "id")


def _pub_id(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and _SAFE_ID_RE.match(value) else None


def _pub_text(value: Any) -> Optional[str]:
    ok = isinstance(value, str) and value.strip() and len(value) <= 500 and not _UNSAFE_TEXT_RE.search(value)
    return value if ok else None


def _pub_count(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _pub_bool(value: Any) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _pub_change_id(value: Any) -> Optional[int | str]:
    """A positive change number, or a local branch name (`validate_change_id` on the ``local`` forge)."""
    if isinstance(value, int):
        return value if _pub_count(value) else None
    try:
        return validate_change_id(value, forge="local") if isinstance(value, str) and len(value) <= 200 else None
    except ValueError:
        return None


def _pub_pr_number(value: Any) -> Optional[int]:
    return value if _pub_count(value) else None


def _pub_repo(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and _REPO_PATH_RE.match(value) else None


def _pub_change_url(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and _CHANGE_URL_RE.match(value) else None


def _pub_branch(value: Any) -> Optional[str]:
    try:
        return validate_default_branch(value) if isinstance(value, str) and len(value) <= 200 else None
    except ValueError:
        return None


def _pub_full_sha(value: Any) -> Optional[str]:
    return value.lower() if isinstance(value, str) and FULL_SHA_RE.fullmatch(value) else None


def _pub_ids(value: Any) -> Optional[list[str]]:
    return [x for x in value if _pub_id(x)] if isinstance(value, list) else None


def _pub_keyed(lane: Any, keys: Sequence[str]) -> dict[str, str]:
    return {k: lane[k] for k in keys if _pub_id(lane.get(k))} if isinstance(lane, Mapping) else {}


def _pub_lanes(value: Any) -> Optional[list[Any]]:
    """Lane references projected to a safe scalar ID or ``{task_id, id}``; unusable lanes are dropped."""
    if not isinstance(value, list):
        return None
    refs = [_pub_id(lane) or _pub_keyed(lane, _LANE_REF_KEYS) for lane in value]
    return [r for r in refs if r]


def _pub_panel_lanes(value: Any) -> Optional[list[dict[str, str]]]:
    if not isinstance(value, list):
        return None
    lanes = [_pub_keyed(lane, _SPAWN_LANE_KEYS) for lane in value]
    return [lane for lane in lanes if lane]


_PUBLISH_FIELDS: dict[str, Any] = {
    "change_id": _pub_pr_number, "repo": _pub_repo, "branch": _pub_branch, "base_branch": _pub_branch,
    "head_sha": _pub_full_sha, "url": _pub_change_url,
}
_EVIDENCE_PROJECTIONS: dict[str, dict[str, Any]] = {
    "spawn_verify": {"panel_id": _pub_id, "panel_lanes": _pub_panel_lanes, "expected_lane_ids": _pub_ids,
                     "expected_lane_count": _pub_count, "lanes": _pub_lanes},
    "verify_panel_consensus": {"panel_id": _pub_id, "lanes": _pub_lanes, "lane_fingerprint": _pub_text,
                               "expected_lane_ids": _pub_ids, "expected_lane_count": _pub_count,
                               "lane_count": _pub_count, "missing_lane_ids": _pub_ids,
                               "has_disagreement": _pub_bool, "disagreement_summary": _pub_text},
    "land_change": {"change_id": _pub_change_id, "repo": _pub_repo, "url": _pub_change_url},
    COUNTERSIGN_DECISION: {"change_id": _pub_change_id, "repo": _pub_repo, "head_sha": _pub_full_sha,
                           "verify_card_ids": _pub_ids, "panel_id": _pub_id},
    # Historical read-only pre-rename rows: numbered Changes only, never a branch string.
    "merge_pr": {"pr_number": _pub_pr_number, "change_id": _pub_pr_number, "repo": _pub_repo, "url": _pub_change_url},
    # Published numbered Changes only (`published_changes_from_trail`), never a branch-string change id.
    "publish_change": _PUBLISH_FIELDS,
    "publish_pr": {"pr_number": _pub_pr_number, **_PUBLISH_FIELDS},
}


def _public_governing_evidence(decision: Any, ev: Any) -> dict[str, Any]:
    """Decision-specific evidence allowlist; design and every other decision expose ``{}``."""
    fields = _EVIDENCE_PROJECTIONS.get(decision, {}) if isinstance(decision, str) else {}
    if not isinstance(ev, Mapping):
        return {}
    projected = {key: project(ev.get(key)) for key, project in fields.items()}
    if decision in ("merge_pr", "publish_pr") and "change_id" in ev and projected["change_id"] is None:
        # A present-but-invalid canonical key wins over the legacy one (`merged_prs_from_trail`): never expose
        # `pr_number` as a usable fallback target.
        projected["pr_number"] = None
    return {key: value for key, value in projected.items() if value is not None}


def _pub_row_value(value: Any) -> Any:
    finite = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return value if finite or value == "" or _pub_text(value) is not None else None


def public_governing_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """The allowlisted public shape of one governing `trail.db` row: `_GOVERNING_ROW_KEYS` path-free scalars,
    (``None`` when missing or unsafe), ``is_superseded`` and the decision-specific ``evidence``; a
    ``countersign_rejection`` row also carries its owner ``actor`` (``cli`` / ``human``) and path-free ``why``."""
    out = {k: _pub_row_value(row.get(k)) for k in _GOVERNING_ROW_KEYS}
    out["is_superseded"] = row.get("is_superseded") is True
    out["evidence"] = _public_governing_evidence(row.get("decision"), row.get("evidence"))
    if row.get("decision") == COUNTERSIGN_DECISION:
        actor, why = row.get("actor"), _pub_text(row.get("why"))
        out["actor"] = actor if actor in COUNTERSIGN_ACTORS else None
        out["why"] = why if why is not None and not contains_holdout_reference(why) else None
    return out


def empty_session() -> dict[str, Any]:
    return {"workstreams": [], "counts": dict(EMPTY_COUNTS)}


__all__ = [
    "EMPTY_COUNTS", "UNIT_PHASES", "barrier_str", "build_unit", "can_publish", "card_needs_attention",
    "card_unit_key", "chrono_key", "clip_line", "completion_durations", "compute_panels", "countersigned_card_ids", "design_awaiting", "empty_session",
    "has_live_checks", "initiative_state", "is_superseded_block", "is_superseded_verdict", "key_is_merged", "norm_phase", "order_workstreams", "parse_pr_unit_key",
    "positive_int", "public_governing_row", "served_line", "session_counts", "summarize_workstream", "workstream_unresolved_attention",
    "unit_checks", "unit_change", "PANEL_SEVERITY",
]
