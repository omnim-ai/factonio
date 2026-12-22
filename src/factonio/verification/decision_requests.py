"""Decision Requests (Pure Core): one server-owned owner question per obligation, its versioned terms, lifecycle,
served choices and safe public views.

A request's identity is its logical slot (board, profile, Repository, kind and exact subject). `Governing` is the
proven obligation behind a served inbox item: its slot, its opening generation and the trusted facts it asks with. A
request is current only while its item carries the same slot scope and generation (`governs`). Every proposal row is a
new terms revision and every lifecycle row moves the opaque ``version``; a durable retirement ends a revision for
good, so a change and its reversion open a fresh review and never restore the old one.

Consequential (effect) choices are registered (`decision_kinds`) but disabled (`ENABLED_EFFECTS` is empty) until a
later Unit proves the kind end to end; only the dispositions can be chosen, and none authorizes the proposed effect.
History that contradicts itself is `Corrupt`: it is refused, never folded into an earlier answer.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping, Optional, Sequence

from ..foundation.vocabulary import barrier_text
from .decision_host import terms_digest
from .decision_kinds import DISPOSITIONS, KINDS, MAX_TEXT, Choice, Kind

PROPOSAL_DECISION = "decision_request_proposal"
CHOICE_DECISION = "decision_request_choice"
RETIRED_DECISION = "decision_request_retired"
EFFECT_DECISION = "decision_request_effect"
PHASE = "decision_request"
SYSTEM_ACTOR = "factonio"  # proposals, retirements and effect steps; no generic writer of any version stores it
OWNER_ACTORS: tuple[str, ...] = ("cli", "human")
# Effect choices enabled per kind. Empty: a later Unit enables a kind once its gated execution is proven.
ENABLED_EFFECTS: frozenset[tuple[str, str]] = frozenset()
MAX_LABEL = 200
MAX_EVIDENCE = 50
CHOICE_BODY_KEYS = frozenset({"version", "choice", "inputs", "idempotency_key"})


class Invalid(ValueError):
    """A refused request or choice; ``code`` follows the public error contract. Nothing was written."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


# Lifecycle: status -> {disposition: next status}. Effect choices move pending/deferred to ``decided``.
TRANSITIONS: Mapping[str, Mapping[str, str]] = {
    "pending": {"defer": "deferred", "decline": "declined", "request_changes": "changes_requested",
                "dismiss": "dismissed"},
    "deferred": {"revisit": "pending", "decline": "declined", "request_changes": "changes_requested",
                 "dismiss": "dismissed"},
    "declined": {"revisit": "pending"},
}
OPEN_STATES = frozenset({"pending", "deferred"})
OUTCOMES: Mapping[str, str] = {
    "defer": "Deferred: still visible and blocked, without alerts. Nothing was authorized.",
    "revisit": "Back in review. Nothing was authorized.",
    "decline": "Declined for these terms. The gate stays closed.",
    "request_changes": "Feedback recorded for a revision. Nothing was approved.",
    "dismiss": "Notice dismissed. Any outstanding obligation stays open.",
}
RETIREMENTS: Mapping[str, str] = {
    "resolved": "Resolved elsewhere; this question no longer needs an answer.",
    "stale": "Its terms are no longer current; a fresh review is needed.",
}
TAKEN = "Another open question already asks about this inbox item; answer or retire it first."
CLOSED_EXPLANATIONS: Mapping[str, str] = {
    "declined": "Declined for these terms. The gate stays closed; Revisit to review it again.",
    "changes_requested": "Changes were requested; a revision will be a new question.",
    "dismissed": "This notice was dismissed. Any outstanding obligation stays open.",
    "decided": "This question has a recorded choice.",
    "superseded": "Replaced by a newer version of this question.",
    **RETIREMENTS,
}


class Corrupt(ValueError):
    """The ledger's own rows are malformed or contradict each other, so no state can be derived from them."""


def _text(value: Any, name: str, *, limit: int = MAX_TEXT, required: bool = True) -> Optional[str]:
    """A clean string: wrong types, NUL/control bytes, whitespace-only and over-long values are refused, never
    coerced (the value is never echoed)."""
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise Invalid("invalid_request", f"{name} must be a string.")
    if any(ord(ch) < 32 and ch not in "\n\t" or 0xD800 <= ord(ch) <= 0xDFFF for ch in value):
        raise Invalid("invalid_request", f"{name} must not contain control characters or lone surrogates.")
    if not value.strip():
        raise Invalid("invalid_request", f"{name} must not be blank.")
    if len(value) > limit:
        raise Invalid("invalid_request", f"{name} must be at most {limit} characters.")
    return value


def _exact(raw: Any, name: str, required: Iterable[str], optional: Iterable[str] = ()) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise Invalid("invalid_request", f"{name} must be a JSON object.")
    allowed, need = set(required) | set(optional), set(required)
    unknown, missing = sorted(set(map(str, raw)) - allowed), sorted(need - set(raw))
    if unknown or missing:  # an unknown name is the sender's own text: counted, never echoed
        lacks = f" and lacks {', '.join(missing)}" if missing else ""
        raise Invalid("invalid_request", f"{name} has {len(unknown)} unknown fields{lacks}.")
    return raw


def kind_of(name: Any) -> Kind:
    if not isinstance(name, str) or name not in KINDS:
        raise Invalid("invalid_request", "kind is not a registered decision request kind.")
    return KINDS[name]


def validate_slot(raw: Any) -> dict[str, Any]:
    """The canonical logical slot: proven board/profile and Repository, a registered kind and its exact subject
    levels (plus an optional ``question`` discriminator for several questions of one kind on one subject)."""
    slot = _exact(raw, "slot", ("board", "profile", "repo", "kind", "subject"))
    kind = kind_of(slot["kind"])
    subject = _exact(slot["subject"], "subject", kind.levels, (*kind.optional, "question"))
    return {"board": _text(slot["board"], "board", limit=MAX_LABEL),
            "profile": _text(slot["profile"], "profile", limit=MAX_LABEL),
            "repo": _text(slot["repo"], "repo", limit=MAX_LABEL), "kind": kind.name,
            "subject": {level: _text(subject[level], level, limit=MAX_LABEL) for level in sorted(subject)}}


def request_id(slot: Mapping[str, Any]) -> str:
    """The stable opaque public id of a canonical slot."""
    raw = json.dumps(dict(slot), sort_keys=True, separators=(",", ":"))
    return "dr_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def validate_facts(kind: Kind, raw: Any) -> dict[str, Any]:
    """Trusted facts gathered by the domain operation: the served inbox ``item_id`` the question is about and that
    item's ``generation`` (its request key, `Governing.generation`: a new block/run, attempt, revision or round
    changes it), ``why``,
    ordered ``evidence`` items ``{label, text}`` and optional ``scope_labels``."""
    facts = _exact(raw, "facts", ("item_id", "generation", "why", "evidence"), ("scope_labels",))
    evidence = facts["evidence"]
    if not isinstance(evidence, list) or len(evidence) > MAX_EVIDENCE:
        raise Invalid("invalid_request", f"evidence must be a list of at most {MAX_EVIDENCE} items.")
    items = [{"label": _text(item["label"], "evidence label", limit=MAX_LABEL), "text": _text(item["text"],
              "evidence text")} for item in (_exact(e, "evidence item", ("label", "text")) for e in evidence)]
    labels = _exact(facts.get("scope_labels", {}), "scope_labels", (), (*kind.levels, *kind.optional))
    return {"item_id": _text(facts["item_id"], "item_id", limit=MAX_LABEL),
            "generation": _text(facts["generation"], "generation", limit=MAX_LABEL),
            "why": _text(facts["why"], "why"), "evidence": items,
            "scope_labels": {k: _text(v, k, limit=MAX_LABEL) for k, v in sorted(labels.items())}}


def validate_proposal(kind: Kind, raw: Any) -> dict[str, Any]:
    """A proposal is data: the question wording, registered options, an optional recommendation among them and its
    rationale. Endpoints, code, facts, actors, approvals or any other field are refused."""
    proposal = _exact(raw, "proposal", ("question", "options"), ("recommendation", "rationale"))
    options, registered = proposal["options"], [c.id for c in kind.effects]
    if (not isinstance(options, list) or not options or len(set(map(str, options))) != len(options)
            or not all(isinstance(o, str) and o in registered for o in options)):
        raise Invalid("invalid_request", "options must be distinct registered choices of this kind.")
    recommendation = proposal.get("recommendation")
    if recommendation is not None and recommendation not in options:
        raise Invalid("invalid_request", "recommendation must be one of the proposed options.")
    rationale = _text(proposal.get("rationale"), "rationale", required=recommendation is not None)
    if recommendation is None and rationale is not None:
        raise Invalid("invalid_request", "a rationale needs a recommendation.")
    return {"question": _text(proposal["question"], "question", limit=MAX_LABEL * 2),
            "options": [o for o in registered if o in options], "recommendation": recommendation,
            "rationale": rationale}


def proposal_terms_digest(slot: Mapping[str, Any], facts: Mapping[str, Any], proposal: Mapping[str, Any]) -> str:
    """The digest of a revision's canonical, untruncated actionable terms (nonsemantic reorderings excluded)."""
    return terms_digest({"slot": dict(slot), "facts": dict(facts), "proposal": dict(proposal)})


def _version(proposal_id: str, lifecycle_id: Optional[str]) -> str:
    raw = f"{proposal_id}:{lifecycle_id or ''}"
    return "v_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def genuine(row: Mapping[str, Any]) -> bool:
    """A row under the ledger's own phase and actor: a system row of `SYSTEM_ACTOR` or a choice of an owner actor. Any
    other row with a ledger name is an unrelated note."""
    if row.get("phase") != PHASE:
        return False
    return row.get("actor") in (OWNER_ACTORS if row.get("decision") == CHOICE_DECISION else (SYSTEM_ACTOR,))


@dataclass
class RequestState:
    """The folded state of one request from its rows in append order."""

    id: str
    proposal: Mapping[str, Any]  # the current proposal row
    revision: int  # 1-based ordinal of the current proposal
    status: str = "pending"
    quiet: bool = False
    version: str = ""
    versions: list[str] = field(default_factory=list)  # every version of the current proposal, oldest first
    receipts: list[Mapping[str, Any]] = field(default_factory=list)  # choice rows applied, every revision
    effects: list[Mapping[str, Any]] = field(default_factory=list)  # effect rows of every revision's receipts
    history: list[dict[str, Any]] = field(default_factory=list)
    retired: Optional[str] = None
    moved_id: str = ""  # the row of its last lifecycle move (a proposal, applied choice or retirement)
    dismissible: bool = False  # set only by `govern`: the live item is an eligible notice
    occupied: bool = False  # set only by `govern`: another open question holds its item generation

    @property
    def evidence(self) -> Mapping[str, Any]:
        return self.proposal["evidence"]

    @property
    def kind(self) -> Kind:
        return KINDS[self.evidence["slot"]["kind"]]

    @property
    def open(self) -> bool:
        return self.status in OPEN_STATES

    @property
    def asks_about(self) -> tuple[Any, Any]:
        """The served item and its generation this question is about: at most one open question holds each."""
        facts = self.evidence["facts"]
        return facts.get("item_id"), self.evidence["generation"]

    def move(self, row: Mapping[str, Any], lifecycle_id: Optional[str]) -> None:
        """Take the new opaque version of the lifecycle move ``row`` records."""
        self.moved_id = str(row["id"])
        self.version = _version(str(self.proposal["id"]), lifecycle_id)
        self.versions.append(self.version)


def _entry(row: Mapping[str, Any], kind: str, **extra: Any) -> dict[str, Any]:
    actor = "owner" if row.get("actor") in OWNER_ACTORS else "factonio"
    return {"id": str(row["id"]), "kind": kind, "at": row.get("ts"), "actor": actor, **extra}


def _sound(ok: bool, what: str) -> None:
    if not ok:
        raise Corrupt(f"decision request history is contradictory: {what}")


_PROPOSAL_SHAPE: Mapping[str, type] = {"slot": dict, "facts": dict, "proposal": dict, "generation": str,
                                       "terms_digest": str}


def _apply_proposal(state: Optional[RequestState], row: Mapping[str, Any], rid: str) -> RequestState:
    e = row["evidence"]
    _sound(all(isinstance(e.get(k), t) for k, t in _PROPOSAL_SHAPE.items()), "an unreadable proposal")
    if state is not None and state.open:
        state.history.append({"id": str(state.proposal["id"]), "kind": "superseded", "at": row.get("ts"),
                              "actor": "factonio"})
    new = RequestState(rid, row, 1) if state is None else RequestState(
        rid, row, state.revision + 1, receipts=state.receipts, effects=state.effects, history=state.history)
    new.move(row, None)
    new.history.append(_entry(row, "proposal", revision=new.revision))
    return new


def _apply_choice(state: RequestState, row: Mapping[str, Any]) -> None:
    """Every choice was claimed on the then current version, so one that does not apply is a contradiction (two
    winners of one version, or a choice after a retirement), never a row to skip."""
    e, choice = row["evidence"], row["evidence"].get("choice")
    _sound(e.get("proposal_id") == state.proposal["id"] and e.get("version") == state.version
           and state.retired is None, "a choice on a version that was not current")
    nxt = TRANSITIONS.get(state.status, {}).get(str(choice)) if choice in DISPOSITIONS else (
        "decided" if state.open and choice in {c.id for c in state.kind.effects} else None)
    _sound(nxt is not None, "a choice its state never offered")
    state.status, state.quiet = str(nxt), nxt == "deferred"
    state.move(row, str(row["id"]))
    state.receipts.append(row)
    state.history.append(_entry(row, "choice", choice=choice))


def _apply_retirement(state: RequestState, row: Mapping[str, Any]) -> None:
    """End the current revision for good: an open one takes the reason as its state, a closed one keeps its recorded
    outcome; neither can act again, whatever the facts return to."""
    e = row["evidence"]
    _sound(e.get("proposal_id") == state.proposal["id"] and e.get("reason") in RETIREMENTS and state.retired is None,
           "a retirement of a revision that was not current")
    reason = str(e["reason"])
    if state.open:
        state.status = reason
    state.quiet, state.retired = False, reason
    state.move(row, str(row["id"]))
    state.history.append(_entry(row, "retired", reason=reason))


SETTLED = frozenset({"confirmed", "refused", "failed"})


def _apply_effect(state: RequestState, row: Mapping[str, Any]) -> None:
    e = row["evidence"]
    phase, step = e.get("phase"), (e.get("receipt_id"), e.get("step"))
    seen = {r["evidence"]["phase"] for r in state.effects if (r["evidence"]["receipt_id"], r["evidence"]["step"]) == step}
    _sound(any(r["id"] == step[0] for r in state.receipts) and isinstance(step[1], str), "an effect of no receipt")
    _sound(phase == "intent" and not seen or "intent" in seen and "result" not in seen and (
        phase == "uncertain" or phase == "result" and e.get("outcome") in SETTLED), "an effect step out of order")
    state.effects.append(row)
    state.history.append(_entry(row, "effect", step=step[1], phase=phase, outcome=e.get("outcome")))


def fold(rows: Sequence[Mapping[str, Any]], rid: str) -> Optional[RequestState]:
    """The state of request ``rid`` from its `genuine` rows in append order (others are ignored), else ``None``;
    `Corrupt` when they contradict each other."""
    state: Optional[RequestState] = None
    for row in rows:
        if not genuine(row):
            continue
        _sound(isinstance(row.get("evidence"), Mapping), "an unreadable row")
        if row["evidence"].get("request_id") != rid:
            continue
        name = row.get("decision")
        if name == PROPOSAL_DECISION:
            state = _apply_proposal(state, row, rid)
            continue
        _sound(state is not None, "a row before its proposal")
        assert state is not None
        apply = {CHOICE_DECISION: _apply_choice, RETIRED_DECISION: _apply_retirement}.get(str(name), _apply_effect)
        apply(state, row)
    return state


def states_of(rows: Sequence[Mapping[str, Any]]) -> list[RequestState]:
    """Every request folded from the whole ledger ``rows``, in the order of their last lifecycle moves. A kind this
    version does not register (a newer Factonio wrote it) is left out: nothing here could validate or refuse it."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        if genuine(row):
            _sound(isinstance(row.get("evidence"), Mapping) and isinstance(row["evidence"].get("request_id"), str),
                   "an unreadable row")
            groups.setdefault(row["evidence"]["request_id"], []).append(row)
    order = {str(row["id"]): n for n, row in enumerate(rows)}
    known = {rid: group for rid, group in groups.items() if _known_kind(group[0])}
    folded = (fold(group, rid) for rid, group in known.items())
    return sorted((s for s in folded if s is not None), key=lambda s: order[s.moved_id])


def _known_kind(row: Mapping[str, Any]) -> bool:
    slot = row["evidence"].get("slot")
    _sound(row.get("decision") == PROPOSAL_DECISION and isinstance(slot, Mapping) and isinstance(slot.get("kind"), str),
           "a request that does not begin with a proposal")
    return slot["kind"] in KINDS


@dataclass(frozen=True)
class Governing:
    """What the current records say about one served inbox item, from one read (`projections.decision_obligations`)."""

    generation: Optional[str]  # its opening generation (``None``: no stable identity, so nothing can act)
    lane: str  # needs_you | handled | maintenance
    kind: str  # the inbox item kind
    slot: Optional[Mapping[str, Any]] = None  # the proven subject (``None``: a message or notice, never a question)
    facts: Optional[Mapping[str, Any]] = None  # the trusted `validate_facts` input it asks with
    proposal: Optional[Mapping[str, Any]] = None  # the `validate_proposal` input it asks with

    @property
    def asks(self) -> bool:
        """Whether this obligation opens a question: proven work that needs the owner, or an idle Harness notice."""
        return self.slot is not None and self.generation is not None and self.facts is not None and (
            self.lane == "needs_you" or (self.lane == "maintenance" and self.kind == HARNESS_ITEM))


HARNESS_ITEM = "approve_harness"
# A rejected round is never a dismissible notice while it is current: it stays visible until a newer round retires it.
REJECTION_ITEMS = frozenset({"review_rejection", "specialist_rejection"})


def _subject_scope(slot: Mapping[str, Any]) -> dict[str, Any]:
    """``slot`` without its ``question`` discriminator: what two questions about one obligation share."""
    return {**slot, "subject": {k: v for k, v in slot["subject"].items() if k != "question"}}


def governs(item: Optional[Governing], state: RequestState) -> bool:
    """The one currentness rule: the item still carries this request's proven scope (board, profile, Repository, kind
    and exact subject) at its opening generation, and no newer work is handling it."""
    return (item is not None and item.slot is not None and item.generation is not None and item.lane != "handled"
            and item.generation == state.evidence["generation"]
            and _subject_scope(item.slot) == _subject_scope(state.evidence["slot"]))


def occupied(states: Iterable[RequestState], rid: str, asks_about: tuple[Any, Any]) -> bool:
    """Whether an open question other than ``rid`` already holds the item generation ``asks_about``."""
    return any(s.id != rid and s.open and s.asks_about == asks_about for s in states)


def govern(state: RequestState, governing: Mapping[str, Governing],
           states: Iterable[RequestState] = ()) -> RequestState:
    """``state`` as the current records serve it: an unretired request its item no longer `governs` reads retired
    (an open one ``stale``, a closed one keeps its outcome) without any action until `reconcile` records it. Dismiss
    is eligible only on a ``maintenance`` notice that is not a rejected round, and a closed request cannot reopen
    while another of the ledger's ``states`` holds its item."""
    if state.retired is not None or state.status == "decided":
        return state
    item = governing.get(str(state.asks_about[0]))
    if item is None or not governs(item, state):
        return replace(state, status="stale" if state.open else state.status, quiet=False, retired="stale")
    return replace(state, dismissible=item.lane == "maintenance" and item.kind not in REJECTION_ITEMS,
                   occupied=not state.open and occupied(states, state.id, state.asks_about))


def counts(state: RequestState, governing: Mapping[str, Governing]) -> bool:
    """Whether the governed ``state`` is an owner count: open and asking about a needs-you item (maintenance notices,
    closed and handled work never count)."""
    item = governing.get(str(state.asks_about[0]))
    return state.open and item is not None and item.lane == "needs_you"


def same_terms(state: RequestState, generation: str, digest: str) -> bool:
    """An identical proposal (same generation and terms) reconciles to the current revision unless that one was
    retired: a return to retired terms is a new ask."""
    return (state.retired is None and state.evidence["generation"] == generation
            and state.evidence["terms_digest"] == digest)


def lapsed(states: Iterable[RequestState], governing: Mapping[str, Governing], *, board: str,
           unknown: frozenset[tuple[str, str]] = frozenset()) -> list[RequestState]:
    """The unretired requests of ``board`` whose obligation a complete read no longer finds. ``unknown`` names each
    (kind, Repository) that read could not establish: absence there proves nothing. A decided one keeps its receipt's
    authority for the steps that settle it."""
    return [s for s in states if s.retired is None and s.status != "decided" and s.evidence["slot"]["board"] == board
            and (s.kind.name, str(s.evidence["slot"]["repo"])) not in unknown
            and not governs(governing.get(str(s.asks_about[0])), s)]


def _effect_reason(state: RequestState, choice: Choice) -> Optional[str]:
    facts = state.evidence["facts"]
    if choice.id not in state.evidence["proposal"]["options"]:
        return "Not proposed for this question."
    if (state.kind.name, choice.id) not in ENABLED_EFFECTS:
        return state.kind.refusal
    present = {item["label"] for item in facts["evidence"]}
    missing = [label for label in state.kind.evidence if label not in present]
    return f"Required evidence is missing: {', '.join(missing)}." if missing else None


def _served(state: RequestState) -> list[tuple[Choice, Optional[str]]]:
    """``(choice, disabled_reason)`` of every choice this state serves, effects first (registry order)."""
    served: list[tuple[Choice, Optional[str]]] = []
    if state.retired is not None or state.occupied:
        return served
    if state.open:
        served += [(c, _effect_reason(state, c)) for c in state.kind.effects
                   if c.id in state.evidence["proposal"]["options"]]
    for cid in TRANSITIONS.get(state.status, {}):
        if cid == "request_changes" and not state.kind.revision:
            continue
        if cid == "dismiss" and not state.dismissible:
            continue
        served.append((DISPOSITIONS[cid], None))
    return served


def actions(state: RequestState, unready: Optional[str]) -> list[dict[str, Any]]:
    """The served action descriptors: stable choice id, typed inputs, confirmation, consequence and disabled reason.
    ``unready`` is why the requesting surface cannot record any choice (``None``: it can)."""
    return [{"choice": c.id, "label": c.label, "consequence": c.consequence, "confirmation": c.confirmation,
             "inputs": [{"name": i.name, "label": i.label, "type": "text", "required": i.required,
                         "max_length": i.max_chars} for i in c.inputs],
             "enabled": reason is None and unready is None, "disabled_reason": reason or unready}
            for c, reason in _served(state)]


@dataclass(frozen=True)
class ParsedChoice:
    version: str
    choice: str
    inputs: Mapping[str, str]
    idempotency_key: str


def parse_choice(body: Any) -> ParsedChoice:
    """Exactly one JSON object with ``version``, ``choice``, ``inputs`` and ``idempotency_key``. Every registered input
    is text, so any other value (a number, ``1e999``, a nested object) is refused here, before anything is looked up,
    fingerprinted or stored; `admit` checks the names and limits of the served choice."""
    raw = _exact(body, "body", CHOICE_BODY_KEYS)
    if not isinstance(raw["inputs"], Mapping):
        raise Invalid("invalid_request", "inputs must be a JSON object.")
    inputs = {str(_text(k, "an input name", limit=MAX_LABEL)): str(_text(v, "an input")) for k, v in raw["inputs"].items()}
    key = raw["idempotency_key"]
    if (not isinstance(key, str) or not 8 <= len(key) <= 128 or not key.isascii() or not key.isprintable()
            or any(ch.isspace() for ch in key)):
        raise Invalid("invalid_request", "idempotency_key must be 8-128 printable ASCII characters, no spaces.")
    return ParsedChoice(str(_text(raw["version"], "version", limit=MAX_LABEL)),
                        str(_text(raw["choice"], "choice", limit=MAX_LABEL)), inputs, key)


def admit(state: RequestState, parsed: ParsedChoice) -> Choice:
    """The served, enabled choice ``parsed`` names on exactly the current version, with exactly its inputs.
    A version of this revision that moved on is a competing choice (``conflict``); any other is ``stale_snapshot``."""
    if state.retired is not None:
        raise Invalid("stale_snapshot", RETIREMENTS[state.retired])
    if parsed.version != state.version:
        if parsed.version in state.versions:
            raise Invalid("conflict", "Another choice was recorded first; review the current outcome.")
        raise Invalid("stale_snapshot", "These terms changed; review the current question again.")
    if state.occupied:
        raise Invalid("conflict", TAKEN)
    served = {c.id: (c, reason) for c, reason in _served(state)}
    if parsed.choice not in served:
        raise Invalid("invalid_request", "This choice is not offered for this question now.")
    choice, reason = served[parsed.choice]
    if reason is not None:
        raise Invalid("invalid_request", reason)
    fields = {i.name: i for i in choice.inputs}
    _exact(parsed.inputs, "inputs", [n for n, i in fields.items() if i.required], fields)
    for name, value in parsed.inputs.items():
        _text(value, name, limit=fields[name].max_chars, required=fields[name].required)
    return choice


def redacted(value: Any) -> Any:
    """``value`` with every string `_safe`: what the Trail stores (the terms digest covers the unredacted terms)."""
    if isinstance(value, str):
        return _safe(value)
    if isinstance(value, Mapping):
        return {k: redacted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redacted(v) for v in value]
    return value


def _safe(text: Any) -> Optional[str]:
    """Public text: holdout references, credentials, URLs and host paths withheld (`barrier_text`)."""
    return barrier_text(text) if isinstance(text, str) else None


SCOPE_LEVELS: tuple[str, ...] = ("repository", "workstream", "stage", "unit", "card")


def _scope(state: RequestState) -> dict[str, Any]:
    slot, labels = state.evidence["slot"], state.evidence["facts"]["scope_labels"]
    subject = slot["subject"]
    return {"repo": _safe(slot["repo"]), **{level: None if level not in subject else {
        "id": _safe(subject[level]), "label": _safe(labels.get(level))} for level in SCOPE_LEVELS}}


def public_summary(state: RequestState) -> dict[str, Any]:
    """The compact summary: ``id``, ``version``, ``state``, ``question``, ``scope``, ``quiet``, ``detail_url``."""
    return {"id": state.id, "version": state.version, "kind": state.kind.name, "state": state.status,
            "question": _safe(state.evidence["proposal"]["question"]), "scope": _scope(state), "quiet": state.quiet,
            "detail_url": f"/v2/decision-requests/{state.id}"}


def public_receipt(row: Mapping[str, Any]) -> dict[str, Any]:
    e = row["evidence"]
    return {"id": str(row["id"]), "request_id": e.get("request_id"), "choice": e.get("choice"),
            "outcome": OUTCOMES.get(str(e.get("choice")), "Recorded. Nothing else changed."),
            "recorded_at": row.get("ts"), "actor": "owner"}


def _explanation(state: RequestState) -> Optional[str]:
    """Why a closed request is closed; a declined one offers Revisit only while it can reopen."""
    if state.status == "declined" and (state.retired is not None or state.occupied):
        return f"{OUTCOMES['decline']} {TAKEN if state.occupied else RETIREMENTS['stale']}"
    return CLOSED_EXPLANATIONS.get(state.status)


def public_detail(state: RequestState, unready: Optional[str],
                  running: frozenset[tuple[str, str]] = frozenset()) -> dict[str, Any]:
    """The full safe detail, including a closed request's safe explanation; recommendations are labelled as the
    proposer's suggestion, distinct from the trusted facts. ``unready``: `actions`; ``running``: `_execution`."""
    facts, proposal = state.evidence["facts"], state.evidence["proposal"]
    recommendation = None if proposal["recommendation"] is None else {
        "choice": proposal["recommendation"], "rationale": _safe(proposal["rationale"]), "source": "proposal"}
    return {**public_summary(state), "revision": state.revision, "why": _safe(facts["why"]),
            "answerer": "owner", "recommendation": recommendation,
            "alternatives": [o for o in proposal["options"] if o != proposal["recommendation"]],
            "evidence": [{"label": _safe(i["label"]), "text": _safe(i["text"]), "source": "fact"}
                         for i in facts["evidence"]],
            "actions": actions(state, unready), "explanation": _explanation(state),
            "receipts": [public_receipt(r) for r in state.receipts], "history": list(state.history),
            "execution": _execution(state, running), "continuation": {"state": "not_requested"}}


def _execution(state: RequestState, running: frozenset[tuple[str, str]]) -> dict[str, Any]:
    """``{state}`` of the current revision's latest step: ``not_started`` without one (an earlier revision's result
    stays in its history), its settled outcome, ``executing`` only while it is known to be ``running`` now, else
    ``uncertain``: an unsettled step may have happened."""
    mine = {str(r["id"]) for r in state.receipts if r["evidence"].get("proposal_id") == state.proposal["id"]}
    steps = [r["evidence"] for r in state.effects if r["evidence"]["receipt_id"] in mine]
    if not steps:
        return {"state": "not_started"}
    last = steps[-1]
    if last["phase"] == "result":
        return {"state": str(last["outcome"])}
    return {"state": "executing" if (last["receipt_id"], last["step"]) in running else "uncertain"}


def effect_row(state: RequestState, receipt_id: str, step: str, phase: str) -> Optional[Mapping[str, Any]]:
    """The newest ``phase`` row (``intent``, ``uncertain`` or ``result``) of a receipt's effect step, else ``None``."""
    return next((r for r in reversed(state.effects) if r["evidence"]["phase"] == phase
                 and (r["evidence"]["receipt_id"], r["evidence"]["step"]) == (receipt_id, step)), None)


def authorize_step(state: RequestState, receipt_id: str, step: str, item: Optional[Governing]) -> None:
    """`Invalid` unless the receipt is the applied effect choice of the current revision, still enabled, its choice
    registers ``step`` and the current records still carry the obligation. A disposition authorizes no step."""
    receipt = next((r for r in state.receipts if r["id"] == receipt_id), None)
    if receipt is None:
        raise Invalid("not_found", "No such receipt.")
    e = receipt["evidence"]
    if e.get("proposal_id") != state.proposal["id"] or state.retired is not None or state.status != "decided":
        if e.get("choice") not in DISPOSITIONS:
            raise Invalid("stale_snapshot", "This receipt belongs to terms that are no longer current.")
    choice = next((c for c in state.kind.effects if c.id == e.get("choice")), None)
    if choice is None or step not in choice.steps or _effect_reason(state, choice) is not None:
        raise Invalid("forbidden", "This receipt does not authorize that step.")
    if not governs(item, state):
        raise Invalid("stale_snapshot", RETIREMENTS["stale"])


def snapshot_version(rows: Sequence[Mapping[str, Any]]) -> str:
    """An opaque watermark of one ledger read: it changes whenever any ledger row is appended."""
    raw = f"{len(rows)}:{rows[-1]['id'] if rows else ''}"
    return "s_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]
