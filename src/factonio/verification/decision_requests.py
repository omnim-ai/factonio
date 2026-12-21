"""Decision Requests (Pure Core): one server-owned owner question per obligation, its versioned terms, lifecycle,
served choices and safe public views.

A request's identity is its logical slot (board, profile, Repository, kind and exact subject). Trusted facts
(generation, why, evidence) come from the domain operation that derived the ask; a proposal (possibly from an agent)
may only pick registered options, suggest one with a rationale and word the question. Neither grants authority or
alters a gate. Every proposal row is a new terms revision; every lifecycle row moves the opaque ``version``, so a
choice made against older terms or an older lifecycle never applies, even after a change and its reversion.

Consequential (effect) choices are registered but disabled (`ENABLED_EFFECTS` is empty) until a later Unit proves
the kind end to end; only the dispositions (Decide later, Revisit, Decline, Request changes, Dismiss) can be chosen,
and none authorizes the proposed effect.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping, Optional, Sequence

from ..foundation.vocabulary import barrier_text
from .decision_host import Terms, intent_digest, terms_digest

PROPOSAL_DECISION = "decision_request_proposal"
CHOICE_DECISION = "decision_request_choice"
RETIRED_DECISION = "decision_request_retired"
EFFECT_DECISION = "decision_request_effect"
PHASE = "decision_request"
SYSTEM_ACTOR = "factonio"  # proposals, retirements and effect steps; no generic writer of any version stores it
OWNER_ACTORS: tuple[str, ...] = ("cli", "human")
MAX_LABEL = 200
MAX_TEXT = 2000
MAX_EVIDENCE = 50
CHOICE_BODY_KEYS = frozenset({"version", "choice", "inputs", "idempotency_key"})


class Invalid(ValueError):
    """A refused request or choice; ``code`` follows the public error contract. Nothing was written."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class Input:
    name: str
    label: str
    required: bool = True
    max_chars: int = MAX_TEXT


@dataclass(frozen=True)
class Choice:
    id: str
    label: str
    consequence: str
    inputs: tuple[Input, ...] = ()
    confirmation: str = "single"  # "single" activation or the one-second "hold" (with typed fallback)


@dataclass(frozen=True)
class Kind:
    """One registered request kind: its subject levels, effect choices, required evidence, refusal and recovery."""

    name: str
    levels: tuple[str, ...]
    effects: tuple[Choice, ...]
    evidence: tuple[str, ...]
    refusal: str
    recovery: str
    revision: bool = False  # Request changes is served (it authorizes only the corresponding revision)


_FEEDBACK = (Input("feedback", "What needs to change"),)
_REASON = (Input("reason", "Reason"),)
_LATER = "Enabled by a later Decision Requests Unit; nothing can be authorized here yet."
_RECOVERY = "Resume work retries only the missing continuation of the recorded choice; it never repeats an effect."

KINDS: Mapping[str, Kind] = {k.name: k for k in (
    Kind("blocker_answer", ("workstream", "unit", "card"),
         (Choice("answer", "Answer", "Sends your answer to this blocked run only.", (Input("answer", "Answer"),)),),
         ("block",), _LATER, _RECOVERY),
    Kind("plan_review", ("workstream", "stage"),
         (Choice("approve", "Approve Plan", "Approves only this Plan revision and releases its next stage."),),
         ("plan",), _LATER, _RECOVERY, revision=True),
    Kind("design_review", ("workstream", "unit", "stage"),
         (Choice("approve", "Approve Design", "Approves only this Design revision and releases eligible work."),),
         ("design", "previews"), _LATER, _RECOVERY, revision=True),
    Kind("retry_limit", ("workstream", "unit"),
         tuple(Choice(c, label, effect) for c, label, effect in (
             ("complete_fix", "Allow one complete fix", "Permits exactly one more Build attempt."),
             ("different_approach", "Change approach", "Requires the matching amendment before any Build."),
             ("spec_conflict", "Change the promise", "Requires the matching amendment before any Build."),
             ("verification_problem", "Fix verification", "Repairs verification only; grants no Build."))),
         ("assessment",), _LATER, _RECOVERY),
    Kind("countersign", ("workstream", "unit"),
         (Choice("countersign", "Countersign", "Accepts exactly the shown findings for this round.", _REASON,
                 "hold"),),
         ("findings",), _LATER, _RECOVERY),
    Kind("harness_grant", ("repository",),
         (Choice("approve", "Approve Harness", "Grants exactly the shown command digest.", (), "hold"),),
         ("grant",), _LATER, _RECOVERY),
    Kind("publish", ("workstream", "unit"),
         (Choice("publish", "Publish", "Pushes the shown branch and opens the shown Change.", (), "hold"),),
         ("change",), _LATER, _RECOVERY),
    Kind("land", ("workstream", "unit"),
         (Choice("land", "Land", "Lands the shown Change by the shown method if every gate passes.", (), "hold"),),
         ("change", "gates"), _LATER, _RECOVERY),
)}
# Effect choices enabled per kind. Empty: a later Unit enables a kind once its gated execution is proven.
ENABLED_EFFECTS: frozenset[tuple[str, str]] = frozenset()

DISPOSITIONS: Mapping[str, Choice] = {c.id: c for c in (
    Choice("defer", "Decide later", "Keeps this question visible, counted once and blocked, without alerts. "
           "Nothing is authorized."),
    Choice("revisit", "Revisit", "Brings this question back for review without a new alert. Nothing is authorized."),
    Choice("decline", "Decline", "Records a no for these terms. The gate stays closed; nothing is authorized."),
    Choice("request_changes", "Request changes", "Sends your feedback for a revision. This is not an approval.",
           _FEEDBACK),
    Choice("dismiss", "Dismiss", "Retires this notice only. Any outstanding obligation stays open; nothing is "
           "authorized."),
)}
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


def _text(value: Any, name: str, *, limit: int = MAX_TEXT, required: bool = True) -> Optional[str]:
    """A clean string: wrong types, NUL/control bytes, whitespace-only and over-long values are refused, never
    coerced (the value is never echoed)."""
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise Invalid("invalid_request", f"{name} must be a string.")
    if "\x00" in value or any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise Invalid("invalid_request", f"{name} must not contain control characters.")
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
    if unknown or missing:
        raise Invalid("invalid_request", f"{name} has unknown fields {unknown} or lacks {missing}.")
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
    subject = _exact(slot["subject"], "subject", kind.levels, ("question",))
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
    labels = _exact(facts.get("scope_labels", {}), "scope_labels", (), kind.levels)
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
    """A row the ledger wrote: its phase, a system row under `SYSTEM_ACTOR` or a choice under an owner actor."""
    if row.get("phase") != PHASE or not isinstance(row.get("evidence"), Mapping):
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
        return facts.get("item_id"), facts.get("generation")

    def move(self, row: Mapping[str, Any], lifecycle_id: Optional[str]) -> None:
        """Take the new opaque version of the lifecycle move ``row`` records."""
        self.moved_id = str(row["id"])
        self.version = _version(str(self.proposal["id"]), lifecycle_id)
        self.versions.append(self.version)


def _entry(row: Mapping[str, Any], kind: str, **extra: Any) -> dict[str, Any]:
    actor = "owner" if row.get("actor") in OWNER_ACTORS else "factonio"
    return {"id": str(row["id"]), "kind": kind, "at": row.get("ts"), "actor": actor, **extra}


def _apply_choice(state: RequestState, row: Mapping[str, Any]) -> None:
    e = row["evidence"]
    if e.get("proposal_id") != state.proposal["id"] or e.get("version") != state.version:
        return  # never applies: another revision, or a lifecycle the claim did not see (first successor wins)
    choice = e.get("choice")
    nxt = TRANSITIONS.get(state.status, {}).get(choice) if choice in DISPOSITIONS else (
        "decided" if state.open and choice in {c.id for c in state.kind.effects} else None)
    if nxt is None:
        return
    state.status, state.quiet = nxt, nxt == "deferred"
    state.move(row, str(row["id"]))
    state.receipts.append(row)
    state.history.append(_entry(row, "choice", choice=choice))


def fold(rows: Sequence[Mapping[str, Any]], rid: str) -> Optional[RequestState]:
    """The state of request ``rid`` from its `genuine` rows in append order (others are ignored), else ``None``."""
    state: Optional[RequestState] = None
    revision = 0
    for row in rows:
        if not genuine(row) or row["evidence"].get("request_id") != rid:
            continue
        name = row.get("decision")
        if name == PROPOSAL_DECISION:
            revision += 1
            if state is not None and state.open:
                state.history.append({"id": str(state.proposal["id"]), "kind": "superseded", "at": row.get("ts"),
                                      "actor": "factonio"})
            history, receipts = (state.history, state.receipts) if state else ([], [])
            state = RequestState(rid, row, revision, receipts=receipts, history=history)
            state.move(row, None)
            state.history.append(_entry(row, "proposal", revision=revision))
        elif state is None:
            continue
        elif name == CHOICE_DECISION:
            _apply_choice(state, row)
        elif name == RETIRED_DECISION and state.open and row["evidence"].get("proposal_id") == state.proposal["id"]:
            reason = row["evidence"].get("reason")
            if reason in RETIREMENTS:
                state.status, state.quiet, state.retired = reason, False, reason
                state.move(row, str(row["id"]))
                state.history.append(_entry(row, "retired", reason=reason))
        elif name == EFFECT_DECISION:
            e = row["evidence"]
            state.history.append(_entry(row, "effect", step=e.get("step"), phase=e.get("phase"),
                                        outcome=e.get("outcome")))
    return state


@dataclass(frozen=True)
class Governing:
    """The live served inbox item a request asks about, from one inbox read (`projections.inbox.governing`)."""

    generation: Optional[str]  # the item's request key (``None``: no stable identity, so nothing can act)
    lane: str  # needs_you | handled | maintenance
    kind: str  # the inbox item kind


# A rejected round is never a dismissible notice while it is current: it stays visible until a newer round retires it.
REJECTION_ITEMS = frozenset({"review_rejection", "specialist_rejection"})


def occupied(states: Iterable[RequestState], rid: str, asks_about: tuple[Any, Any]) -> bool:
    """Whether an open question other than ``rid`` already holds the item generation ``asks_about``."""
    return any(s.id != rid and s.open and s.asks_about == asks_about for s in states)


def govern(state: RequestState, governing: Mapping[str, Governing],
           states: Iterable[RequestState] = ()) -> RequestState:
    """``state`` as the live inbox serves it now: a request that is open or can reopen (one with transitions) whose
    item is gone, has another generation or is being handled automatically (a newer round retired it) is retired as
    stale: an open one reads ``stale``, a declined one keeps its recorded no, and both keep a safe explanation and
    leave every count and action. Otherwise Dismiss is eligible only on a ``maintenance`` notice that is not a
    rejected round, and a closed request cannot reopen while another of the ledger's ``states`` holds its item."""
    if state.status not in TRANSITIONS:
        return state
    item_id, generation = state.asks_about
    item = governing.get(str(item_id))
    if item is None or item.generation is None or item.generation != generation or item.lane == "handled":
        return replace(state, status="stale" if state.open else state.status, quiet=False, retired="stale")
    return replace(state, dismissible=item.lane == "maintenance" and item.kind not in REJECTION_ITEMS,
                   occupied=not state.open and occupied(states, state.id, state.asks_about))


def counts(state: RequestState, governing: Mapping[str, Governing]) -> bool:
    """Whether the governed ``state`` is an owner count: open and asking about a needs-you item (maintenance notices,
    closed and handled work never count)."""
    item = governing.get(str(state.evidence["facts"].get("item_id")))
    return state.open and item is not None and item.lane == "needs_you"


def same_terms(state: RequestState, generation: str, digest: str) -> bool:
    """An identical proposal (same generation and terms) reconciles to the current revision: no new ask."""
    return state.evidence.get("generation") == generation and state.evidence.get("terms_digest") == digest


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


def actions(state: RequestState, audience: Optional[str] = None) -> list[dict[str, Any]]:
    """The served action descriptors: stable choice id, typed inputs, confirmation, consequence, disabled reason and,
    for an ``audience`` surface, the binding ``intent`` of an enabled choice without inputs (a choice with inputs
    binds its final inputs, so its intent cannot be served before they are typed)."""
    def intent(c: Choice, reason: Optional[str]) -> Optional[str]:
        if audience is None or reason is not None or c.inputs:
            return None
        return intent_digest(intent_terms(state, c.id, {}, audience))

    return [{"choice": c.id, "label": c.label, "consequence": c.consequence, "confirmation": c.confirmation,
             "inputs": [{"name": i.name, "label": i.label, "type": "text", "required": i.required,
                         "max_length": i.max_chars} for i in c.inputs],
             "enabled": reason is None, "disabled_reason": reason, "intent": intent(c, reason)}
            for c, reason in _served(state)]


@dataclass(frozen=True)
class ParsedChoice:
    version: str
    choice: str
    inputs: Mapping[str, Any]
    idempotency_key: str


def parse_choice(body: Any, *, keyed: bool = True) -> ParsedChoice:
    """Exactly one JSON object with ``version``, ``choice``, ``inputs`` and (``keyed``) ``idempotency_key``: arrays,
    unknown fields and wrong types are refused without coercion (input values are checked against the served choice).
    Unkeyed, it is the body of an intent preparation, which records nothing."""
    raw = _exact(body, "body", CHOICE_BODY_KEYS if keyed else CHOICE_BODY_KEYS - {"idempotency_key"})
    if not isinstance(raw["inputs"], Mapping):
        raise Invalid("invalid_request", "inputs must be a JSON object.")
    key = raw.get("idempotency_key", "") if keyed else ""
    if keyed and (not isinstance(key, str) or not 8 <= len(key) <= 128 or not key.isascii() or not key.isprintable()
                  or any(ch.isspace() for ch in key)):
        raise Invalid("invalid_request", "idempotency_key must be 8-128 printable ASCII characters, no spaces.")
    return ParsedChoice(str(_text(raw["version"], "version", limit=MAX_LABEL)),
                        str(_text(raw["choice"], "choice", limit=MAX_LABEL)), dict(raw["inputs"]), key)


def admit(state: RequestState, parsed: ParsedChoice) -> Choice:
    """The served, enabled choice ``parsed`` names on exactly the current version, with exactly its inputs.
    A version of this revision that moved on is a competing choice (``conflict``); any other is ``stale_snapshot``."""
    if state.retired is not None:
        raise Invalid("stale_snapshot", CLOSED_EXPLANATIONS[state.retired])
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


def prepared_intent(state: RequestState, parsed: ParsedChoice, audience: str) -> str:
    """The binding intent of an admitted choice with exactly its final ``inputs`` (a choice with inputs is served
    without one: its intent can only be prepared once the owner has typed them). Pure: nothing is recorded."""
    admit(state, parsed)
    return intent_digest(intent_terms(state, parsed.choice, parsed.inputs, audience))


def intent_terms(state: RequestState, choice: str, inputs: Mapping[str, Any], audience: str) -> Terms:
    """The Unit 1 binding terms of a choice: request, revision, the digest of the terms and current version."""
    digest = terms_digest({"terms": state.evidence["terms_digest"], "version": state.version})
    return Terms(state.id, state.revision, digest, choice, dict(inputs), audience)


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


def public_detail(state: RequestState, audience: Optional[str] = None) -> dict[str, Any]:
    """The full safe detail, including a closed request's safe explanation; recommendations are labelled as the
    proposer's suggestion, distinct from the trusted facts."""
    facts, proposal = state.evidence["facts"], state.evidence["proposal"]
    recommendation = None if proposal["recommendation"] is None else {
        "choice": proposal["recommendation"], "rationale": _safe(proposal["rationale"]), "source": "proposal"}
    return {**public_summary(state), "revision": state.revision, "why": _safe(facts["why"]),
            "answerer": "owner", "recommendation": recommendation,
            "alternatives": [o for o in proposal["options"] if o != proposal["recommendation"]],
            "evidence": [{"label": _safe(i["label"]), "text": _safe(i["text"]), "source": "fact"}
                         for i in facts["evidence"]],
            "actions": actions(state, audience), "explanation": _explanation(state),
            "receipts": [public_receipt(r) for r in state.receipts], "history": list(state.history),
            "execution": _execution(state), "continuation": {"state": "not_requested"}}


def _execution(state: RequestState) -> dict[str, Any]:
    """``{state}``: ``not_started`` until an effect step begins, ``executing`` while its latest step has no result,
    else that step's settled outcome. No effect choice is enabled yet, so no step is begun by a choice here."""
    steps = [e for e in state.history if e["kind"] == "effect"]
    if not steps:
        return {"state": "not_started"}
    last = steps[-1]
    return {"state": "executing" if last.get("phase") == "intent" else str(last.get("outcome"))}


EFFECT_OUTCOMES = frozenset({"confirmed", "refused", "failed", "uncertain"})


def _effect_rows(rows: Iterable[Mapping[str, Any]], receipt_id: str, step: str, phase: str) -> list[Mapping[str, Any]]:
    return [r for r in rows if r.get("decision") == EFFECT_DECISION and genuine(r)
            and r["evidence"].get("receipt_id") == receipt_id and r["evidence"].get("step") == step
            and r["evidence"].get("phase") == phase]


def effect_intent_id(rows: Iterable[Mapping[str, Any]], receipt_id: str, step: str) -> Optional[str]:
    """The id of the one intent row of a receipt's effect step (its durable per-step claim), else ``None``."""
    found = _effect_rows(rows, receipt_id, step, "intent")
    return str(found[0]["id"]) if found else None


def effect_result_id(rows: Iterable[Mapping[str, Any]], receipt_id: str, step: str) -> Optional[str]:
    found = _effect_rows(rows, receipt_id, step, "result")
    return str(found[0]["id"]) if found else None


def effect_result(rows: Iterable[Mapping[str, Any]], receipt_id: str, step: str) -> Optional[str]:
    """The settled outcome of a receipt's effect step (the first result wins), else ``None`` (not settled)."""
    found = _effect_rows(rows, receipt_id, step, "result")
    return str(found[0]["evidence"].get("outcome")) if found else None


def snapshot_version(rows: Sequence[Mapping[str, Any]]) -> str:
    """An opaque watermark of one ledger read: it changes whenever any ledger row is appended."""
    raw = f"{len(rows)}:{rows[-1]['id'] if rows else ''}"
    return "s_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]
