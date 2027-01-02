"""The `--seed` contract of the disposable Verify fixture (`tools/verify_fixture.py`): one pure validator turning the
public JSON seed into a bounded, normalized `Plan`.

Nothing here touches a store: `parse_seed` reads bytes and returns frozen facts, or raises `SeedError` naming the
offending JSON path and the rule it broke, never the offending value. The product validators it reuses (Workstream
and Unit slugs, full commit ids, branch names, Repository identity and the specialist reviewer policy) are the ones
the product itself applies; Card stamps are rendered later from these normalized tokens only, so free text (titles,
why, evidence) stays data and can never become a body stamp.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import re
from typing import Any, Callable, Mapping, Optional, Sequence

from factonio.config.config.models import VENDOR_ALIASES
from factonio.config.config.specialists import SpecialistReviewer, required_policy_revision, validate_policy
from factonio.foundation.validators import (
    validate_branch_field,
    validate_full_sha,
    validate_unit_slug,
    validate_workstream_slug,
)
from factonio.foundation.vocabulary import contains_holdout_reference

MAX_SEED_BYTES = 65536
MAX_WORKSTREAMS = 8
MAX_REPOS = 8
MAX_CARDS = 128  # every Card of the seed, Verify lanes included
MAX_TRAIL = 32  # Trail entries per Workstream
MAX_PARENTS = 8
MAX_PANEL = 4
MAX_TITLE = 200
MAX_WHY = 1000
MAX_RESULT = 80
MAX_EVIDENCE_BYTES = 4096
MAX_EVIDENCE_DEPTH = 4
MAX_PR_NUMBER = 10**9

PHASES = ("define", "design", "build", "verify-code", "verify-behavior", "verify-formal", "verify-specialist")
CHECK_PHASES = frozenset(p for p in PHASES if p.startswith("verify-"))
STATUSES = ("triage", "todo", "ready", "running", "blocked", "scheduled", "review", "done", "archived")
TARGET_STATUSES = ("running", "blocked", "review", "done", "archived")  # a Build that has reported its target
VERDICTS = ("pass", "reject", "inconclusive")
TRAIL_DECISIONS = ("note",)
TRAIL_PHASES = ("define", "design", "build", "verify")
CARD_ID_RE = re.compile(r"t_[0-9a-f]{8,16}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")

Keys = tuple[frozenset[str], frozenset[str]]  # (required, optional) fields of one JSON object
ROOT_KEYS: Keys = (frozenset({"workstreams"}), frozenset({"repos"}))
REPO_KEYS: Keys = (frozenset({"repo"}), frozenset({"specialist_reviewers"}))
REVIEWER_KEYS: Keys = (frozenset({"id", "name", "role", "brief"}), frozenset())
WORKSTREAM_KEYS: Keys = (frozenset({"name", "cards"}), frozenset({"repo", "trail", "design_review"}))
REVIEW_KEYS: Keys = (frozenset({"card_id"}), frozenset({"approval"}))
CARD_KEYS: Keys = (frozenset({"id", "phase", "status"}),
                   frozenset({"title", "unit", "parents", "verdict", "target", "verify"}))
TARGET_KEYS: Keys = (frozenset({"base_branch", "head_sha"}), frozenset({"pr_number", "branch", "stack_parent_pr"}))
LANE_KEYS: Keys = (frozenset({"id", "status"}), frozenset({"verdict"}))
SPECIALIST_LANE_KEYS: Keys = (frozenset({"reviewer", "id", "status"}), frozenset({"verdict"}))
PANEL_PAIR_KEYS: Keys = (frozenset({"vendor", "code", "behavior"}), frozenset())
VERIFY_KEYS: Keys = (frozenset(), frozenset({"code", "behavior", "panel", "specialists"}))
TRAIL_KEYS: Keys = (frozenset({"decision", "phase", "why"}), frozenset({"card_id", "result", "evidence"}))


class SeedError(ValueError):
    """An invalid seed: ``str()`` names the JSON path and the broken rule, never the offending value."""


# --- the plan ----------------------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Repo:
    full: str  # canonical GitHub owner/name
    slug: str
    reviewers: tuple[SpecialistReviewer, ...]  # the validated policy, in declaration order

    @property
    def revision(self) -> Optional[str]:
        # Keyed revisions may create a key. Parsing must not touch the planned home before admission.
        return required_policy_revision(list(self.reviewers))

    def round_order(self) -> list[str]:
        """Reviewer ids in the order a Verify round spawns them: required first (`specialists.policy_reviewers`)."""
        return [r["id"] for r in sorted(self.reviewers, key=lambda r: r["role"] != "required")]


@dataclasses.dataclass(frozen=True)
class Target:
    pr_number: Optional[int]
    branch: Optional[str]
    base_branch: str
    head_sha: str
    stack_parent_pr: Optional[int] = None  # the Change number the Build's own header is stamped as stacked on


@dataclasses.dataclass(frozen=True)
class Lane:
    """A Verify lane's stamp: the check it runs, its panel member (vendor) or its specialist reviewer."""

    check: str  # "code", "behavior" or "specialist"
    vendor: Optional[str] = None
    reviewer: Optional[str] = None


@dataclasses.dataclass(frozen=True)
class Card:
    id: str
    phase: str
    status: str
    title: str
    unit: Optional[str]
    parents: tuple[str, ...]
    verdict: Optional[str]
    target: Optional[Target]  # a Build's own target, or the Build target a lane inherits
    repo: Optional[str] = None  # the Workstream Repository (owner/name) of a Card with a target
    lane: Optional[Lane] = None


@dataclasses.dataclass(frozen=True)
class Round:
    """One completed Build's Verify round: what its single `spawn_verify` receipt records."""

    build_id: str
    unit: Optional[str]
    target: Target
    code: tuple[str, ...]  # Code Check lane ids (one per panel member)
    behavior: tuple[str, ...]
    vendors: tuple[str, ...]  # empty: a standard pair
    panel_id: Optional[str]
    specialists: tuple[tuple[str, str], ...]  # (reviewer id, lane id), policy order


@dataclasses.dataclass(frozen=True)
class TrailEntry:
    decision: str
    phase: str
    why: str
    card_id: Optional[str]
    result: Optional[str]
    evidence: Optional[dict[str, Any]]


@dataclasses.dataclass(frozen=True)
class Workstream:
    name: str
    repo: Optional[Repo]
    cards: tuple[Card, ...]  # creation order: each Build is followed by its lanes
    rounds: tuple[Round, ...]
    trail: tuple[TrailEntry, ...]
    design_review: Optional[tuple[Card, Optional[str]]] = None  # Card and optional approval note


@dataclasses.dataclass(frozen=True)
class Plan:
    repos: tuple[Repo, ...]
    workstreams: tuple[Workstream, ...]

    def card_count(self) -> int:
        return sum(len(ws.cards) for ws in self.workstreams)


# --- JSON reading ------------------------------------------------------------------------------------------------

def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise SeedError("the seed has a duplicate JSON key")
    return out


def _constant(name: str) -> Any:
    raise SeedError(f"the seed has a non-finite number ({name})")


def _finite(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise SeedError("the seed has a non-finite number")
    return number


def load_json(raw: bytes) -> Any:
    """The decoded seed: strict UTF-8 JSON of at most `MAX_SEED_BYTES`, no duplicate keys, finite numbers only."""
    if len(raw) > MAX_SEED_BYTES:
        raise SeedError(f"the seed is larger than {MAX_SEED_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SeedError("the seed is not UTF-8") from None
    try:
        return json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_finite)
    except SeedError:
        raise
    except (ValueError, RecursionError):
        raise SeedError("the seed is not valid JSON") from None


# --- field rules -------------------------------------------------------------------------------------------------

def _object(value: Any, where: str, keys: Keys) -> dict[str, Any]:
    required, optional = keys
    if not isinstance(value, dict):
        raise SeedError(f"{where} must be a JSON object")
    missing = sorted(required - set(value))
    if missing or set(value) - required - optional:  # an unknown key is input: it is never echoed
        raise SeedError(f"{where} must have the fields {', '.join(sorted(required)) or '(none)'}"
                        + (f" and optionally {', '.join(sorted(optional))}" if optional else "")
                        + f" ({'missing ' + ', '.join(missing) if missing else 'it has an unknown field'})")
    return value


def _array(value: Any, where: str, low: int, high: int) -> list[Any]:
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise SeedError(f"{where} must be an array of {low} to {high} items")
    return value


def _text(value: Any, where: str, limit: int) -> str:
    """Non-blank single-line text without control characters or Information Barrier references."""
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise SeedError(f"{where} must be a non-blank string of at most {limit} characters")
    if _CONTROL_RE.search(value) or contains_holdout_reference(value):
        raise SeedError(f"{where} must not contain control characters or Information Barrier references")
    return value


def _choice(value: Any, where: str, allowed: Sequence[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise SeedError(f"{where} must be one of: {', '.join(allowed)}")
    return value


def _checked(rule: Callable[[Any], Any], value: Any, where: str, what: str) -> Any:
    """``rule(value)``, re-raising its ``ValueError`` as a `SeedError` that names only ``where`` and ``what``."""
    if not isinstance(value, str):
        raise SeedError(f"{where} must be {what}")
    try:
        return rule(value)
    except ValueError:
        raise SeedError(f"{where} must be {what}") from None


def _card_id(value: Any, where: str) -> str:
    if not isinstance(value, str) or not CARD_ID_RE.fullmatch(value):
        raise SeedError(f"{where} must be a Card id: t_ and 8 to 16 lowercase hex digits")
    return value


def _pr_number(value: Any, where: str) -> int:
    if type(value) is not int or not 1 <= value <= MAX_PR_NUMBER:  # `True` is not a number here
        raise SeedError(f"{where} must be a positive integer")
    return value


def _branch(value: Any, where: str) -> str:
    name: str = _checked(lambda v: validate_branch_field(v, "branch"), value, where, "a plain branch name")
    if "`" in name or contains_holdout_reference(name):
        raise SeedError(f"{where} must be a plain branch name")
    return name


def _evidence(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SeedError(f"{where} must be a JSON object")
    _evidence_value(value, where, 0)
    if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > MAX_EVIDENCE_BYTES:
        raise SeedError(f"{where} must be at most {MAX_EVIDENCE_BYTES} bytes of JSON")
    return value


def _evidence_value(value: Any, where: str, depth: int) -> None:
    if depth > MAX_EVIDENCE_DEPTH:
        raise SeedError(f"{where} nests deeper than {MAX_EVIDENCE_DEPTH} levels")
    if isinstance(value, str):
        _text(value, where, MAX_WHY)
    elif isinstance(value, dict):
        for key, item in value.items():
            _text(key, f"{where} key", MAX_RESULT)
            _evidence_value(item, f"{where}.{key}", depth + 1)
    elif isinstance(value, list):
        for item in value:
            _evidence_value(item, f"{where}[]", depth + 1)


# --- Repositories ------------------------------------------------------------------------------------------------

def parse_repos(raw: Any, identity: Callable[[str], tuple[str, str]]) -> dict[str, Repo]:
    """``{owner/name: Repo}`` of the root ``repos`` (``identity`` maps a spec to its canonical ``(full, slug)``)."""
    repos: dict[str, Repo] = {}
    for i, item in enumerate(_array(raw, "repos", 0, MAX_REPOS)):
        repo = _repo(item, f"repos[{i}]", identity)
        if repo.full.lower() in {r.lower() for r in repos} or repo.slug in {r.slug for r in repos.values()}:
            raise SeedError(f"repos[{i}].repo duplicates an earlier Repository")
        repos[repo.full] = repo
    return repos


def _repo(item: Any, where: str, identity: Callable[[str], tuple[str, str]]) -> Repo:
    obj = _object(item, where, REPO_KEYS)
    full, slug = _checked(identity, obj["repo"], f"{where}.repo", "a GitHub owner/name")
    raw = _array(obj.get("specialist_reviewers", []), f"{where}.specialist_reviewers", 0, 8)
    for n, reviewer in enumerate(raw):
        _object(reviewer, f"{where}.specialist_reviewers[{n}]", REVIEWER_KEYS)
    try:
        reviewers = validate_policy(list(raw))
    except ValueError as exc:  # the product validator names indexes and rules, never the values
        raise SeedError(f"{where}.specialist_reviewers is not a valid policy: {exc}") from None
    return Repo(full, slug, tuple(reviewers))


# --- Cards -------------------------------------------------------------------------------------------------------

@dataclasses.dataclass
class _Scope:
    """What the Cards of one Workstream may reference while it is read."""

    name: str
    repo: Optional[Repo]
    seen: set[str]  # every Card id of the whole seed so far
    cards: list[Card] = dataclasses.field(default_factory=list)
    rounds: list[Round] = dataclasses.field(default_factory=list)

    def known(self) -> set[str]:
        return {c.id for c in self.cards}

    def add(self, card: Card, where: str) -> None:
        if card.id in self.seen:
            raise SeedError(f"{where} duplicates an earlier Card id")
        if len(self.seen) >= MAX_CARDS:
            raise SeedError(f"the seed expands to more than {MAX_CARDS} Cards")
        self.seen.add(card.id)
        self.cards.append(card)


def _verdict(obj: Mapping[str, Any], where: str, *, check: bool, required: bool) -> Optional[str]:
    """A completed check's verdict (``required`` on a done lane); absent on anything else."""
    done = obj["status"] == "done"
    if "verdict" not in obj:
        if done and required:
            raise SeedError(f"{where}.verdict is required on a done lane")
        return None
    if not (check and done):
        raise SeedError(f"{where}.verdict is allowed only on a done check")
    return _choice(obj["verdict"], f"{where}.verdict", VERDICTS)


def _parents(value: Any, where: str, known: set[str]) -> tuple[str, ...]:
    ids = [_card_id(p, f"{where}[{n}]") for n, p in enumerate(_array(value, where, 0, MAX_PARENTS))]
    if len(set(ids)) != len(ids) or not set(ids) <= known:
        raise SeedError(f"{where} must name distinct earlier Cards of this Workstream")
    return tuple(ids)


def _target(value: Any, where: str, scope: _Scope) -> Target:
    obj = _object(value, where, TARGET_KEYS)
    if ("pr_number" in obj) == ("branch" in obj):
        raise SeedError(f"{where} must have exactly one of pr_number or branch")
    if scope.repo is None:
        raise SeedError(f"{where} needs the Workstream's repo")
    head = _checked(validate_full_sha, obj["head_sha"], f"{where}.head_sha", "a full 40- or 64-hex commit SHA")
    base = _branch(obj["base_branch"], f"{where}.base_branch")
    parent = _pr_number(obj["stack_parent_pr"], f"{where}.stack_parent_pr") if "stack_parent_pr" in obj else None
    if "branch" in obj:
        branch = _branch(obj["branch"], f"{where}.branch")
        if branch == base:
            raise SeedError(f"{where}.branch must differ from base_branch")
        return Target(None, branch, base, head, parent)
    return Target(_pr_number(obj["pr_number"], f"{where}.pr_number"), None, base, head, parent)


def parse_card(item: Any, where: str, scope: _Scope) -> None:
    """Add one declared Card (and, for a Build with ``verify``, its lanes and round) to ``scope``."""
    obj = _object(item, where, CARD_KEYS)
    card_id = _card_id(obj["id"], f"{where}.id")
    phase = _choice(obj["phase"], f"{where}.phase", PHASES)
    status = _choice(obj["status"], f"{where}.status", STATUSES)
    unit = _checked(validate_unit_slug, obj["unit"], f"{where}.unit", "a Unit slug") if "unit" in obj else None
    target = _target(obj["target"], f"{where}.target", scope) if "target" in obj else None
    if target is not None and (phase != "build" or status not in TARGET_STATUSES):
        raise SeedError(f"{where}.target is allowed only on a build Card whose status is one of: "
                        f"{', '.join(TARGET_STATUSES)}")
    title = _text(obj.get("title", f"[{phase}] {scope.name}"), f"{where}.title", MAX_TITLE)
    parents = _parents(obj.get("parents", []), f"{where}.parents", scope.known())
    card = Card(card_id, phase, status, title, unit, parents,
                _verdict(obj, where, check=phase in CHECK_PHASES, required=False), target,
                scope.repo.full if target is not None and scope.repo is not None else None)
    scope.add(card, f"{where}.id")
    if "verify" in obj:
        parse_verify(obj["verify"], f"{where}.verify", card, scope)


# --- Verify rounds -----------------------------------------------------------------------------------------------

def _lane(item: Any, where: str, build: Card, lane: Lane, keys: Keys, scope: _Scope) -> str:
    obj = _object(item, where, keys)
    card_id = _card_id(obj["id"], f"{where}.id")
    status = _choice(obj["status"], f"{where}.status", STATUSES)
    phase = {"code": "verify-code", "behavior": "verify-behavior"}.get(lane.check, "verify-specialist")
    card = Card(card_id, phase, status, lane_title(lane, build), build.unit, (build.id,),
                _verdict(obj, where, check=True, required=True), build.target, build.repo, lane)
    scope.add(card, f"{where}.id")
    return card_id


def lane_title(lane: Lane, build: Card) -> str:
    """The display title the product gives the lane (`orchestrator.verify` / `orchestrator.specialists`)."""
    assert build.target is not None and build.repo is not None  # a round always has its Build's target
    ref = target_ref(build.target, build.repo)
    if lane.check == "specialist":
        return f"[specialist:{lane.reviewer}] {ref}"
    return f"[verify:{lane.check}] {ref}" + (f" [panel:{lane.vendor}]" if lane.vendor else "")


def target_ref(target: Target, full: str) -> str:
    return f"{full}@{target.branch}" if target.branch else f"{full}#{target.pr_number}"


def _vendor(value: Any, where: str) -> str:
    return _choice(value, where, sorted(set(VENDOR_ALIASES.values())))


def _panel(raw: Any, where: str, build: Card, scope: _Scope) -> tuple[list[str], list[str], list[str]]:
    pairs = _array(raw, where, 2, MAX_PANEL)
    vendors, code, behavior = [], [], []
    for n, item in enumerate(pairs):
        pair = _object(item, f"{where}[{n}]", PANEL_PAIR_KEYS)
        vendor = _vendor(pair["vendor"], f"{where}[{n}].vendor")
        if vendor in vendors:
            raise SeedError(f"{where}[{n}].vendor duplicates an earlier panel member")
        vendors.append(vendor)
        code.append(_lane(pair["code"], f"{where}[{n}].code", build, Lane("code", vendor), LANE_KEYS, scope))
        behavior.append(_lane(pair["behavior"], f"{where}[{n}].behavior", build, Lane("behavior", vendor),
                              LANE_KEYS, scope))
    return vendors, code, behavior


def _specialists(raw: Any, where: str, build: Card, scope: _Scope) -> list[tuple[str, str]]:
    policy = scope.repo.round_order() if scope.repo else []
    items = _array(raw, where, 1, 8)
    named = [_object(item, f"{where}[{n}]", SPECIALIST_LANE_KEYS)["reviewer"] for n, item in enumerate(items)]
    if sorted(r for r in named if isinstance(r, str)) != sorted(policy) or len(named) != len(policy):
        raise SeedError(f"{where} must name each specialist reviewer of the Workstream's repo policy once")
    order = sorted(range(len(items)), key=lambda n: policy.index(named[n]))
    return [(named[n], _lane(items[n], f"{where}[{n}]", build, Lane("specialist", reviewer=named[n]),
                             SPECIALIST_LANE_KEYS, scope)) for n in order]


def parse_verify(raw: Any, where: str, build: Card, scope: _Scope) -> None:
    """The Verify round of a done Build with a target: its lanes join ``scope`` in creation order, then its round."""
    obj = _object(raw, where, VERIFY_KEYS)
    if build.phase != "build" or build.status != "done" or build.target is None or scope.repo is None:
        raise SeedError(f"{where} is allowed only on a done build Card with a target")
    pair = obj.keys() & {"code", "behavior"}
    if ("panel" in obj) == bool(pair) or pair not in (set(), {"code", "behavior"}):
        raise SeedError(f"{where} must have either code and behavior, or panel")
    if "panel" in obj:
        vendors, code, behavior = _panel(obj["panel"], f"{where}.panel", build, scope)
    else:
        vendors = []
        code = [_lane(obj["code"], f"{where}.code", build, Lane("code"), LANE_KEYS, scope)]
        behavior = [_lane(obj["behavior"], f"{where}.behavior", build, Lane("behavior"), LANE_KEYS, scope)]
    specialists = _specialists(obj["specialists"], f"{where}.specialists", build, scope) if "specialists" in obj \
        else []
    panel_id = f"vp_{hashlib.sha256(build.id.encode()).hexdigest()[:10]}" if vendors else None
    scope.rounds.append(Round(build.id, build.unit, build.target, tuple(code), tuple(behavior), tuple(vendors),
                              panel_id, tuple(specialists)))


# --- Trail -------------------------------------------------------------------------------------------------------

def parse_trail_entry(item: Any, where: str, scope: _Scope) -> TrailEntry:
    obj = _object(item, where, TRAIL_KEYS)
    decision = _choice(obj["decision"], f"{where}.decision", TRAIL_DECISIONS)
    phase = _choice(obj["phase"], f"{where}.phase", TRAIL_PHASES)
    card_id = _card_id(obj["card_id"], f"{where}.card_id") if "card_id" in obj else None
    cards = {c.id: c for c in scope.cards}
    if card_id is not None and card_id not in cards:
        raise SeedError(f"{where}.card_id must name a Card of this Workstream")
    return TrailEntry(decision, phase, _text(obj["why"], f"{where}.why", MAX_WHY), card_id,
                      _text(obj["result"], f"{where}.result", MAX_RESULT) if "result" in obj else None,
                      _evidence(obj["evidence"], f"{where}.evidence") if "evidence" in obj else None)


# --- Workstreams and the root ------------------------------------------------------------------------------------

def parse_workstream(item: Any, where: str, repos: Mapping[str, Repo], seen: set[str]) -> Workstream:
    obj = _object(item, where, WORKSTREAM_KEYS)
    name = _checked(validate_workstream_slug, obj["name"], f"{where}.name", "a Workstream name")
    repo = None
    if "repo" in obj:
        repo = next((r for r in repos.values() if isinstance(obj["repo"], str) and obj["repo"].lower() in (
            r.full.lower(), r.slug)), None)
        if repo is None:
            raise SeedError(f"{where}.repo must name a Repository declared in repos")
    scope = _Scope(name, repo, seen)
    for n, card in enumerate(_array(obj["cards"], f"{where}.cards", 0, MAX_CARDS)):
        parse_card(card, f"{where}.cards[{n}]", scope)
    trail = tuple(parse_trail_entry(e, f"{where}.trail[{n}]", scope)
                  for n, e in enumerate(_array(obj.get("trail", []), f"{where}.trail", 0, MAX_TRAIL)))
    review = None
    if "design_review" in obj:
        path = f"{where}.design_review"
        fields = _object(obj["design_review"], path, REVIEW_KEYS)
        design = next((c for c in reversed(scope.cards) if c.phase == "design"), None)
        if not design or design.status != "done" or design.id != fields["card_id"] or not repo:
            raise SeedError(f"{path} needs a Repository and the latest Design Card, done")
        note = _text(fields["approval"], f"{path}.approval", MAX_WHY) if "approval" in fields else None
        review = (design, note)
    return Workstream(name, repo, tuple(scope.cards), tuple(scope.rounds), trail, review)


def pr_builds(ws: Workstream) -> dict[int, Card]:
    """The newest Build of each numbered Change of ``ws`` (the one its Merge Gate snapshot records)."""
    return {c.target.pr_number: c for c in ws.cards
            if c.phase == "build" and c.target is not None and c.target.pr_number is not None}


def _one_head_per_change(workstreams: Sequence[Workstream]) -> None:
    """A Change has one head and base: Workstreams of one Repository naming the same Change number agree on both
    (its Merge Gate snapshot is keyed by Repository and Change); a later retry Build within a Workstream may move."""
    seen: dict[tuple[str, int], tuple[str, str]] = {}
    for n, ws in enumerate(workstreams):
        for number, build in pr_builds(ws).items():
            assert ws.repo is not None and build.target is not None  # a numbered target needs the Workstream repo
            evidence = (build.target.head_sha, build.target.base_branch)
            if seen.setdefault((ws.repo.slug, number), evidence) != evidence:
                raise SeedError(f"workstreams[{n}].cards names a pr_number an earlier Workstream of its Repository "
                                "seeds with another head_sha or base_branch")


def parse_seed(raw: bytes, identity: Callable[[str], tuple[str, str]]) -> Plan:
    """The validated `Plan` of a seed (``identity``: GitHub ``owner/name`` -> canonical ``(full, slug)``, raising
    ``ValueError`` otherwise); `SeedError` on the first violation, before anything is created."""
    root = _object(load_json(raw), "the seed", ROOT_KEYS)
    repos = parse_repos(root.get("repos", []), identity)
    seen: set[str] = set()
    names: set[str] = set()
    workstreams = []
    for n, item in enumerate(_array(root["workstreams"], "workstreams", 1, MAX_WORKSTREAMS)):
        ws = parse_workstream(item, f"workstreams[{n}]", repos, seen)
        if ws.name.lower() in names:
            raise SeedError(f"workstreams[{n}].name duplicates an earlier Workstream")
        names.add(ws.name.lower())
        workstreams.append(ws)
    _one_head_per_change(workstreams)
    return Plan(tuple(repos.values()), tuple(workstreams))
