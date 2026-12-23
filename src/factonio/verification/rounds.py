"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it,
and the ledger reads which recorded run of a Card a later Card saw: `stamped_run_seen` from the source run and head the
later Card's header recorded when its prior findings were read (`prior_sources_stamp`), else (a Card created before
that stamp) `run_seen` from the board's run ids and timestamps.

`review_key` names the work a Verify round was asked to do, so two rounds are equivalent exactly when their keys match;
`decide_round` decides from the recorded rounds and the board whether a request starts a round, returns the active one or
is refused.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Optional

from ..foundation.ports import RepoIdentity
from ..foundation.validators import full_sha_or_none
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES, SPECIALIST_PHASE, normalize_card_phase

Card = Mapping[str, Any]
PRIOR_SOURCES_LABEL = "- Prior finding sources:"
_SOURCE_RE = re.compile(r"`([td]_[A-Za-z0-9_]+#[1-9][0-9]*)`=(?:`([0-9]+)`|none)@(?:`([0-9a-f]+)`|none)")


def _num_or_zero(value: Any) -> float:
    return float(value) if type(value) in (int, float) and value == value else 0.0


def card_age_key(card: Card) -> tuple[float, float]:
    """Kanban creation order: ``created_at``, then the board's insertion order (``seq``, the ``tasks`` rowid every
    Factonio board read selects) for a same-second tie; a card without ``seq`` sorts after those with one."""
    seq = card.get("seq")
    return (_num_or_zero(card.get("created_at")), float(seq) if type(seq) is int else math.inf)


def board_order(cards: Sequence[Card]) -> list[dict[str, Any]]:
    """``cards`` oldest first, each re-stamped ``seq`` with its position: by `card_age_key` when every card carries
    its rowid, else by ``created_at`` keeping the input (board read) order for ties. The one Card-age ordering."""
    exact = all(type(c.get("seq")) is int for c in cards)
    ordered = sorted(enumerate(cards), key=lambda p: (card_age_key(p[1]) if exact
                                                       else (_num_or_zero(p[1].get("created_at")), p[0])))
    return [{**card, "seq": position} for position, (_, card) in enumerate(ordered)]


def _chrono_key(card: Card) -> tuple[float, float, str]:
    return (*card_age_key(card), str(card.get("id")))


def _is_build(card: Card) -> bool:
    try:
        return normalize_card_phase(card.get("phase")) == "build"
    except ValueError:
        return False


def _round_index(card: Card, round_of: Mapping[str, int], builds: Sequence[Card]) -> int:
    linked = [round_of[str(p)] for p in card.get("parents") or () if str(p) in round_of]
    if linked:
        return max(linked)
    index = 0
    for j, build in enumerate(builds):
        if card_age_key(build) <= card_age_key(card):
            index = j
    return index


def unit_rounds(cards: Sequence[Card]) -> list[list[Card]]:
    """A unit's rounds oldest first (desktop `computeUnitRounds`): each Build card then the verify cards linked to
    it (else created after it), in `card_age_key` order; a unit without a Build is one round of all its cards."""
    ordered = sorted(cards, key=_chrono_key)
    builds = [c for c in ordered if _is_build(c)]
    if not builds:
        return [ordered] if ordered else []
    round_of = {str(c.get("id")): i for i, c in enumerate(builds)}
    rounds: list[list[Card]] = [[b] for b in builds]
    for card in ordered:
        if not _is_build(card):
            rounds[_round_index(card, round_of, builds)].append(card)
    return rounds


def round_lanes(reports: Sequence[Mapping[str, Any]], round_no: Optional[int]
                ) -> list[tuple[Mapping[str, Any], frozenset[str]]]:
    """Each of ``round_no``'s completed Verdict ``reports`` (Card order) with the lanes it governs there: those whose
    newest report is it or shares its panel. A panel spans lanes, so a report may govern another lane but no longer
    its own."""
    own = [(r, r["panel_id"] or r["card_id"]) for r in reports if r["round"] == round_no]
    newest = {r["lane"]: panel for r, panel in own}
    return [(r, frozenset(lane for lane, governing in newest.items() if governing == panel)) for r, panel in own]


def _instant(value: Any) -> Any:
    """A board run id or timestamp (an int or finite float); anything else is unknown (``None``)."""
    return value if type(value) is int or (type(value) is float and math.isfinite(value)) else None


def run_seen(selected: Mapping[str, Any], others: Sequence[Mapping[str, Any]], reader: Mapping[str, Any],
             govern: Callable[[Sequence[Mapping[str, Any]]], Optional[Mapping[str, Any]]]
             ) -> tuple[str, Optional[Mapping[str, Any]]]:
    """Which recorded run of a Card a later Card ``reader`` (its ``created_at`` and its own run's ``id``) read when it
    was created, from the board's run ids and timestamps alone: ``("bound", None)``, the ``selected`` run (in force
    now), when there is no ``other`` run or ``selected`` ended before ``reader`` was created; ``("earlier", run)``
    when ``reader``'s run started first or ``reader`` was created before ``selected`` ended, with the run ``govern``
    (the Card's live run selection) picks from the ``others`` that ended before ``reader`` was created (without their
    timestamps: the only one that started before ``reader``'s run; ``None``: unknown, also when any of ``others``
    has a missing or tied end, or without timestamps no usable id); else ``("unknown", None)`` (missing or tied
    timestamps). A Card stamped at its read never gets here (`stamped_run_seen`)."""
    if not others:
        return "bound", None
    made, own, sel = _instant(reader.get("created_at")), _instant(reader.get("id")), _instant(selected.get("id"))
    if own is None or sel is None or own >= sel:
        end = _instant(selected.get("ended_at"))
        if made is None or end is None or end == made:
            return "unknown", None
        if end < made:
            return "bound", None
    ends = [_instant(r.get("ended_at")) for r in others]
    if made is not None and any(at is not None for at in ends):
        seen = [r for r, at in zip(others, ends, strict=True) if at is not None and at < made]
        return "earlier", None if not seen or any(at is None or at == made for at in ends) else govern(seen)
    if any(_instant(r.get("id")) is None for r in others):  # a run that cannot be ordered: which one is unknown
        return "earlier", None
    seen = [r for r in others if own is not None and r["id"] < own]
    return "earlier", govern(seen) if len(seen) == 1 else None


def prior_sources_stamp(sources: Mapping[str, tuple[Any, Any]]) -> str:
    """The Card header line binding each prior finding id it lists to ``(run id, head)`` of the source run its text
    was read from, in the same read (``none``: a run id that is not digits, a head that is not lowercase hex; a head
    binds only when it equals that run's validated full head, `stamped_run_seen`)."""
    def token(value: Any, pattern: str) -> str:
        return f"`{value}`" if isinstance(value, str) and re.fullmatch(pattern, value) else "none"
    tokens = " ".join(f"`{fid}`={token(run, '[0-9]+')}@{token(head, '[0-9a-f]+')}"
                      for fid, (run, head) in sources.items())
    return f"{PRIOR_SOURCES_LABEL} {tokens or 'none'}\n"


def parse_prior_sources(header: str) -> Optional[dict[str, tuple[Optional[str], Optional[str]]]]:
    """``{id: (run id, head)}`` from the one `PRIOR_SOURCES_LABEL` line of a Card ``header`` (``{}`` for ``none``);
    ``None`` without one (a Card created before it). A repeated or malformed line or id raises ``ValueError``."""
    lines = [line.strip() for line in header.splitlines() if line.strip().startswith(PRIOR_SOURCES_LABEL)]
    if not lines:
        return None
    rest = lines[0][len(PRIOR_SOURCES_LABEL):].strip()
    found = list(_SOURCE_RE.finditer(rest))
    if len(lines) > 1 or len({m[1] for m in found}) != len(found) \
            or (rest != "none" and (not found or " ".join(m[0] for m in found) != rest)):
        raise ValueError("the Card's Prior finding sources stamp is malformed")
    return {m[1]: (m[2], m[3]) for m in found}


def stamped_run_seen(selected: Mapping[str, Any], others: Sequence[Mapping[str, Any]],
                     stamped: Optional[tuple[Optional[str], Optional[str]]],
                     head_of: Callable[[Mapping[str, Any]], Optional[str]]) -> tuple[str, Optional[Mapping[str, Any]]]:
    """Which recorded run of a Card a later Card read, by the ``(run id, head)`` its header ``stamped`` for the finding:
    ``("bound", None)`` when that names ``selected`` at its head (`head_of`), ``("earlier", run)`` one of ``others`` at
    its head, else ``("unknown", None)`` (no, malformed or mismatched stamp: never the timestamps' guess)."""
    run_id, head = stamped or (None, None)
    for relation, run in (("bound", selected), *(("earlier", r) for r in others)):
        if run_id is not None and str(run.get("id")) == run_id and head_of(run) == head:
            return relation, None if relation == "bound" else run
    return "unknown", None


REVIEW_KEY_VERSION = 1


@dataclass(frozen=True)
class ReviewTarget:
    """What a Verify round reviews: a numbered ``change`` or a local ``branch``, never both. ``base_commit`` is the
    live tip of a change's base branch on its forge, or the base Mechanical Verification checked for a local branch
    (``None``: unresolved, which never equals a known commit). ``review_base`` is the commit a local branch's reviewers
    diff against, or the base of a change's diff where its forge stores one (else ``None``)."""

    repository: RepoIdentity
    workstream: str
    unit: Optional[str]
    parent: Optional[str]
    change: Optional[int]
    branch: Optional[str]
    base_branch: Optional[str]
    base_commit: Optional[str]
    review_base: Optional[str]
    head_sha: Optional[str]


@dataclass(frozen=True)
class ReviewModel:
    provider: Optional[str]
    model: Optional[str]
    reasoning_effort: Optional[str]


@dataclass(frozen=True)
class ReviewLane:
    """A standard round's Code Check and Behavior Check (``None``: earned Code-only). A Panel has one lane per Card,
    the other role ``None``, so it never equals the Code and Behavior Check pairs recorded before."""

    code: Optional[ReviewModel]
    behavior: Optional[ReviewModel]


@dataclass(frozen=True)
class ReviewSpecialist:
    id: str
    role: str
    brief_sha256: str
    model: ReviewModel


@dataclass(frozen=True)
class ReviewPolicy:
    """How a Verify round reviews, as resolved: never a raw override or where a value was configured."""

    rigor: str
    ci_policy: Optional[str]
    has_ui: Optional[bool]
    diff_mode: str
    exploratory_checks: bool
    lanes: tuple[ReviewLane, ...]  # in Panel order (Code Checks, then Behavior); a repeated member counts
    specialists: tuple[ReviewSpecialist, ...]


def review_key(target: ReviewTarget, policy: ReviewPolicy) -> Optional[str]:
    """The opaque key of the review ``target`` and ``policy`` describe: equal for equivalent requests, different when
    any field differs (the order of independent specialists does not count). ``None`` without a full head commit: an
    unpinned request is never equivalent to another. It identifies work, never a Verdict or a permission."""
    head = full_sha_or_none(target.head_sha)
    if head is None:
        return None
    payload = {"v": REVIEW_KEY_VERSION, "target": {**asdict(target), "head_sha": head},
               "policy": {**asdict(policy), "specialists": sorted(map(asdict, policy.specialists), key=lambda s: s["id"])}}
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return f"rk{REVIEW_KEY_VERSION}_{hashlib.sha256(text.encode('utf-8')).hexdigest()}"


@dataclass(frozen=True)
class RoundRecord:
    """One ``spawn_verify`` row; ``card_ids``: every Card its roster names (`verification.pause.round_lane_ids`)."""

    decision_id: str
    repo_slug: str
    superseded: bool
    evidence: Mapping[str, Any]
    card_ids: tuple[str, ...]


@dataclass(frozen=True)
class RoundCard:
    """One Verify Card on the board: its status and what its header stamps bind (``None``: not stamped)."""

    id: str
    status: str
    phase: str
    repo: Optional[str]
    unit: Optional[str]
    change: Optional[int]
    branch: Optional[str]
    base_branch: Optional[str]
    head_sha: Optional[str]
    panel_id: Optional[str]
    reviewer: Optional[str]

    @property
    def live(self) -> bool:
        return self.status not in INACTIVE_CARD_STATUSES


@dataclass(frozen=True)
class RoundDecision:
    """``reuse``: the active equivalent round to return; ``refusal``: why neither it nor a new round is safe; neither:
    create a round."""

    reuse: Optional[RoundRecord] = None
    refusal: Optional[str] = None


def _on_target(card: RoundCard, target: ReviewTarget) -> bool:
    """Whether ``card`` reviews ``target`` at its head, as far as its stamps tell (an absent one rules nothing out)."""
    return ((card.unit, card.change, card.branch) == (target.unit, target.change, target.branch)
            and (card.repo is None or card.repo.lower() == target.repository.path.lower())
            and (card.base_branch is None or card.base_branch == target.base_branch)
            and card.head_sha in (None, full_sha_or_none(target.head_sha)))


def _may_be_equivalent(card: RoundCard, target: ReviewTarget, policy: ReviewPolicy) -> bool:
    """Whether a Card of no keyed round could belong to an equivalent one: its target, and for a built-in lane its
    Rigor, do not rule it out."""
    rigor = policy.rigor if card.phase == SPECIALIST_PHASE else "standard" if card.panel_id is None else "high"
    return _on_target(card, target) and rigor == policy.rigor


def _mappings(value: Any) -> Optional[list[Mapping[str, Any]]]:
    return value if isinstance(value, list) and all(isinstance(v, Mapping) for v in value) else None


# (Card id, phase, panel id, specialist reviewer id) of one Card a round started.
_Started = tuple[Any, str, Optional[str], Optional[str]]


def _on_other_revision(evidence: Mapping[str, Any], policy_revision: Optional[str]) -> bool:
    """Whether the round's roster records another required policy revision (one it does not record is no answer)."""
    roster = evidence.get("specialists")
    return isinstance(roster, Mapping) and roster.get("policy_revision", policy_revision) != policy_revision


def _same_subject(record: RoundRecord, target: ReviewTarget) -> bool:
    """Whether the round reviewed ``target``'s Unit of its Change or branch, at any head, base or policy."""
    evidence = record.evidence
    return (record.repo_slug, evidence.get("unit"), evidence.get("pr_number"), evidence.get("branch")) \
        == (target.repository.slug, target.unit, target.change, target.branch)


def _started_cards(evidence: Mapping[str, Any], policy: ReviewPolicy) -> Optional[list[_Started]]:
    """Every Card the recorded round started, in roster order: both lanes of each Panel position (or the one pair), the
    Behavior Check unless it was earned away, and each specialist except one recorded as not started (no Card, a
    ``start_error``). ``None`` when the roster does not have the lanes and reviewers ``policy`` asks for."""
    high = policy.rigor == "high"
    lanes, roster = _mappings(evidence.get("panel_lanes")) if high else [evidence], evidence.get("specialists")
    reviewers = [] if roster is None else _mappings(roster.get("reviewers")) if isinstance(roster, Mapping) else None
    if lanes is None or reviewers is None or len(lanes) != len(policy.lanes) \
            or sorted(str(r.get("id")) for r in reviewers) != sorted(s.id for s in policy.specialists):
        return None
    panel = str(evidence.get("panel_id")) if high else None
    started: list[_Started] = []
    for lane, wanted in zip(lanes, policy.lanes, strict=True):
        code = lane.get("verify_code_task_id")
        behavior = lane.get("verify_behavior_task_id")
        if wanted.code is not None or code is not None:
            started.append((code, "verify-code", panel, None))
        if wanted.behavior is not None or behavior is not None:
            started.append((behavior, "verify-behavior", panel, None))
    return started + [(r.get("card_id"), SPECIALIST_PHASE, None, str(r["id"])) for r in reviewers
                      if r.get("card_id") is not None or not r.get("start_error")]


def _roster_problem(evidence: Mapping[str, Any], target: ReviewTarget, policy: ReviewPolicy,
                    policy_revision: Optional[str], cards: Mapping[str, RoundCard]) -> Optional[str]:
    """Why the recorded round's roster cannot be returned whole, ``None`` when it records ``policy_revision`` and every
    Card it started is on the board with the round's own stamps, active or done."""
    started = _started_cards(evidence, policy)
    if started is None or (evidence.get("specialists") or {}).get("policy_revision") != policy_revision \
            or len({str(s[0]) for s in started}) != len(started):
        return "its recorded roster is malformed"
    for card_id, phase, panel, reviewer in started:
        card = cards.get(str(card_id))
        if card is None:
            return f"its {phase} Card {card_id or '(none recorded)'} is not on the board"
        if not card.live and card.status != "done":
            return f"its {phase} Card {card.id} is {card.status}"
        if (card.phase, card.panel_id, card.reviewer) != (phase, panel, reviewer) or card.head_sha is None \
                or not _on_target(card, target):
            return f"Card {card.id} is not the {phase} Card the round recorded"
    return None


_SETTLE = "let its active Cards finish or archive them, then run Verify again"


def decide_round(target: ReviewTarget, policy: ReviewPolicy, policy_revision: Optional[str],
                 rounds: Sequence[RoundRecord], cards: Mapping[str, RoundCard]) -> RoundDecision:
    """What a request for ``target`` under ``policy`` and the required specialist ``policy_revision`` does, from every
    recorded round of its Workstream (append order) and one board snapshot of its Verify Cards. The one active round
    with the same `review_key` and revision is returned whole; with none active a new one starts. A round on another
    revision is other work: the Merge Gate calls it stale. It refuses instead of guessing when an equivalent round is
    active but its roster is not whole, when two are, when a newer round of the same Unit and target decides the Merge
    Gate instead, when the newest recorded none of whose Cards is on the board (its creation may not have committed),
    or when a live Card on the same target belongs to no keyed round (recorded before keys, or its receipt is lost). A
    superseded round is never returned. An unpinned request always starts a round."""
    key = review_key(target, policy)
    if key is None:
        return RoundDecision()
    settled = {i for r in rounds if r.superseded or str(r.evidence.get("review_key")).startswith(f"rk{REVIEW_KEY_VERSION}_")
               for i in r.card_ids}
    unknown = sorted(c.id for c in cards.values() if c.live and c.id not in settled and _may_be_equivalent(c, target, policy))
    if unknown:
        return RoundDecision(refusal=f"active Verify Card {', '.join(unknown)} on the same target belongs to no round "
                                     f"that records what it reviews; {_SETTLE}")
    recorded = [r for r in rounds if not r.superseded]
    same = [r for r in recorded if r.evidence.get("review_key") == key and not _on_other_revision(r.evidence, policy_revision)]
    if same and not any(i in cards for i in same[-1].card_ids):
        return RoundDecision(refusal=f"round {same[-1].decision_id} is recorded for this request but none of its Cards is "
                                     "on the board; verify a new head, or have the owner pause and resume the "
                                     "Workstream to start a replacement round")
    active = [r for r in same if any(i in cards and cards[i].live for i in r.card_ids)]
    if len(active) > 1:
        return RoundDecision(refusal=f"rounds {', '.join(r.decision_id for r in active)} are both active for this "
                                     f"request; {_SETTLE}")
    if not active:
        return RoundDecision()
    found = active[0]
    problem = _roster_problem(found.evidence, target, policy, policy_revision, cards)
    if problem is None:
        newest = [r for r in recorded if r is found or _same_subject(r, target)][-1]
        if newest is found:
            return RoundDecision(reuse=found)
        problem = f"the newer round {newest.decision_id} decides the Merge Gate for this target"
    return RoundDecision(refusal=f"round {found.decision_id} is active for this request but {problem}; {_SETTLE}")
