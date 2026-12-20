"""Owner plan review after Define (#472), pure and zero I/O: the one decision of a Workstream's review state, its
allowed choices and whether Design or Build work is admitted.

The thin shells gather the facts (`orchestrator.plan_gate` for the gate and the owner's write, `projections.plan_review`
for the read models) and act on the result; neither re-decides anything here. The review binds one exact revision:
the registered Repository and Workstream, the newest completed canonical Define Card and its run, and the SHA-256 of
the exact `spec.md` bytes. Only the newest valid ``plan_decision`` row (owner ``actor: human``, ``phase: define``,
bound to that very revision) governs it: an earlier revision, another Workstream, a generic note or a Design decision
never authorizes it.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping, NamedTuple, Optional, Sequence

PLAN_DECISION = "plan_decision"
PLAN_REVISION_DECISION = "spawn_plan_revision"
CHOICES: tuple[str, ...] = ("approve", "request_changes", "hold")
STATES: tuple[str, ...] = ("pending", "held", "revision_requested", "approved", "unavailable")
EVIDENCE_SCHEMA = 1
FEEDBACK_MAX = 4000
REQUEST_KEY_HEX = 20
REVISION_KEY_PREFIX = "plan-revision:"
DIGEST_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_STAMP_RE = re.compile(r"^- Plan approval: `(?P<id>[^`\s]+)` \(spec sha256 `(?P<digest>[0-9a-f]{64})`\)$", re.MULTILINE)
CHOICE_LABELS: dict[str, str] = {"approve": "Approve plan", "request_changes": "Request changes", "hold": "Hold"}
CHOICE_RESULTS: dict[str, str] = {"approve": "approved", "request_changes": "changes_requested", "hold": "held"}
OWNER_SURFACES = ("the Desktop Needs you review (Approve plan, Request changes or Hold), backed by the Dashboard's "
                  "`POST /plan-decision`")


class DefineFact(NamedTuple):
    """One canonical Define Card (never an Arena candidate) as the board created and ran it."""

    card_id: str
    status: str
    run_id: Optional[int]  # its newest run (the completing run of a ``done`` Card)


class PlanFacts(NamedTuple):
    """Everything the review reads, already gathered from trusted creation and completion facts."""

    workstream: str
    repo: Optional[str]  # registered slug the Workstream's start entry names (``None``: unknown)
    delivery: bool  # a delivery Workstream (never a report-only investigation)
    policy: Optional[str]  # effective ``plan_approval`` (``None``: the policy store is unreadable)
    defines: tuple[DefineFact, ...]  # canonical Define Cards, oldest first
    spec_digest: Optional[str]  # SHA-256 of the exact `spec.md` bytes (``None``: missing or unreadable)
    presentable: bool  # the shell can serve the whole public plan text (unclipped, no line withheld whole)
    decisions: tuple[Mapping[str, Any], ...] = ()  # ``plan_decision`` rows in Decision Trail append order


class Binding(NamedTuple):
    decision_id: str
    choice: str
    card_id: str
    run_id: int
    spec_digest: str
    request_key: str


def binding(row: Mapping[str, Any], facts: PlanFacts) -> Optional[Binding]:
    """The validated binding of one Trail row, else ``None``: only the owner's own ``plan_decision`` of this
    Repository and Workstream, with a complete schema-1 evidence binding, ever counts."""
    evidence = row.get("evidence")
    if row.get("decision") != PLAN_DECISION or row.get("actor") != "human" or row.get("phase") != "define" \
            or row.get("workstream") != facts.workstream or facts.repo is None or row.get("repo_slug") != facts.repo \
            or not isinstance(evidence, Mapping) or evidence.get("schema") != EVIDENCE_SCHEMA:
        return None
    run_id, digest, key = evidence.get("run_id"), evidence.get("spec_digest"), evidence.get("request_key")
    card_id, choice, decision_id = evidence.get("card_id"), evidence.get("choice"), row.get("id")
    if choice not in CHOICES or type(run_id) is not int or run_id < 1 or not isinstance(digest, str) \
            or not DIGEST_RE.match(digest) or not isinstance(card_id, str) or card_id != row.get("card_id") \
            or not isinstance(key, str) or not key or not isinstance(decision_id, str) or not decision_id \
            or evidence.get("workstream") != facts.workstream or evidence.get("repo") != facts.repo:
        return None
    return Binding(decision_id, str(choice), card_id, run_id, digest, key)


def governing(facts: PlanFacts) -> Optional[Binding]:
    """The newest valid owner decision of the Workstream (append order), whatever revision it binds."""
    found = [b for b in (binding(r, facts) for r in facts.decisions) if b is not None]
    return found[-1] if found else None


def request_key(facts: PlanFacts, card_id: str, run_id: int, digest: str, decision: Optional[Binding]) -> str:
    """The opaque key of one presented review: the Repository, Workstream, revision and governing decision, so a
    hold, a new Define run or a Specification-only edit each give a fresh key."""
    parts = ["plan_review", facts.repo, facts.workstream, card_id, run_id, digest, decision.decision_id if decision else ""]
    return "k" + hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()[:REQUEST_KEY_HEX]


def _view(state: str, facts: PlanFacts, choices: Sequence[str] = (), **kw: Any) -> dict[str, Any]:
    out = {"state": state, "spec_digest": None, "card_id": None, "run_id": None, "decision_id": None,
           "request_key": None, "choices": list(choices), "unchanged": False}
    out.update(kw)
    return out


def review(facts: PlanFacts) -> Optional[dict[str, Any]]:
    """The review of ``facts`` (``None`` when none applies: not ``ask``, an investigation, or no Define yet), as
    ``{state, spec_digest, card_id, run_id, decision_id, request_key, choices, unchanged}``.

    ``pending``: a completed revision awaits the owner (``unchanged``: a revision that came back with the very bytes
    the owner asked to change offers only another change request); ``held``: the owner held this revision (approve or
    request changes later); ``revision_requested``: the owner asked for changes and no Define run completed since
    (no choice: only retrying an undelivered revision, the identical submission, completes it); ``approved``: this exact
    revision is approved; ``unavailable``: the revision cannot be presented whole (no choice: Define must revise it).
    """
    if facts.policy == "auto" or not facts.delivery or not facts.defines:
        return None
    decision = governing(facts)
    newest = facts.defines[-1]
    if decision is not None and decision.choice == "request_changes" and not (
            newest.status == "done" and newest.run_id is not None and newest.run_id > decision.run_id):
        # Only a Define revision completed after the change request reopens review: never an edited Specification.
        return _view("revision_requested", facts, decision_id=decision.decision_id, card_id=decision.card_id,
                     run_id=decision.run_id, spec_digest=decision.spec_digest, request_key=decision.request_key)
    if newest.status != "done":
        return None
    digest = facts.spec_digest
    if facts.policy is None or facts.repo is None or newest.run_id is None or digest is None \
            or not DIGEST_RE.match(digest) or not facts.presentable:
        return _view("unavailable", facts, card_id=newest.card_id, run_id=newest.run_id,
                     spec_digest=digest if digest is not None and DIGEST_RE.match(digest) else None)
    present: dict[str, Any] = {"card_id": newest.card_id, "run_id": newest.run_id, "spec_digest": digest,
               "decision_id": decision.decision_id if decision else None,
               "request_key": request_key(facts, newest.card_id, newest.run_id, digest, decision)}
    if decision is not None and (decision.card_id, decision.run_id, decision.spec_digest) == \
            (newest.card_id, newest.run_id, digest):
        if decision.choice == "approve":
            return _view("approved", facts, **present)
        if decision.choice == "hold":
            return _view("held", facts, ("approve", "request_changes"), **present)
    unchanged = decision is not None and decision.choice == "request_changes" and decision.spec_digest == digest
    return _view("pending", facts, ("request_changes",) if unchanged else CHOICES, unchanged=unchanged, **present)


class Admission(NamedTuple):
    allowed: bool
    stamp: Optional[tuple[str, str]]  # ``(decision id, spec digest)`` of the approval admitted work carries
    refusal: Optional[str]


def admission(facts: PlanFacts, *, work: str = "Build") -> Admission:
    """Whether new Design or Build ``work`` may start now: always under ``auto``; under ``ask`` only on the approved
    current revision (stamped with that approval), else the refusal naming what to do next. An unknown policy, an
    unknown Repository binding or a missing review refuses (fail closed)."""
    if facts.policy == "auto":
        return Admission(True, None, None)
    view = review(facts)
    if view is not None and view["state"] == "approved":
        return Admission(True, (str(view["decision_id"]), str(view["spec_digest"])), None)
    return Admission(False, None, refusal(facts, view, work))


def refusal(facts: PlanFacts, view: Optional[Mapping[str, Any]], work: str) -> str:
    """The actionable refusal of ``work`` under plan ``ask`` (never names a host path or a private scenario)."""
    head = f"Plan approval is required before {work} starts on Workstream {facts.workstream!r}"
    if facts.policy is None:
        return f"{head}, and the plan approval policy cannot be read; fix config.yaml and retry. Nothing was created."
    if facts.repo is None or not facts.delivery:
        return (f"{head}: it has no reviewable Define plan. Start the work with Define (`hermes factonio start <repo> "
                "\"<request>\"` without --mode quick or --skip-define), then the owner reviews the plan. Nothing was "
                "created.")
    state = (view or {}).get("state")
    nxt = {
        None: "Define has not completed a plan yet: wait for the Define Card to finish, then the owner reviews it",
        "pending": f"the owner reviews the plan first with {OWNER_SURFACES}",
        "held": f"the owner held the plan; it waits for Approve plan or Request changes with {OWNER_SURFACES}",
        "revision_requested": "the owner requested changes: wait for the Define revision to complete, then the owner "
                              "reviews the revised plan",
        "unavailable": "the plan (spec.md) cannot be reviewed: it is missing, unreadable, empty or over 1 MiB, or a "
                       "line would have to be withheld (a private scenario reference, a secret or a control "
                       "character) or the served text clipped. Ask Define for a revision that fixes it (host paths "
                       "are fine: they show as placeholders), then the owner reviews it",
    }[state]
    return f"{head}: {nxt}. Silence is not approval; nothing was created and no Retry was spent."


def stamp_line(stamp: tuple[str, str]) -> str:
    """The ``- Plan approval:`` header line admitted Design and Build Cards carry."""
    return f"- Plan approval: `{stamp[0]}` (spec sha256 `{stamp[1]}`)\n"


def parse_stamp(body: Any) -> Optional[tuple[str, str]]:
    """The one ``(decision id, digest)`` stamp of a Card body; ``None`` when it has none or more than one."""
    matches = list(_STAMP_RE.finditer(body)) if isinstance(body, str) else []
    return (matches[0]["id"], matches[0]["digest"]) if len(matches) == 1 else None


def clean_feedback(value: Any) -> str:
    """Owner feedback of a change request: non-blank text of at most `FEEDBACK_MAX` characters after trimming, no
    NUL or control characters but newlines and tabs (``ValueError`` otherwise; nothing is coerced)."""
    if not isinstance(value, str):
        raise ValueError("feedback must be a string")
    text = value.strip()
    if not text:
        raise ValueError("feedback must be non-blank text")
    if len(text) > FEEDBACK_MAX:
        raise ValueError(f"feedback must be at most {FEEDBACK_MAX} characters after trimming")
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 0x7F for ch in text):
        raise ValueError("feedback must not contain NUL or control characters")
    return text


def decision_evidence(facts: PlanFacts, view: Mapping[str, Any], choice: str,
                      feedback: Optional[str] = None) -> dict[str, Any]:
    """The evidence of the owner's ``plan_decision`` on the presented ``view`` (its full binding)."""
    out = {"schema": EVIDENCE_SCHEMA, "repo": facts.repo, "workstream": facts.workstream, "card_id": view["card_id"],
           "run_id": view["run_id"], "spec_digest": view["spec_digest"], "request_key": view["request_key"],
           "choice": choice, "supersedes_decision_id": view.get("decision_id")}
    if feedback is not None:
        out["feedback"] = feedback
    return out


def revision_key(decision_id: str) -> str:
    """The idempotency key of the one Define revision a ``request_changes`` decision dispatches."""
    return f"{REVISION_KEY_PREFIX}{decision_id}"
