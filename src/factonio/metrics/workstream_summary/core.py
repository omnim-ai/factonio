"""Workstream summary core: wire helpers, delivery-unit keys, verification panels and publish eligibility
(desktop `deliveryUnitKey`, `computeWorkstreamPanels`, `publishEligibility`). Zero I/O.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from datetime import datetime
from collections.abc import Mapping
from functools import cached_property
from typing import Any, Iterable, Iterator, Optional, Sequence

from ...foundation.validators import FULL_SHA_RE, validate_repo_path
from ...foundation.vocabulary import (
    INCONCLUSIVE_VERDICTS,
    REJECT_VERDICTS,
    SPECIALIST_PHASE,
    contains_holdout_reference,
    normalize_card_phase,
)
from ...verification.panel_parts.stamps import BEHAVIOR_ROLE, CODE_ROLE, panel_shortfall


Card = Mapping[str, Any]

UNIT_PHASES = frozenset({"build", "verify-code", "verify-behavior"})
REVIEW_PHASES = frozenset({"verify-code", "verify-behavior", SPECIALIST_PHASE})
FRAMING_PHASES = frozenset({"define", "design"})
ATTENTION_STATUSES = frozenset({"blocked", "triage"})
OPEN_VERDICTS = REJECT_VERDICTS | INCONCLUSIVE_VERDICTS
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


def low_text(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def verdict_tone(verdict: Any) -> Optional[str]:
    """Desktop `verdictTone`: ``reject`` / ``pass`` / ``warn`` (inconclusive) / ``None``."""
    v = verdict.lower() if isinstance(verdict, str) else ""
    if v in REJECT_VERDICTS:
        return "reject"
    return {"pass": "pass", "inconclusive": "warn"}.get(v)


def raises_attention(card: Card) -> bool:
    """Only Unit and Framing Cards can raise card-level Workstream Attention (an allowlist: any other phase's
    reject, inconclusive, block or triage stays visible history, never Attention)."""
    return norm_phase(card) in UNIT_PHASES or norm_phase(card) in FRAMING_PHASES


def needs_input(card: Card) -> bool:
    return card.get("status") == "blocked" and card.get("block_kind") == "needs_input"


def num_or_zero(value: Any) -> float:
    return float(value) if type(value) in (int, float) and value == value else 0.0


def chrono_key(card: Card) -> tuple[float, float, str]:
    """Card creation order (`verification.rounds.card_age_key`): a same-second tie by the board's insertion order
    (``seq``; a card without one sorts after those with one), then id."""
    seq = card.get("seq")
    return (num_or_zero(card.get("created_at")), float(seq) if type(seq) is int else math.inf, str(card.get("id")))


def repo_key(repo: Any) -> str:
    """A repository spelling folded to its canonical receipt key (``owner-repo``, lowercase; ``""`` without one)."""
    return re.sub(r"^-+|-+$", "", re.sub(r"[^a-z0-9-]+", "-", low_text(repo)))[:64]


def latest_card(cards: Iterable[Card]) -> Optional[Card]:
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


def newest_row(rows: Iterable[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    return max(rows, key=lambda d: ts_seconds(d.get("ts")) or 0.0, default=None)


def list_or_empty(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def is_str_in(value: Any, table: Any) -> bool:
    """``value in table`` for a string ``value`` only (an unhashable or non-string wire value never matches)."""
    return isinstance(value, str) and value in table


def strip_tags(title: Any) -> str:
    """``title`` without ALL leading ``[...]`` tags (desktop `stripTag`); a non-string title reads as ``""``."""
    return re.sub(r"^(?:\s*\[[^\]]+\])+\s*", "", title) if isinstance(title, str) else ""


# --- Delivery units (desktop `deliveryUnitKey`) ---------------------------------------------------------------


def pr_unit_key(card: Card) -> Optional[str]:
    pr = card.get("pr")
    if isinstance(pr, Mapping) and positive_int(pr.get("number")) is not None:
        return f"pr:{(barrier_str(pr.get('repo')) or '').strip().lower()}#{pr['number']}"
    return None


def _target_unit_key(card: Card) -> Optional[str]:
    """``pr:<repo_lower>#<n>``, else ``local:<branch>``, else ``None``."""
    pr_key = pr_unit_key(card)
    if pr_key:
        return pr_key
    local = card.get("local_target")
    branch = barrier_str(local.get("branch")) if isinstance(local, Mapping) else None
    return f"local:{branch}" if branch else None


def unit_slug(card: Card) -> Optional[str]:
    raw = barrier_str(card.get("unit"))
    return raw.strip().lower() if raw else None


def _can_inherit_parent(node: Card, parent: Card, active_unit: Optional[str]) -> bool:
    """Distinct slugs never fold; build -> build needs equal slugs, or (both unstamped) a parent with no target."""
    parent_unit = unit_slug(parent)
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
    other = low_text(entry.get("repo"))
    return not repo or not other or other == repo


def merged_pr_entry(unit_key: Optional[str], merged_prs: Iterable[Any]) -> Optional[Mapping[str, Any]]:
    """The ``merged_prs`` entry settling the ``pr:<repo>#<n>`` unit key (`_merged_pr_matches`), else ``None``."""
    ref = parse_pr_unit_key(unit_key)
    return None if ref is None else next((e for e in merged_prs if _merged_pr_matches(e, *ref)), None)


def key_is_merged(unit_key: Optional[str], merged_prs: Iterable[Any]) -> bool:
    return merged_pr_entry(unit_key, merged_prs) is not None


def _landed_local_matches(entry: Any, target: Mapping[str, Any]) -> bool:
    """A landed local branch entry (``number`` ``None``) at exactly the target's branch and head; the target's repo
    and destination branch must agree when the target names them."""
    if not isinstance(entry, Mapping) or entry.get("number") is not None:
        return False
    if entry.get("change_id") != target.get("branch") or low_text(entry.get("head_sha")) != low_text(target.get("head_sha")):
        return False
    repo, base = low_text(target.get("repo")), target.get("base_branch")
    return (not repo or low_text(entry.get("repo")) == repo) and (not base or entry.get("base_branch") == base)


def _landable_local_target(card: Card) -> Optional[Mapping[str, Any]]:
    """``card``'s local branch target when it names a branch and a full head SHA, else ``None``."""
    target = card.get("local_target")
    if not isinstance(target, Mapping) or not barrier_str(target.get("branch")):
        return None
    return target if FULL_SHA_RE.fullmatch(low_text(target.get("head_sha"))) else None


def landed_local_entry(card: Card, merged_prs: Iterable[Any]) -> Optional[Mapping[str, Any]]:
    """The merged local ``land_change`` entry of ``card``'s local branch target at its exact head, else ``None``."""
    target = _landable_local_target(card)
    return None if target is None else next((e for e in merged_prs if _landed_local_matches(e, target)), None)


def local_target_landed(card: Card, merged_prs: Iterable[Any]) -> bool:
    """``card``'s local branch target already landed at its exact head (a merged local ``land_change`` row)."""
    return landed_local_entry(card, merged_prs) is not None


class LandingIndex:
    """``merged_prs`` indexed in one pass so each lookup returns exactly the entry `merged_pr_entry` /
    `landed_local_entry` would (the first matching one in list order) without rescanning the list."""

    def __init__(self, merged_prs: Iterable[Any]) -> None:
        self._prs: dict[tuple[int, str], tuple[int, Mapping[str, Any]]] = {}  # (number, repo_lower) -> first
        self._numbers: dict[int, tuple[int, Mapping[str, Any]]] = {}  # number -> first entry of any repo
        self._local: dict[tuple[str, str], list[Mapping[str, Any]]] = {}  # (branch, head_lower) -> entries
        for pos, entry in enumerate(merged_prs):
            if not isinstance(entry, Mapping):
                continue
            number, change_id = positive_int(entry.get("number")), entry.get("change_id")
            if number is not None:
                self._prs.setdefault((number, low_text(entry.get("repo"))), (pos, entry))
                self._numbers.setdefault(number, (pos, entry))
            elif isinstance(change_id, str):  # `_landed_local_matches` rechecks the rest in-bucket
                self._local.setdefault((change_id, low_text(entry.get("head_sha"))), []).append(entry)

    def pr_entry(self, unit_key: Optional[str]) -> Optional[Mapping[str, Any]]:
        """`merged_pr_entry` by lookup: a blank repo on either side matches (`_merged_pr_matches`)."""
        ref = parse_pr_unit_key(unit_key)
        if ref is None:
            return None
        repo, number = ref
        hits = [self._numbers.get(number)] if not repo else [self._prs.get((number, repo)), self._prs.get((number, ""))]
        first = min((hit for hit in hits if hit is not None), key=lambda hit: hit[0], default=None)
        return first[1] if first is not None else None

    def local_entry(self, card: Card) -> Optional[Mapping[str, Any]]:
        """`landed_local_entry` by lookup on the target's exact branch + head, then its repo / base agreement."""
        target = _landable_local_target(card)
        if target is None:
            return None
        bucket = self._local.get((target["branch"], low_text(target["head_sha"])), ())
        return next((entry for entry in bucket if _landed_local_matches(entry, target)), None)


def local_round_current(cards: Iterable[Card]) -> tuple[Optional[Card], list[Card]]:
    """``(current, later)``: a local unit's current-round card (its newest card targeting a not-yet-seen head) and
    the targetless cards after it. A late card targeting an already-seen head belongs to that earlier round."""
    current: Optional[Card] = None
    later: list[Card] = []
    heads: set[tuple[Any, Any, str]] = set()
    for card in sorted(cards, key=chrono_key):
        target = card.get("local_target")
        if not isinstance(target, Mapping):
            later.append(card)
        elif (head := (target.get("branch"), target.get("base_branch"), low_text(target.get("head_sha")))) not in heads:
            heads.add(head)
            current, later = card, []
    return current, later


def local_round_landed(cards: Iterable[Card], merged_prs: Sequence[Any]) -> bool:
    """A local unit's current round (`local_round_current`) landed at exactly its head and no newer card is in
    flight, so older landings on a kept/reused branch never settle a newer target, and a late card targeting an
    already-seen head never clears a later round's cards."""
    current, later = local_round_current(cards)
    return (current is not None and local_target_landed(current, merged_prs)
            and all(c.get("status") == "done" for c in later))


def unit_is_settled(unit_key: str, unit_cards: Iterable[Card], merged_prs: Sequence[Any]) -> bool:
    """A merged PR unit, or a local unit whose current round landed: its leftover attention is settled."""
    if unit_key.startswith("local:"):
        return local_round_landed(unit_cards, merged_prs)
    return key_is_merged(unit_key, merged_prs)


def _target_repo(card: Card) -> str:
    """The full repository path, lowercase, of ``card``'s own target, else of its Repository stamp (``""``: unknown).
    Never `repo_key`, which gives two repositories one key."""
    named = (t.get("repo") for t in (card.get("pr"), card.get("local_target")) if isinstance(t, Mapping))
    return low_text(next((r for r in named if low_text(r)), None) or card.get("repo_stamp"))


def _same_repository(node: Card, repo: str) -> bool:
    """``node``'s own repository does not contradict the repository ``repo`` (either may be unknown)."""
    mine = _target_repo(node)
    return not mine or not repo or mine == repo


def _delivers_same_unit(card: Card, node: Card, phases: frozenset[str]) -> bool:
    """``card`` is a Card in ``phases`` with its own target, of ``node``'s Unit and Repository."""
    return (norm_phase(card) in phases and _target_unit_key(card) is not None and unit_slug(card) == unit_slug(node)
            and _same_repository(node, _target_repo(card)))


_Created = tuple[float, float]  # a Card's creation order without its id (`chrono_key`)


class RetryIndex:
    """What a targetless Retry is looked up in (`_row_card`): the local branches and the reviewed deliveries of one
    snapshot's Units, and its merged Changes. Built on first use in one pass over ``cards`` and one over
    ``merged_prs``; one instance serves every `card_unit_key` of that snapshot, merge-aware or not. Entries are kept per
    repository and once under ``None`` for a Retry of unknown repository, which any repository is compatible with
    (`_same_repository`)."""

    def __init__(self, cards: Iterable[Card], merged_prs: Iterable[Any]) -> None:
        self._cards, self._merged_prs = cards, merged_prs

    @cached_property
    def _landings(self) -> LandingIndex:
        return LandingIndex(self._merged_prs)

    def merged(self, target: Card) -> bool:
        """`key_is_merged` of ``target``'s own Change."""
        return pr_unit_key(target) is not None and self._landings.pr_entry(pr_unit_key(target)) is not None

    @cached_property
    def _built(self) -> tuple[dict[tuple[Any, ...], tuple[int, Card]],
                              dict[tuple[Any, ...], tuple[list[_Created], dict[_Created, set[str]]]]]:
        branches: dict[tuple[Any, ...], tuple[int, Card]] = {}  # (unit, repo, unit key) -> its first Card
        reviews: dict[tuple[Any, ...], dict[_Created, set[str]]] = {}  # (unit, repo) -> time -> unit keys
        for pos, card in enumerate({str(c.get("id")): c for c in self._cards}.values()):
            key, phase = _target_unit_key(card), norm_phase(card)
            if key is None:
                continue
            for repo in (_target_repo(card), None):
                if phase in UNIT_PHASES and key.startswith("local:"):
                    branches.setdefault((unit_slug(card), repo, key), (pos, card))
                if phase in REVIEW_PHASES:
                    times = reviews.setdefault((unit_slug(card), repo), {})
                    times.setdefault(chrono_key(card)[:2], set()).add(key)
        return branches, {unit: (sorted(times), times) for unit, times in reviews.items()}

    @staticmethod
    def _repos(node: Card) -> tuple[Optional[str], ...]:
        """The entries compatible with ``node``'s repository: its own and the unknown one, or all for an unknown."""
        repo = _target_repo(node)
        return (repo, "") if repo else (None,)

    def seeded(self, node: Card) -> list[Card]:
        """The first Card of ``node``'s Unit and Repository on the local branch its generated ``seed_branch`` stamp
        names; every other one there is on the same row."""
        seed = barrier_str(node.get("seed_branch"))
        if not seed:
            return []
        found = [hit for repo in self._repos(node)
                 if (hit := self._built[0].get((unit_slug(node), repo, f"local:{seed}")))]
        return [min(found, key=lambda hit: hit[0])[1]] if found else []

    def newest_reviewed(self, node: Card) -> set[str]:
        """The unit keys ``node``'s Unit had reviewed last when ``node`` was created."""
        newest: dict[_Created, set[str]] = {}
        for repo in self._repos(node):
            order, times = self._built[1].get((unit_slug(node), repo), ([], {}))
            if at := bisect_right(order, chrono_key(node)[:2]):
                newest.setdefault(order[at - 1], set()).update(times[order[at - 1]])
        return newest[max(newest)] if newest else set()


def _without_published_branches(linked: list[Card]) -> list[Card]:
    """``linked`` less the targetless cards and the local branches older than a linked numbered Change: work on a
    branch before its publication is that Change's own past, not another Change."""
    published = latest_card(c for c in linked if pr_unit_key(c))
    return [c for c in linked if pr_unit_key(c) or (_target_unit_key(c) and (
        published is None or chrono_key(c)[:2] > chrono_key(published)[:2]))]


def _row_card(node: Card, linked: Iterable[Card], cards_by_id: Mapping[str, Card], retries: RetryIndex,
              merge_aware: bool) -> Optional[Card]:
    """The Card whose row the targetless ``node`` is shown on, by its strongest evidence: the Cards it is ``linked``
    to, else its seed branch, else the reviews whose findings it was created to repair (``retry_sources``; only when
    every one is a review of its Unit and Repository, and only those of the Unit's newest reviewed delivery: a finding
    can stay open for rounds, so an older one alone never says which round is current). Weaker evidence never
    contradicts stronger, except that two different numbered Changes anywhere prove none; an already merged one is no
    evidence for a Build. Without any Change: a linked targetless Build, else a Build itself."""
    own = node if norm_phase(node) == "build" else None
    linked = [c for c in linked if _same_repository(node, _target_repo(c))]
    stamped = [cards_by_id.get(str(i), {}) for i in list_or_empty(node.get("retry_sources"))] if own else []
    if own and merge_aware:
        linked, stamped = ([c for c in cards if not retries.merged(c)] for cards in (linked, stamped))
    sources = [c for c in stamped if _delivers_same_unit(c, node, REVIEW_PHASES)]
    if len({pr_unit_key(c) for c in (*linked, *sources)} - {None}) > 1:
        return own
    targets = _without_published_branches(linked) or (retries.seeded(node) if own else [])
    if not targets and sources and len(sources) == len(stamped):
        newest = retries.newest_reviewed(node)
        targets = [c for c in sources if _target_unit_key(c) in newest]
    if targets:
        return targets[0] if len({_target_unit_key(c) for c in targets}) == 1 else own
    return next(iter(linked), own)


def card_unit_key(card: Card, cards_by_id: Mapping[str, Card], *, merged_prs: Sequence[Any] = (),
                  retries: Optional[RetryIndex] = None) -> str:
    """Delivery unit of ``card``: target key -> the one Change its evidence proves (`_row_card`) -> ``card:<id>``
    (build) -> ``unlinked``.

    Iterative depth-first walk over ``parents`` with one shared ``seen`` set (cycle-safe, no recursion limit); each hop
    must pass `_can_inherit_parent` against the first ``unit`` slug on the walk, and a link to a targetless card leads
    to that card's own row. This only groups cards for display; the card itself still has no target. Non-unit phases
    get ``other:<phase>`` so they never share a unit with delivery cards.
    A caller that keys a whole snapshot passes one `RetryIndex` of its cards and ``merged_prs`` as ``retries``; without
    ``merged_prs`` the key is not merge-aware.
    """
    if norm_phase(card) not in UNIT_PHASES:
        return f"other:{card.get('phase')}"
    if own := _target_unit_key(card):
        return own
    retries = retries or RetryIndex(cards_by_id.values(), merged_prs)
    row: Optional[Card] = None
    seen = {str(card.get("id"))}
    stack: list[tuple[Card, Optional[str], Iterator[Any], list[Card]]] = [
        (card, unit_slug(card), iter(list_or_empty(card.get("parents"))), [])]
    while stack:
        node, unit, parents, linked = stack[-1]
        parent = _next_unit_parent(node, parents, cards_by_id, seen, unit)
        if parent is None:
            stack.pop()
            row = _row_card(node, linked, cards_by_id, retries, bool(merged_prs))
            if stack and row is not None:
                stack[-1][3].append(row)
        elif _target_unit_key(parent) is not None:
            linked.append(parent)
        else:
            seen.add(str(parent.get("id")))
            stack.append((parent, unit or unit_slug(parent), iter(list_or_empty(parent.get("parents"))), []))
    return "unlinked" if row is None else _target_unit_key(row) or f"card:{row.get('id')}"


# --- Verification panels (desktop `computeWorkstreamPanels`) --------------------------------------------------


PANEL_SEVERITY = {"reject": 3, "inconclusive": 2, "pending": 1, "pass": 0}
SPAWN_LANE_KEYS = ("verify_code_task_id", "verify_behavior_task_id", "verify_diff_task_id",
                    "verify_blackbox_task_id", "task_id")


def _lane_bucket(verdict: Any) -> Optional[str]:
    v = str(verdict if verdict is not None else "").strip().lower()
    if not v:
        return None
    return "reject" if v in REJECT_VERDICTS else "pass" if v == "pass" else "inconclusive"


def _bucket_lanes(lanes: Sequence[Card]) -> tuple[dict[str, list[Card]], bool]:
    buckets: dict[str, list[Card]] = {"pass": [], "reject": [], "inconclusive": [], "pending": []}
    incomplete = False
    for lane in lanes:
        bucket = _lane_bucket(lane.get("verdict"))
        complete = lane.get("status") == "done" and bucket is not None
        incomplete = incomplete or not complete
        buckets[bucket if bucket is not None and (complete or bucket != "pass") else "pending"].append(lane)
    return buckets, incomplete


def _live_consensus(buckets: Mapping[str, list[Card]], incomplete: bool, lanes: Sequence[Card]) -> str:
    if buckets["reject"]:
        return "reject"
    if buckets["inconclusive"]:
        return "inconclusive"
    if incomplete:
        return "pending"
    shortfall = panel_shortfall((norm_phase(lane), lane.get("panel_vendor")) for lane in lanes)
    return "pass" if shortfall is None else "inconclusive"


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
    for lane in list_or_empty(ev.get("panel_lanes")):
        if isinstance(lane, Mapping):
            ids.update(str(lane[k]) for k in SPAWN_LANE_KEYS if lane.get(k))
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


_ROLE_LABELS = {CODE_ROLE: "Code Check", BEHAVIOR_ROLE: "Behavior Check"}


def dissent_lead(buckets: Mapping[str, list[Card]]) -> Optional[str]:
    """``<vendors> reject vs <vendors> pass``; a vendor whose own lanes disagree is named with each lane's check."""
    worst = "reject" if buckets["reject"] else "inconclusive"
    others = [b for b in ("pass", "reject", "inconclusive") if b != worst and buckets[b]]
    if not buckets[worst] or not others:
        return None

    sides = [{str(lane.get("panel_vendor") or "unknown") for lane in buckets[b]} for b in (worst, *others)]

    def name(lane: Card) -> str:
        vendor, role = str(lane.get("panel_vendor") or "unknown"), _ROLE_LABELS.get(norm_phase(lane))
        return f"{vendor} {role}" if role and sum(vendor in side for side in sides) > 1 else vendor

    def names(lanes: list[Card]) -> str:
        return ", ".join(dict.fromkeys(map(name, lanes)))

    return f"{names(buckets[worst])} {worst} vs " + ", ".join(f"{names(buckets[b])} {b}" for b in others)


def _panel_row(rows: Sequence[Mapping[str, Any]], panel_id: str) -> Optional[Mapping[str, Any]]:
    return newest_row(d for d in rows if d["evidence"].get("panel_id") == panel_id)


def _build_panel(panel_id: str, lanes: list[Card], consensus_rows: Sequence[Mapping[str, Any]],
                 spawn_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    lanes = sorted(lanes, key=chrono_key)
    buckets, incomplete = _bucket_lanes(lanes)
    live = _live_consensus(buckets, incomplete, lanes)
    row = _panel_row(consensus_rows, panel_id)
    result = row.get("result") if row is not None else None
    recorded = result if is_str_in(result, PANEL_SEVERITY) and result != "pending" else None
    expected, count, recorded_ids = _expected_lanes(
        [d for d in spawn_rows if str(d["evidence"].get("panel_id") or "") == panel_id], row)
    live_ids = {str(lane.get("id")) for lane in lanes}
    stale = recorded == "pass" and recorded_ids is not None and recorded_ids != live_ids
    consensus = _combined_consensus(live, recorded, stale)
    short = bool(expected - live_ids) or count > len(lanes)
    decided = [b for b in ("pass", "reject", "inconclusive") if buckets[b]]
    disagree = len(decided) > 1 or bool(row is not None and row["evidence"].get("has_disagreement"))
    summary = row["evidence"].get("disagreement_summary") if row is not None else None
    lead = (str(summary) if summary else dissent_lead(buckets)) if disagree else None
    return {"id": panel_id, "consensus": "inconclusive" if short and consensus != "reject" else consensus,
            "has_disagreement": disagree, "dissent_lead": lead, "expected_lanes": max(count, len(lanes)),
            "decided_lanes": len(lanes) - len(buckets["pending"]),
            "created_at": max((num_or_zero(lane.get("created_at")) for lane in lanes), default=0.0)}


Panels = dict[str, dict[str, Any]]


def compute_panels(cards: Sequence[Card], trail_rows: Optional[Sequence[Mapping[str, Any]]]) -> Panels:
    """``{panel_id: {id, consensus, has_disagreement, dissent_lead, expected_lanes, decided_lanes, created_at}}``
    newest panel first, from the panel lanes and the `trail.db` ``verify_panel_consensus`` / ``spawn_verify`` rows
    (``expected_lanes``: the larger of the spawned and the present lanes; ``decided_lanes``: the lanes outside the
    pending bucket, the ones consensus counts)."""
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


def is_repo_path(repo: str) -> bool:
    try:
        validate_repo_path(repo)
    except ValueError:
        return False
    return True


def publish_target(card: Card) -> Optional[tuple[str, str, str]]:
    """``(repo, branch, head_sha)`` of an unpublished local Build target with a known repo, else ``None``."""
    target = card.get("local_target")
    if not isinstance(target, Mapping) or card.get("pr") or _is_verify(card) or norm_phase(card) == SPECIALIST_PHASE:
        return None
    branch, sha, repo = barrier_str(target.get("branch")), low_text(target.get("head_sha")), barrier_str(target.get("repo"))
    if not branch or not FULL_SHA_RE.fullmatch(sha) or not repo or not is_repo_path(repo):
        return None
    return repo, branch, sha


def _is_local_lane(card: Card, repo: str, branch: str, sha: str) -> bool:
    lt = card.get("local_target")
    if not isinstance(lt, Mapping) or not _is_verify(card):
        return False
    lane_repo = low_text(lt.get("repo"))
    return lt.get("branch") == branch and low_text(lt.get("head_sha")) == sha and (not lane_repo or lane_repo == low_text(repo))


def verified_base(card: Card, cards: Sequence[Card]) -> Optional[str]:
    """The one base branch every local lane at ``card``'s exact publish target was verified against, else ``None``
    (conflicting or unnamed: never guessed), as `verification.local_branch_verification_status` decides it."""
    target = publish_target(card)
    bases = {c["local_target"].get("base_branch") for c in cards if target is not None and _is_local_lane(c, *target)}
    base = bases.pop() if len(bases) == 1 else None
    return base if isinstance(base, str) and base.strip() else None


def standard_verified(standard: Sequence[Card]) -> bool:
    def passed(phase: str) -> bool:
        return any(norm_phase(c) == phase and c.get("status") == "done" and verdict_tone(c.get("verdict")) == "pass"
                   for c in standard)

    clean = all(c.get("status") == "done" and verdict_tone(c.get("verdict")) == "pass" for c in standard)
    return passed("verify-code") and passed("verify-behavior") and clean


def _newer_build_on_branch(card: Card, repo: str, branch: str, cards: Sequence[Card]) -> bool:
    """A chronologically newer Build card targets the same ``(repo, branch)`` (repo case-insensitive), whether it
    moved to a newer head or was promoted to its Change: ``card`` is an obsolete round of that branch."""
    mine, repo = chrono_key(card), low_text(repo)
    for other in cards:
        lt = other.get("local_target")
        if (norm_phase(other) == "build" and isinstance(lt, Mapping) and lt.get("branch") == branch
                and low_text(lt.get("repo")) == repo and chrono_key(other) > mine):
            return True
    return False


def can_publish(card: Card, cards: Sequence[Card], panels: Panels) -> bool:
    """The newest local Build target of its ``(repo, branch)``, `locally_verified`."""
    target = publish_target(card)
    if target is not None and _newer_build_on_branch(card, target[0], target[1], cards):
        return False
    return locally_verified(card, cards, panels)


def locally_verified(card: Card, cards: Sequence[Card], panels: Panels) -> bool:
    """``card``'s unpublished local target is verified at exactly its head (standard lanes pass, or its panel passed)."""
    target = publish_target(card)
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
    return standard_verified(standard)
