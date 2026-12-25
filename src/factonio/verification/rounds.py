"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it,
and the ledger reads which recorded run of a Card a later Card saw: `stamped_run_seen` from the source run and head the
later Card's header recorded when its prior findings were read (`prior_sources_stamp`), else (a Card created before
that stamp) `run_seen` from the board's run ids and timestamps.

`review_key` names the work a Verify round was asked to do, so two rounds are equivalent exactly when their keys match;
`decide_round` decides from the recorded rounds and the board whether a request starts a round, returns the active one or
is refused. `resolve_subject` names the one Unit a landing is for and `governing_round` picks the round that decides for
it: Verify reuse and the Merge Gate share that selection, so both answer from the same round. `effective_roster` folds
the accepted reruns of one round into the attempt of each specialist reviewer that counts in it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, NamedTuple, Optional

from ..foundation.ports import RepoIdentity
from ..foundation.validators import full_sha_or_none, validate_full_sha
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES, SPECIALIST_PHASE, normalize_card_phase, parse_iso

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
    diff against, or the base of a change's diff where its forge stores one (else ``None``). ``binding_revision``: the
    integration binding decision governing the round (``None``: never bound, and then no part of the key)."""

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
    binding_revision: Optional[str] = None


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
    facts = {k: v for k, v in asdict(target).items() if k != "binding_revision" or v is not None}
    payload = {"v": REVIEW_KEY_VERSION, "target": {**facts, "head_sha": head},
               "policy": {**asdict(policy), "specialists": sorted(map(asdict, policy.specialists), key=lambda s: s["id"])}}
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return f"rk{REVIEW_KEY_VERSION}_{hashlib.sha256(text.encode('utf-8')).hexdigest()}"


@dataclass(frozen=True)
class RoundRecord:
    """One ``spawn_verify`` row, its ``repo_slug`` canonical; ``card_ids``: every Card its roster names
    (`verification.pause.round_lane_ids`), ``parent``: its Build Card, ``linked_change``: the Change an exact
    publication link proves this local branch round became."""

    decision_id: str
    repo_slug: str
    superseded: bool
    evidence: Mapping[str, Any]
    card_ids: tuple[str, ...]
    workstream: str
    parent: Optional[str] = None
    linked_change: Optional[int] = None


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


@dataclass(frozen=True)
class RoundTarget:
    """A numbered ``change`` or a local ``branch`` of one Repository, at any head."""

    repo_slug: str
    change: Optional[int]
    branch: Optional[str]


@dataclass(frozen=True)
class RoundSubject:
    """What a round governs: one Unit (``None``: a round recorded without one, never any Unit) of one Workstream on
    one target."""

    target: RoundTarget
    workstream: str
    unit: Optional[str]


@dataclass(frozen=True)
class GoverningRound:
    """``record``: the round that decides for a subject (``None``: it has none); ``refusal``: why that is unknown."""

    record: Optional[RoundRecord] = None
    refusal: Optional[str] = None


def _on_round_target(record: RoundRecord, target: RoundTarget) -> bool:
    change = record.evidence.get("pr_number") if record.linked_change is None else record.linked_change
    if record.repo_slug != target.repo_slug or change != target.change:
        return False
    return change is not None or record.evidence.get("branch") == target.branch


def _round_owner(record: RoundRecord) -> tuple[str, Optional[str]]:
    unit = record.evidence.get("unit")
    return record.workstream, unit if isinstance(unit, str) else None


def names_no_target(evidence: Mapping[str, Any]) -> bool:
    """Whether a round's evidence cannot say what it reviewed: undecodable (stored as ``{}`` or a bare ``value``) or a
    malformed Change number. Such a round may be of any target."""
    return not evidence or evidence.keys() == {"value"} or type(evidence.get("pr_number")) not in (int, float, type(None))


def _unidentified(record: RoundRecord, target: RoundTarget) -> bool:
    """Whether the round may be ``target``'s without saying so (`names_no_target`), or names a malformed Unit on it."""
    if names_no_target(record.evidence):
        return True
    return not isinstance(record.evidence.get("unit"), (str, type(None))) and _on_round_target(record, target)


def subject_rounds(rounds: Sequence[RoundRecord], subject: RoundSubject) -> list[RoundRecord]:
    """Every recorded round of ``subject`` (superseded too), in the append order of ``rounds``."""
    return [r for r in rounds if _on_round_target(r, subject.target)
            and _round_owner(r) == (subject.workstream, subject.unit)]


def governing_round(rounds: Sequence[RoundRecord], subject: RoundSubject) -> GoverningRound:
    """The last appended round of ``subject`` that is not superseded, whatever its head, base or policy: whether it
    applies is the caller's question, and no older round answers it instead. A later round of the same Workstream and
    Repository that cannot say what it reviewed may be the subject's, so it leaves the answer unknown."""
    mine = {r.decision_id for r in subject_rounds(rounds, subject)}
    for record in reversed(rounds):
        if record.superseded or (record.repo_slug, record.workstream) != (subject.target.repo_slug, subject.workstream):
            continue
        if _unidentified(record, subject.target):
            return GoverningRound(refusal=f"the recorded Verify round {record.decision_id} cannot be read, so the round "
                                          "that decides for this Unit is unknown; run Verify again")
        if record.decision_id in mine:
            return GoverningRound(record)
    return GoverningRound()


def round_reigns(rounds: Sequence[RoundRecord], target: RoundTarget, workstream: str) -> list[tuple[RoundRecord, int]]:
    """Every active round of ``workstream`` on ``target``, each the `governing_round` of its Unit until the later one at
    the position beside it took its place or left the answer unknown (``len(rounds)``: it still governs)."""
    governing: dict[_Owner, RoundRecord] = {}
    found: list[tuple[RoundRecord, int]] = []
    for at, record in enumerate(rounds):
        if record.superseded or (record.repo_slug, record.workstream) != (target.repo_slug, workstream):
            continue
        if _unidentified(record, target):
            found += [(r, at) for r in governing.values()]
            governing.clear()
        elif _on_round_target(record, target):
            owner = _round_owner(record)
            if owner in governing:
                found.append((governing[owner], at))
            governing[owner] = record
    return found + [(r, len(rounds)) for r in governing.values()]


@dataclass(frozen=True)
class SubjectCard:
    """One Code Check or Behavior Check on the board: its Workstream (``""``: none), the Unit its header stamps and
    whether it reviews the landing's target."""

    id: str
    workstream: str
    unit: Optional[str]
    on_target: bool


@dataclass(frozen=True)
class SubjectClaim:
    """What a caller said its landing is for. A Card or Panel names a Unit, never which of its rounds decides; ``unit``
    is a stamped Unit named outright (a status read of its Workstream; no landing passes it)."""

    workstream: Optional[str] = None
    card_id: Optional[str] = None
    panel_id: Optional[str] = None
    unit: Optional[str] = None


@dataclass(frozen=True)
class SubjectDecision:
    """The one ``subject`` of a landing; ``refusal``: why the claim does not name it (``subject`` is then the only
    reviewed one, or ``None``); neither: the target was never reviewed."""

    subject: Optional[RoundSubject] = None
    refusal: Optional[str] = None


_Owner = tuple[str, Optional[str]]  # (Workstream, Unit)


def _reviewed_owners(target: RoundTarget, rounds: Sequence[RoundRecord], cards: Sequence[SubjectCard]) -> list[_Owner]:
    """Every Unit with an active round on ``target`` or a Card there no active round names. A Card that names no Unit
    counts only when nothing else in its Workstream could own it."""
    on = [r for r in rounds if _on_round_target(r, target)]
    owners = dict.fromkeys(_round_owner(r) for r in on if not r.superseded)
    rostered = {i for r in on if not r.superseded for i in r.card_ids}
    retired = {i: _round_owner(r) for r in on if r.superseded for i in r.card_ids}
    loose = [retired.get(c.id, (c.workstream, c.unit)) for c in cards if c.on_target and c.id not in rostered]
    owners.update(dict.fromkeys(o for o in loose if o[1] is not None))
    for workstream, unit in loose:
        if unit is None and not any(workstream in ("", o[0]) for o in owners):
            owners[workstream, None] = None
    return list(owners)


def _claimed_owner(target: RoundTarget, claim: SubjectClaim, rounds: Sequence[RoundRecord],
                   cards: Sequence[SubjectCard]) -> tuple[Optional[_Owner], Optional[str]]:
    """``(owner, refusal)`` of the claim's Card or Panel; neither when it names no review (Decision Trail metadata)."""
    named = claim.card_id or claim.panel_id
    if named is None:
        return None, None
    naming = [r for r in rounds if named in r.card_ids or r.evidence.get("panel_id") == named]
    card = next((c for c in cards if c.id == named), None)
    built = [] if naming or card is not None else [r for r in rounds if r.parent == named]
    owners = {_round_owner(r) for r in naming or built if _on_round_target(r, target)}
    if not naming and card is not None and card.on_target:
        owners = {(card.workstream, card.unit)}
    if len(owners) == 1:
        return owners.pop(), None
    if not naming and card is None and (owners or not built):
        return None, None
    why = "names several Units" if owners else "belongs to a review of another target"
    return None, f"Card or Panel {named} {why}, so it cannot name the Unit to land"


def _owner_label(owner: _Owner) -> str:
    return f"{owner[0] or '(no Workstream)'}/{owner[1] or '(no Unit)'}"


def resolve_subject(target: RoundTarget, claim: SubjectClaim, rounds: Sequence[RoundRecord],
                    cards: Sequence[SubjectCard]) -> SubjectDecision:
    """Which Unit a landing of ``target`` is for, proven by the recorded rounds and Cards of its Repository: the one
    the claim's Card names, else the only one reviewed (in the claim's Workstream). Never a guess between several."""
    owner, refusal = _claimed_owner(target, claim, rounds, cards)
    if refusal is not None:
        return SubjectDecision(refusal=refusal)
    owners = _reviewed_owners(target, rounds, cards)
    if owner is not None and owner not in owners:  # e.g. an unstamped old Card beside another Unit's rounds
        return SubjectDecision(refusal=f"Card or Panel {claim.card_id or claim.panel_id} does not prove which Unit it "
                                       "reviewed; pass a Verify Card of the Unit to land")
    if owner is not None:
        if claim.workstream not in (None, owner[0]):
            return SubjectDecision(refusal=f"Card or Panel {claim.card_id or claim.panel_id} belongs to "
                                           f"{_owner_label(owner)}, not to Workstream {claim.workstream}")
        return SubjectDecision(RoundSubject(target, *owner))
    own = [o for o in owners if (claim.workstream is None or o[0] in ("", claim.workstream))
           and claim.unit in (None, o[1])]
    if len(own) == 1:
        return SubjectDecision(RoundSubject(target, *own[0]))
    listed = ", ".join(sorted(map(_owner_label, own or owners)))
    if own:
        return SubjectDecision(refusal=f"the Unit to land cannot be determined: {listed} each reviewed this target; pass "
                                       "its Workstream and the Card id of one of its Verify Cards")
    if not owners:
        return SubjectDecision()
    return SubjectDecision(RoundSubject(target, *owners[0]) if len(owners) == 1 else None,
                           f"{'' if claim.unit is None else f'Unit {claim.unit} of '}Workstream {claim.workstream} has no "
                           f"Verification of this target; {listed} reviewed it")


def foreign_card_ids(subject: RoundSubject, rounds: Sequence[RoundRecord],
                     cards: Sequence[SubjectCard]) -> frozenset[str]:
    """The Cards on the subject's target proven to be another Unit's: by their Workstream, their Unit stamp or, without
    a stamp, a round that names them. A Card nothing identifies is not foreign, nor is one the subject's rounds name."""
    own = {i for r in subject_rounds(rounds, subject) for i in r.card_ids}
    rostered = {(i, r.workstream) for r in rounds if _on_round_target(r, subject.target) for i in r.card_ids}

    def foreign(card: SubjectCard) -> bool:
        if card.workstream not in ("", subject.workstream):
            return True
        if card.unit is not None:
            return card.unit != subject.unit
        return any(i == card.id and card.workstream in ("", ws) for i, ws in rostered)

    return frozenset(c.id for c in cards if c.on_target and c.id not in own and foreign(c))


def mixed_roster(record: RoundRecord, cards: Sequence[SubjectCard]) -> Optional[str]:
    """Why the round's roster is not one review: a Card on the board that it names belongs to another Workstream or
    Unit, or (a Panel) reviews another target. ``None`` when every one it names there is its own."""
    workstream, unit = _round_owner(record)
    for card in cards:
        if card.id not in record.card_ids:
            continue
        if workstream and card.workstream not in ("", workstream) or card.unit not in (None, unit) \
                or record.evidence.get("panel_id") and not card.on_target:
            return (f"Verify round {record.decision_id} of {_owner_label((workstream, unit))} names Card {card.id}, which "
                    "belongs to another review; run Verify again")
    return None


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
        governing = governing_round(rounds, RoundSubject(
            RoundTarget(target.repository.slug, target.change, target.branch), target.workstream, target.unit))
        if governing.record is found:
            return RoundDecision(reuse=found)
        problem = governing.refusal or (f"the newer round {governing.record.decision_id} decides the Merge Gate for this "
                                        "target" if governing.record else "its own target is not the requested one")
    return RoundDecision(refusal=f"round {found.decision_id} is active for this request but {problem}; {_SETTLE}")


# --- Specialist attempts inside one recorded round ---------------------------------------------------------------------
# The roster is Attempt 1 of every reviewer; each reserved ``rerun_specialist`` row (`build_rerun_evidence` is its strict
# shape) adds one successor, folded in append order per round and reviewer (`effective_roster`), never by Verdict, title,
# completion time or run count. The newest accepted attempt controls whatever became of its Card. A record that breaks
# the chain breaks its reviewer (``attempts_error``), or the round when it names no reviewer: it is never skipped.

RERUN_SCHEMA_VERSION = 1
RERUN_RESULT = "admitted"
RERUN_ACTORS = ("cli", "human", "orchestrator")
MAX_RERUN_WHY_CHARS = 4000
RERUN_CHARGE = 1  # Unit Retries one admission spends
PINS_SCHEMA_VERSION = 1
RESULT_SCHEMA_VERSION = 1
# A settled attempt may be replaced; a ``pending`` one is waited for and a ``stale`` round needs a full Verify.
RERUNNABLE_STATES = frozenset({"pass", "reject", "inconclusive", "crashed", "malformed", "not_started", "missing"})
UNREADABLE_RERUN = "a recorded specialist rerun cannot be read"

Row = Mapping[str, Any]
Attempt = dict[str, Any]  # {attempt, card_id, ts, actor, why, decision_id}


def _canonical(value: Any) -> str:
    """JSON text, so ``True``, ``1`` and ``1.0`` never compare equal."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _object(value: Any) -> Row:
    return value if isinstance(value, Mapping) else {}


# --- What a round recorded of its own inputs ---------------------------------------------------------------------------


def review_pins(*, base_commit: Optional[str], diff_base_sha: Optional[str], inputs: Mapping[str, Optional[str]]
                ) -> dict[str, Any]:
    """The additive ``spawn_verify`` evidence ``review_pins``: the base commits the round was compared at (``None``:
    unresolved, or a forge that derives the diff from the two commits) and the SHA-256 of each review input."""
    return {"schema_version": PINS_SCHEMA_VERSION, "base_commit": base_commit, "diff_base_sha": diff_base_sha,
            "inputs": dict(inputs)}


def recorded_pins(evidence: Row) -> dict[str, Optional[str]]:
    """``{base_commit, diff_base_sha, mechanical_verify_decision_id}`` as the round recorded them; ``None`` for one it
    did not record (every round before `review_pins`), never inferred."""
    pins = _object(evidence.get("review_pins"))
    known = pins if type(pins.get("schema_version")) is int and pins["schema_version"] == PINS_SCHEMA_VERSION else {}
    receipt = evidence.get("mechanical_verify_decision_id")
    return {"base_commit": full_sha_or_none(known.get("base_commit")),
            "diff_base_sha": full_sha_or_none(known.get("diff_base_sha")),
            "mechanical_verify_decision_id": receipt if isinstance(receipt, str) and receipt else None}


def compared_pins(round_: Optional[Row], *, head_sha: Optional[str], base_branch: Optional[str],
                  policy_revision: Optional[str]) -> Optional[dict[str, dict[str, Any]]]:
    """``{pin: {recorded, current, status}}`` of a served round (``None``: no round) against what an offline read knows
    now: ``match``, ``differs``, or ``unknown`` when either side is not known. The current diff base never is; no
    required policy revision (``None``) is a known answer."""
    if round_ is None:
        return None
    head = round_.get("head_sha")
    pins = {"head_sha": (head.lower() if isinstance(head, str) else None, head_sha and head_sha.lower()),
            "base_branch": (round_.get("base_branch"), base_branch),
            "diff_base_sha": (round_.get("diff_base_sha"), None),
            "policy_revision": (round_.get("policy_revision"), policy_revision)}
    return {pin: {"recorded": recorded, "current": current,
                  "status": "unknown" if pin != "policy_revision" and not (recorded and current)
                  else "match" if recorded == current else "differs"} for pin, (recorded, current) in pins.items()}


def round_binding(row: Row, roster: Row, repo: str) -> dict[str, Any]:
    """What a rerun of ``row``'s round must name exactly: its identity, subject, Build, target and pins."""
    ev = _object(row.get("evidence"))
    change = ev.get("pr_number")
    return {"repo": repo.lower(), "round_id": str(row.get("id")), "workstream": str(row.get("workstream") or ""),
            "unit": ev.get("unit"), "parent": str(row.get("card_id") or "") or None,
            "target": {"branch": ev.get("branch")} if change is None else {"pr_number": change},
            "head_sha": str(ev.get("head_sha") or "").lower(), "base_branch": roster.get("base_branch"),
            "policy_revision": roster.get("policy_revision"), **recorded_pins(ev)}


# --- The ``rerun_specialist`` record -----------------------------------------------------------------------------------


def _ordinal(value: Any, field: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{field} must be a non-blank string without surrounding whitespace")
    return value


def _change_id(value: Any, target: Row) -> int | str:
    """The Change or branch the rerun was asked through: the round's own target, or the Change its branch became."""
    if value == target.get("branch") and isinstance(value, str) and value:
        return value
    if type(value) is int and value > 0 and target.get("pr_number", value) == value:
        return value
    raise ValueError("change_id must name the round's own target or the Change its branch became")


def build_rerun_evidence(*, binding: Row, reviewer: Row, change_id: Any, prior_attempt: Any, prior_card_id: Any,
                         card_id: Any, budget_epoch: Any = None, budget: Any = None) -> dict[str, Any]:
    """The ``rerun_specialist`` evidence object; ``ValueError`` on any wrong type (never coerced). ``binding`` is
    `round_binding`, ``reviewer`` its roster row, ``prior_card_id`` ``None`` only for a reviewer that never started,
    ``budget_epoch`` the owner decision that granted the current allowance (``None``: the first one), ``budget`` the
    Unit's ``{retries, max_retries}`` once this one is spent, so a replay repeats the original receipt."""
    prior = _ordinal(prior_attempt, "prior_attempt")
    before = None if prior_card_id is None else _text(prior_card_id, "prior_card_id")
    after = _text(card_id, "card_id")
    if before is None and prior != 1:
        raise ValueError("only Attempt 1 may have no Card")
    if after == before:
        raise ValueError("a rerun needs a Card of its own")
    validate_full_sha(binding.get("head_sha"), "head_sha")
    return {
        "schema_version": RERUN_SCHEMA_VERSION,
        "round": dict(binding),
        "change_id": _change_id(change_id, _object(binding.get("target"))),
        "reviewer": {k: _text(reviewer.get(k), f"reviewer.{k}") for k in ("id", "role", "brief_sha256")},
        "prior": {"attempt": prior, "card_id": before},
        "next": {"attempt": prior + 1, "card_id": after},
        "charge": RERUN_CHARGE,
        "budget_epoch": None if budget_epoch is None else _text(budget_epoch, "budget_epoch"),
        **({} if budget is None else {"budget": {k: _ordinal(_object(budget).get(k), f"budget.{k}")
                                                 for k in ("retries", "max_retries")}}),
    }


def _well_formed(evidence: Any) -> bool:
    """Whether stored evidence is exactly what `build_rerun_evidence` makes of its own fields."""
    ev = _object(evidence)
    prior, following = _object(ev.get("prior")), _object(ev.get("next"))
    try:
        built = build_rerun_evidence(
            binding=_object(ev.get("round")), reviewer=_object(ev.get("reviewer")), change_id=ev.get("change_id"),
            prior_attempt=prior.get("attempt"), prior_card_id=prior.get("card_id"), card_id=following.get("card_id"),
            budget_epoch=ev.get("budget_epoch"), budget=ev.get("budget"))
    except ValueError:
        return False
    return _canonical(built) == _canonical(evidence)


def rerun_round_id(record: Row) -> Optional[str]:
    """The round a record names, ``None`` when that cannot be read."""
    found = _object(_object(record.get("evidence")).get("round")).get("round_id")
    return found if isinstance(found, str) and found else None


def unplaced_rerun_seq(records: Iterable[Row], workstream: Optional[str]) -> int:
    """The place in the Trail of the newest record that may be of ``workstream`` and names no round (0: none). It may be of
    any round recorded before it, so which attempts of those count is unknown; a round after it is not affected."""
    return max((r["seq"] for r in records if rerun_round_id(r) is None and r.get("workstream") in (workstream, "", None)),
               default=0)


def is_advisory_rerun(record: Row) -> bool:
    """Whether a record plainly replaces an advisory reviewer, whose attempts never move a required clearance."""
    return _object(_object(record.get("evidence")).get("reviewer")).get("role") == "advisory"


def _accepted(record: Row) -> bool:
    """Whether the row itself stands: admitted by a rerun surface with a reason, and never superseded (nothing may
    withdraw an accepted attempt, so a superseded one is a contradiction)."""
    why = record.get("why")
    return record.get("result") == RERUN_RESULT and record.get("is_superseded") is False \
        and record.get("actor") in RERUN_ACTORS and isinstance(why, str) and bool(why.strip())


def replaced_card_ids(records: Iterable[Row]) -> frozenset[str]:
    """The Cards of every attempt a well-formed record replaced: history that no longer reports for its round."""
    return frozenset(card for r in records if _accepted(r) and _well_formed(r.get("evidence"))
                     and (card := r["evidence"]["prior"]["card_id"]) is not None)


def build_result_evidence(*, round_id: str, reviewer_id: str, attempt: Row, run_id: Any, outcome: Any, state: str,
                          reported: Row) -> dict[str, Any]:
    """The ``specialist_result`` evidence of one ended run of ``attempt``'s Card: audit linked to the request it answers
    (``request_id``: the round, or the rerun that made this attempt). ``reported`` is the completion of a valid result,
    else empty: a run without one is explicit, never a Verdict. No gate reads it."""
    return {"schema_version": RESULT_SCHEMA_VERSION, "round_id": round_id, "reviewer_id": reviewer_id,
            "attempt": attempt["attempt"], "request_id": attempt["decision_id"], "card_id": attempt["card_id"],
            "run_id": run_id, "outcome": outcome, "state": state,
            **{k: reported.get(k) for k in ("verdict", "reason", "head_sha")}, "findings": reported.get("findings") or []}


# --- The fold ----------------------------------------------------------------------------------------------------------


def _first_attempt(row: Row, reviewer: Row) -> Attempt:
    return {"attempt": 1, "card_id": reviewer.get("card_id"), "ts": row.get("ts"), "actor": row.get("actor"),
            "why": None, "decision_id": str(row.get("id"))}


def _follows(record: Row, binding: Row, reviewer: Row, attempts: Sequence[Attempt], used: set[Any]) -> bool:
    """Whether ``record`` is the one next attempt of ``reviewer`` after ``attempts`` on exactly this round."""
    ev, last = record.get("evidence"), attempts[-1]
    if not _accepted(record) or not _well_formed(ev):
        return False
    stored = _object(ev)
    return (_canonical(stored["round"]) == _canonical(binding)
            and stored["reviewer"] == {k: reviewer.get(k) for k in ("id", "role", "brief_sha256")}
            and stored["prior"] == {"attempt": last["attempt"], "card_id": last["card_id"]}
            and stored["next"]["card_id"] not in used
            and record.get("card_id") == stored["next"]["card_id"]
            and str(record.get("workstream") or "") == binding["workstream"])


def effective_roster(row: Row, roster: Row, records: Iterable[Row], *, repo: str) -> dict[str, Any]:
    """``roster`` (`config.specialists.parse_roster`) of the round ``row`` with every reviewer's ``attempts`` (oldest
    first), the controlling attempt's ``card_id`` and its ``attempts_error`` (``None``: an unbroken chain), from the
    ``records`` naming the round in append order. The round's own ``attempts_error`` is set when a record names no
    reviewer of the roster."""
    binding = round_binding(row, roster, repo)
    reviewers = {r["id"]: r for r in roster["reviewers"]}
    chains: dict[Any, list[Attempt]] = {rid: [_first_attempt(row, r)] for rid, r in reviewers.items()}
    errors: dict[Any, str] = {}
    used: set[Any] = {r.get("card_id") for r in reviewers.values()}
    error: Optional[str] = None
    for record in records:
        rid = _object(_object(record.get("evidence")).get("reviewer")).get("id")
        if not isinstance(rid, str) or rid not in chains:
            error = UNREADABLE_RERUN
        elif rid in errors:
            continue
        elif not _follows(record, binding, reviewers[rid], chains[rid], used):
            errors[rid] = f"the recorded rerun {record.get('id')} contradicts this reviewer's attempts"
        else:
            step = record["evidence"]["next"]
            used.add(step["card_id"])
            chains[rid].append({**step, **{k: record.get(k) for k in ("ts", "actor", "why")},
                                "decision_id": record.get("id")})
    return {**roster, "attempts_error": error, "reviewers": [
        {**r, "card_id": chains[rid][-1]["card_id"], "attempts": chains[rid], "attempts_error": errors.get(rid)}
        for rid, r in reviewers.items()]}


class ReplacedReviewer(NamedTuple):
    """One reviewer of one round after its accepted reruns: the Cards of its attempts, oldest first (``""``: the first
    never started), when the Trail admitted each (`_admitted_at`), and what each reviewed."""

    repo: str
    head_sha: str
    reviewer_id: str
    card_ids: tuple[str, ...]
    admitted_at: tuple[Optional[float], ...]


def _admitted_at(attempt: Row) -> Optional[float]:
    """The whole second the row that made ``attempt`` was recorded in, the precision of a Card's ``created_at``; ``None``
    when it is unreadable."""
    try:
        return parse_iso(attempt["ts"]).replace(microsecond=0).timestamp()
    except (AttributeError, ValueError):
        return None


def replaced_reviewers(rounds: Iterable[tuple[Row, Optional[Row]]], records: Sequence[Row]) -> list[ReplacedReviewer]:
    """Every reviewer an unbroken chain of the ``records`` (all of them, in append order) replaced in the ``rounds``:
    ``spawn_verify`` rows with their parsed rosters (``None``: malformed). A round holding a record that contradicts it or is
    of another Repository proves none, and neither does one whose Workstream has a record that names no round."""
    out: list[ReplacedReviewer] = []
    lost = {str(r.get("workstream") or "") for r in records if rerun_round_id(r) is None}
    for row, roster in rounds:
        mine = [r for r in records if rerun_round_id(r) == row["id"]]
        repos = {str(_object(r["evidence"]["round"]).get("repo")) for r in mine}
        if roster is None or len(repos) != 1 or lost & {str(row.get("workstream") or ""), ""} \
                or {r.get("repo_slug") for r in mine} != {row.get("repo_slug")}:
            continue
        repo = repos.pop()
        found = effective_roster(row, roster, mine, repo=repo)
        if found["attempts_error"] is None:
            head = str(_object(row.get("evidence")).get("head_sha") or "").lower()
            out += [ReplacedReviewer(repo, head, r["id"], tuple(str(a["card_id"] or "") for a in r["attempts"]),
                                     tuple(_admitted_at(a) for a in r["attempts"]))
                    for r in found["reviewers"] if r["attempts_error"] is None and len(r["attempts"]) > 1]
    return out


def pinned_roster(roster: Row, cards: Mapping[Any, Any]) -> dict[str, Any]:
    """An `effective_roster` as a landing recorded it: each reviewer's attempts end at the Card in ``cards`` (reviewer
    id -> Card id), so an attempt accepted after the landing's own evidence never replaces what it landed on."""
    def pin(reviewer: Row) -> dict[str, Any]:
        attempts = reviewer["attempts"]
        at = next((i for i, a in enumerate(attempts) if a["card_id"] == cards.get(reviewer["id"])), None) \
            if reviewer["id"] in cards else None
        if at is None:
            return dict(reviewer)
        return {**reviewer, "card_id": attempts[at]["card_id"], "attempts": attempts[:at + 1], "attempts_error": None}

    return {**roster, "reviewers": [pin(r) for r in roster["reviewers"]]}


def with_controlling_cards(evidence: Row, reviewers: Optional[Iterable[Row]]) -> dict[str, Any]:
    """``spawn_verify`` ``evidence`` whose roster names each reviewer's controlling Card (``reviewers``: ``{id,
    card_id}`` rows; ``None``: a malformed roster, unchanged), for readers of the round's current Cards."""
    roster = evidence.get("specialists")
    if reviewers is None or not isinstance(roster, Mapping):
        return dict(evidence)
    cards = {r["id"]: r["card_id"] for r in reviewers}
    return {**evidence, "specialists": {**roster, "reviewers": [
        {**r, **({"card_id": cards[r["id"]], "start_error": None} if cards.get(r["id"]) not in (None, r.get("card_id")) else {})}
        for r in roster["reviewers"]]}}


def controlling_evidence(row: Row, roster: Optional[Row], records: Sequence[Row], *, repo: str) -> Row:
    """The ``spawn_verify`` evidence of ``row`` naming each reviewer's controlling Card, from its parsed ``roster`` and the
    ``records`` naming the round. A reviewer whose attempts contradict each other has none: the round is never whole."""
    recorded = _object(row.get("evidence"))
    if not records or roster is None:
        return recorded
    found = effective_roster(row, roster, records, repo=repo)
    evidence = with_controlling_cards(recorded, found["reviewers"])
    broken = {r["id"] for r in found["reviewers"] if r["attempts_error"] or found["attempts_error"]}
    return {**evidence, "specialists": {**evidence["specialists"], "reviewers": [
        {**r, "card_id": None, "start_error": None} if r["id"] in broken else r for r in evidence["specialists"]["reviewers"]]}}


# --- What a signature covers, and what may be replaced -----------------------------------------------------------------


def required_attempts(reviewers: Iterable[Row]) -> Optional[list[dict[str, Any]]]:
    """The attempt of every required reviewer (``{id, attempt, card_id}``, by id) once any of them was replaced, else
    ``None``: a countersign from before the first required replacement has none and never covers a round that does.
    ``reviewers`` are decided rows (``controlling_attempt``); advisory ones never count."""
    required = [r for r in reviewers if r.get("role") == "required"]
    if all(len(r.get("attempts") or ()) < 2 for r in required):
        return None
    return sorted(({"id": r["id"], "attempt": r.get("controlling_attempt"), "card_id": r.get("card_id")}
                   for r in required), key=lambda a: str(a["id"]))


def review_generation(round_id: Any, reviewers: Iterable[Row]) -> Optional[str]:
    """The opaque name of the exact required attempts of one round an owner action was offered on (``None`` before any
    required replacement): any later one gives another name, even with the same Verdicts."""
    attempts = required_attempts(reviewers)
    return None if attempts is None else \
        f"sg1_{hashlib.sha256(_canonical([str(round_id), attempts]).encode('utf-8')).hexdigest()[:32]}"


def rerun_refusal(reviewer: Optional[Row], *, state: str, expected_attempt: Any, card_status: Any = None) -> Optional[str]:
    """Why the recorded evidence admits no replacement of ``reviewer`` (its decided row; ``None``: not on the roster)
    in ``state``, else ``None``; ``card_status`` is its controlling Card's. Live pins, pause and budget are the caller's
    to check."""
    if reviewer is None or not reviewer.get("attempts"):
        return "the reviewer is not on the roster of this Verify round"
    current = reviewer.get("controlling_attempt")
    if current is None:
        return "the reviewer's recorded attempts are contradictory; run a fresh full Verify"
    if type(expected_attempt) is not int or expected_attempt != current:
        return f"Attempt {current} controls this review now; read its status again"
    if state == "pending" and card_status == "blocked":  # it may still be answered, so only the owner ends it
        return (f"Attempt {current} is pending: its Card {reviewer.get('card_id')} is blocked and will not end by itself. "
                "Unblock it to let it finish, or archive it and repeat this request")
    if state not in RERUNNABLE_STATES:
        return f"Attempt {current} is {state}; only a settled attempt of a current round can be rerun"
    return None
