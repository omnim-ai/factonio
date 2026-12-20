"""The owner's plan decision after Define (#472), Thin Shell of `metrics.plan_review`: one ``plan_decision`` Decision
Trail row on exactly the served review and, for ``request_changes``, its one Define revision (keyed by the decision).

The write serializes with board spawning under `kanban_spawn_lock` and re-checks the presented revision inside the
Trail append transaction (`log_decision_once`), so of concurrent choices at most one wins. The decision commits before
the revision dispatch; an interrupted dispatch is `RevisionPending`, completed once by the identical retry. Approval
never starts Design or Build: it only makes the ordinary next step eligible.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import PLUGIN_ID, WORKER_PROFILE, in_worker_context, kanban_spawn_lock
from ..config.config.plan import spec_input
from ..foundation.store_kanban import (
    create_workstream_task, find_idempotent_task, open_board, preflight_card_creation, read_task_row,
    resolve_kanban_db_path, state_unknown_boundary,
)
from ..foundation.validators import validate_workstream_slug
from ..metrics.plan_facts import plan_rows
from ..metrics.plan_review import (
    CHOICE_LABELS, CHOICE_RESULTS, CHOICES, DIGEST_RE, PLAN_DECISION, PLAN_REVISION_DECISION, Binding, PlanFacts,
    binding, clean_feedback, decision_evidence, governing, review, revision_key,
)
from ..trail import log_decision_once, record_transition
from .common import facade, phase_model_kwargs
from .plan_gate import OWNER_ONLY, feedback_unsafe, read_plan

FEEDBACK_HEADING = "## Owner Plan Feedback (revision requested)"
_TITLE_TAG_RE = re.compile(r"^(?:\s*\[(?:define|arena:[^\]]*)\])+\s*", re.IGNORECASE)
_REVISION_SUFFIX = " (plan revision)"
PIN_MAX_CHARS = 200
UNSAFE_FEEDBACK = "feedback must not name private verification scenarios, host paths or terminal control characters"
UNDECIDABLE = {  # the states that offer no choice, and what the owner does instead
    "unavailable": "this plan cannot be reviewed (missing, unreadable, over 1 MiB, or a line would have to be withheld "
                   "or the text clipped): ask Define for a revision, then review the revised plan",
    "revision_requested": "changes were requested on this plan: no choice is offered until the Define revision "
                          "completes (an undelivered revision is retried with the identical change request)",
}


class PlanDecisionConflict(ValueError):
    """The presented review is no longer current (a stale page, a competing choice, a changed plan or policy) or the
    choice was already recorded for it; nothing was recorded (HTTP ``409``)."""


class RevisionPending(RuntimeError):
    """The owner's ``request_changes`` is recorded but its Define revision is not delivered yet (HTTP ``503``):
    retrying the identical submission completes the missing dispatch once."""

    def __init__(self, decision_id: str, message: str) -> None:
        super().__init__(message)
        self.decision_id = decision_id


def _owner_only() -> None:
    if in_worker_context():
        raise PermissionError(OWNER_ONLY)


def _text_pin(args: Mapping[str, Any], name: str) -> None:
    value = args[name]
    if not isinstance(value, str) or not value.strip() or len(value) > PIN_MAX_CHARS \
            or any(ord(c) < 32 or 0x7F <= ord(c) < 0xA0 or 0xD800 <= ord(c) < 0xE000 for c in value):
        raise ValueError(f"{name} must be the non-blank text the review served")


def plan_pins(args: Mapping[str, Any]) -> dict[str, Any]:
    """The validated pins of one plan decision, shared by every caller (``ValueError`` on anything else, never echoing
    a submitted value; nothing is coerced): ``repo``, ``workstream``, ``card_id``, ``expected_run_id``,
    ``spec_digest``, ``request_key``, ``choice`` and, for ``request_changes`` only, safe ``feedback``."""
    validate_workstream_slug(args["workstream"])
    for name in ("repo", "card_id", "request_key"):
        _text_pin(args, name)
    if type(args["expected_run_id"]) is not int or args["expected_run_id"] < 1:
        raise ValueError("expected_run_id must be a positive integer (the reviewed Define run)")
    if not isinstance(args["spec_digest"], str) or not DIGEST_RE.match(args["spec_digest"]):
        raise ValueError("spec_digest must be the lowercase SHA-256 the review served")
    if not isinstance(args["choice"], str) or args["choice"] not in CHOICES:
        raise ValueError(f"choice must be one of {', '.join(CHOICES)}")
    feedback = args.get("feedback")
    if (args["choice"] == "request_changes") != (feedback is not None):
        raise ValueError("feedback is required for request_changes and refused for any other choice")
    text = None if feedback is None else clean_feedback(feedback)
    if text is not None and feedback_unsafe(text):
        raise ValueError(UNSAFE_FEEDBACK)
    return {**args, "feedback": text}


def _matches(view: Optional[Mapping[str, Any]], pins: Mapping[str, Any]) -> bool:
    return view is not None and (view["card_id"], view["run_id"], view["spec_digest"], view["request_key"]) == (
        pins["card_id"], pins["expected_run_id"], pins["spec_digest"], pins["request_key"])


def _settled_replay(facts: PlanFacts, pins: Mapping[str, Any]) -> Optional[Binding]:
    """The governing decision when it already answered exactly this presented review (``request_key``)."""
    decision = governing(facts)
    return decision if decision is not None and decision.request_key == pins["request_key"] else None


def _in_txn_check(facts: PlanFacts, view: Mapping[str, Any], pins: Mapping[str, Any]) -> Any:
    """`log_decision_once`'s check under the Trail write lock: the newest decision and the `spec.md` bytes must
    still be the presented ones; a decision recorded meanwhile for this very request is returned (replay)."""
    def existing(conn: sqlite3.Connection) -> Optional[str]:
        rows = [r for r in plan_rows(conn, [facts.workstream])[facts.workstream] if r.get("decision") == PLAN_DECISION]
        newest = next((b for b in reversed([binding(r, facts) for r in rows]) if b is not None), None)
        if newest is not None and newest.request_key == pins["request_key"]:
            return newest.decision_id
        if (newest.decision_id if newest else None) != view["decision_id"] or spec_input(facts.workstream)[1] \
                != view["spec_digest"]:
            raise PlanDecisionConflict("the plan changed while the decision was being recorded: review it again")
        return None
    return existing


def record_plan_decision(args: Mapping[str, Any], *, board: Optional[str] = None) -> dict[str, Any]:
    """Record the owner's one ``plan_decision`` on exactly the served review ``args`` pins (``repo``,
    ``workstream``, ``card_id``, ``expected_run_id``, ``spec_digest``, ``request_key``, ``choice``, ``feedback``) and,
    for ``request_changes``, dispatch its one Define revision (keyed by the decision id). Owner-only
    (`PermissionError`); `PlanDecisionConflict` (stale or settled), ``ValueError`` (invalid), `PlanStoreUnavailable`,
    `RevisionPending` (recorded, revision not delivered: retry the identical submission). Never starts Design or
    Build: approval only makes the ordinary next step eligible."""
    _owner_only()
    pins = plan_pins(args)
    if facade().get_repo(pins["repo"]) is None:
        raise LookupError(f"Repository {pins['repo']!r} is not registered")
    with state_unknown_boundary(pins["workstream"]), kanban_spawn_lock(resolve_kanban_db_path(board)):
        facts, view, _ = read_plan(pins["workstream"], board=board)
        if facts.defines == ():
            raise LookupError(f"Workstream {pins['workstream']!r} has no plan to review")
        settled = _settled_replay(facts, pins)
        if settled is not None:
            return _replayed(facts, settled, pins, board)
        if view is not None and view["state"] in UNDECIDABLE:
            raise PlanDecisionConflict(UNDECIDABLE[view["state"]])
        if facts.repo != pins["repo"] or not _matches(view, pins) or view is None:
            raise PlanDecisionConflict("this review is no longer current (a newer plan, policy or decision replaced "
                                       "it): reload the review and decide again")
        if pins["choice"] not in view["choices"]:
            raise PlanDecisionConflict(f"{CHOICE_LABELS[pins['choice']]} is not available on this review "
                                       f"({view['state']}{', unchanged revision' if view['unchanged'] else ''})")
        if pins["choice"] == "request_changes":
            preflight_card_creation(facts.workstream, board)  # a paused or unknown Workstream: nothing is recorded
        row, status = log_decision_once(
            PLAN_DECISION, existing=_in_txn_check(facts, view, pins), workstream=facts.workstream,
            repo_slug=facts.repo, phase="define", card_id=view["card_id"], actor="human",
            why=f"Owner {CHOICE_LABELS[pins['choice']].lower()} on Define Card {view['card_id']} run {view['run_id']}",
            evidence=decision_evidence(facts, view, pins["choice"], pins["feedback"]),
            result=CHOICE_RESULTS[pins["choice"]])
        if status != "written":
            facts, _, _ = read_plan(pins["workstream"], board=board)
            settled = _settled_replay(facts, pins)
            if settled is None:
                raise PlanDecisionConflict("the decision could not be confirmed: reload the review")
            return _replayed(facts, settled, pins, board)
        revision = _revision(facts, str(row["id"]), view["card_id"], pins["feedback"], board) \
            if pins["choice"] == "request_changes" else None
    return _result(facts, pins["choice"], str(row["id"]), view["spec_digest"], revision)


def _recoverable(facts: PlanFacts, settled: Binding, pins: Mapping[str, Any]) -> Optional[str]:
    """The stored feedback of ``settled`` when ``pins`` may complete its interrupted Define revision, else ``None``:
    plan ``ask`` still governs, ``settled`` is the Workstream's governing ``request_changes`` still awaiting its
    revision (`review` ``revision_requested``), and the submission is exactly its committed binding (Repository,
    Define Card, run, digest, request key, choice and normalized feedback), never a freshly presented key."""
    view = review(facts)
    row = next((r for r in facts.decisions if r.get("id") == settled.decision_id), {})
    stored = (row.get("evidence") or {}).get("feedback")
    if facts.policy != "ask" or view is None or view["state"] != "revision_requested" \
            or view["decision_id"] != settled.decision_id or settled.choice != "request_changes" \
            or not isinstance(stored, str):
        return None
    committed = (facts.repo, settled.card_id, settled.run_id, settled.spec_digest, settled.request_key,
                 settled.choice, stored)
    submitted = (pins["repo"], pins["card_id"], pins["expected_run_id"], pins["spec_digest"], pins["request_key"],
                 pins["choice"], pins["feedback"])
    return stored if committed == submitted else None


def _replayed(facts: PlanFacts, settled: Binding, pins: Mapping[str, Any], board: Optional[str]) -> dict[str, Any]:
    """A repeat of an already recorded choice: only the identical, still eligible ``request_changes``
    (`_recoverable`) whose revision is still missing completes that dispatch (``201``, the same decision); every other
    repeat is ``409`` with no second effect."""
    stored = _recoverable(facts, settled, pins)
    if stored is not None and find_idempotent_task(resolve_kanban_db_path(board), revision_key(settled.decision_id)) \
            is None:
        revision = _revision(facts, settled.decision_id, settled.card_id, stored, board)
        return _result(facts, settled.choice, settled.decision_id, settled.spec_digest, revision)
    raise PlanDecisionConflict(f"the owner already decided this review ({CHOICE_LABELS[settled.choice]}, "
                               f"{settled.decision_id}); it is decided once")


def _result(facts: PlanFacts, choice: str, decision_id: str, digest: str, revision: Optional[str]) -> dict[str, Any]:
    message = {
        "approve": "Plan approved for this revision. Tell the Workstream's session to continue: Design (when it "
                   "applies) or Build may now start; nothing has started yet.",
        "request_changes": f"Changes requested. Define revision {revision} received your feedback; Design and Build "
                           "stay gated until you review the revised plan.",
        "hold": "Plan held. It waits for Approve plan or Request changes; nothing starts and the Workstream is not "
                "paused.",
    }[choice]
    return {"ok": True, "choice": choice, "workstream": facts.workstream, "spec_digest": digest,
            "decision_id": decision_id, "revision_card_id": revision, "message": message}


def _revision_body(source: Mapping[str, Any], feedback: str, decision_id: str) -> str:
    body = str(source.get("body") or "")
    head = body.split(f"\n{FEEDBACK_HEADING}", 1)[0].rstrip()
    return (f"{head}\n\n{FEEDBACK_HEADING}\n"
            f"The owner reviewed this plan (decision `{decision_id}`) and requested changes before any Design or "
            f"Build. Revise the Specification in place to address this feedback, keep everything else the request "
            f"asks for, and complete the Card as usual; the owner reviews the revised plan next.\n\n{feedback}\n")


def _revision(facts: PlanFacts, decision_id: str, card_id: str, feedback: str, board: Optional[str]) -> str:
    """The one Define revision of ``decision_id`` (idempotent by its key), created through the normal Card creation
    point with the reviewed Card's request and routing, and read back; `RevisionPending` when it cannot be."""
    db, key = resolve_kanban_db_path(board), revision_key(decision_id)
    try:
        found = find_idempotent_task(db, key)
        if found is not None:
            return found
        source = read_task_row(db, card_id, "id, title, body, session_id, workspace_path")
        repo = facade().get_repo(str(facts.repo))
        if source is None or repo is None:
            raise ValueError("the reviewed Define Card or its Repository is gone")
        title = _TITLE_TAG_RE.sub("", str(source.get("title") or "")).removesuffix(_REVISION_SUFFIX).strip()
        model, session = phase_model_kwargs("define", str(repo["slug"])), source.get("session_id") or None
        with open_board(board) as conn:
            task_id = create_workstream_task(
                conn, title=f"[define] {title}"[:104] + _REVISION_SUFFIX, body=_revision_body(source, feedback,
                                                                                             decision_id),
                assignee=WORKER_PROFILE, created_by=PLUGIN_ID, workspace_kind="dir",
                workspace_path=str(repo["path"]), project_id="", workstream=facts.workstream, idempotency_key=key,
                skills=["factonio:define"], model_override=model["model_override"],
                provider_override=model["provider_override"], reasoning_effort=model["reasoning_effort"],
                goal_mode=True, session_id=session, board=board, completion_contract="local-only")
            facade().auto_subscribe_task(conn, task_id, session_id=session)
        record_transition(PLAN_REVISION_DECISION, workstream=facts.workstream, repo_slug=facts.repo, phase="define",
                          card_id=task_id, why="Owner requested plan changes",
                          evidence={"decision_id": decision_id, "reviewed_card_id": card_id}, result="spawned")
        if find_idempotent_task(db, key) != task_id:
            raise ValueError("the Define revision could not be read back")
        return task_id
    except Exception as exc:  # any failure after the commit: the decision stands, the dispatch is retried
        raise RevisionPending(decision_id, f"Changes were recorded as decision {decision_id}, but the Define revision "
                                           "was not delivered. Retry the same submission to complete it once.") \
            from exc
