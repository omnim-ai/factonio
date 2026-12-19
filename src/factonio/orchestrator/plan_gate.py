"""Owner plan review after Define (#472), Thin Shell: the plan gate of every Design and Build producer, of the single
Card creation point and of generic ``kanban_create`` Build / Design work.

Every decision is `metrics.plan_review`'s; this module gathers the facts (`metrics.plan_facts.load_one` over the board,
the Decision Trail, the strict policy and the confined `spec.md` read). The gate runs before a producer's first side
effect and again at `foundation.store_kanban.create_workstream_task` (registered after the pause gate), where the Card
must carry the ``- Plan approval:`` stamp of the current approval: queued work never receives a silently substituted
plan. The owner's write is `orchestrator.plan_decision`.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Callable, Mapping, Optional

from ..config.config import list_repos, read_plugin_settings_strict, registered_entry
from ..config.config.plan import PlanPolicyUnavailable, resolve_plan_approval
from ..foundation.store_kanban import StateUnknown, open_board_ro
from ..foundation.validators import validate_workstream_slug
from ..metrics.plan_facts import load_one, trail_ro
from ..metrics.plan_review import PlanFacts, admission, parse_stamp, stamp_line
from ..projections.served import RUNS_MARKER, path_markers, plan_presentable, withholds_line
from ..verification.pause import card_phase

GATED_PHASES = frozenset({"build", "design"})
OWNER_ONLY = ("Plan decisions and the plan approval policy are owner-only: they cannot be set or recorded from the "
              "factonio worker profile or a Kanban worker run.")
_REPO_LINE_RE = re.compile(r"^- Repository: `(?P<repo>[^`]+)`", re.MULTILINE)


class PlanApprovalRequired(ValueError):
    """Design or Build work refused under plan ``ask``; nothing was created, seeded or spent."""


class PlanStoreUnavailable(RuntimeError):
    """A store the decision reads is unreadable; nothing was recorded (HTTP ``503``)."""


def read_plan(workstream: str, conn: Any = None, board: Optional[str] = None
              ) -> tuple[PlanFacts, Optional[dict[str, Any]], Optional[str]]:
    """``(facts, review, spec text)`` of ``workstream`` read now, on the lent board ``conn`` or a fresh read-only one
    of ``board``; `PlanStoreUnavailable` when a store cannot be read (never a guessed state)."""
    try:
        registry = list_repos()
        settings = read_plugin_settings_strict()
        with trail_ro() as tconn:
            if conn is not None:
                return load_one(conn, tconn, workstream, registry, settings, plan_presentable)
            with open_board_ro(board) as kconn:
                return load_one(kconn, tconn, workstream, registry, settings, plan_presentable)
    except (sqlite3.Error, OSError, ValueError, StateUnknown) as exc:
        raise PlanStoreUnavailable(f"the plan review of workstream {workstream!r} cannot be read ({exc})") from None


def feedback_unsafe(text: str) -> bool:
    """Whether owner feedback names a private verification scenario, a host path or a terminal control sequence on any
    line (the served-text line policy): it is refused, never stored or shown."""
    markers = path_markers([RUNS_MARKER])
    return any(withholds_line(line, markers, host_paths=True) for line in text.split("\n"))


def _policy(repo: Optional[Mapping[str, Any]]) -> str:
    """The effective ``plan_approval`` of ``repo`` (``None``: an unknown Repository, so the global level decides)."""
    try:
        return resolve_plan_approval(repo)[0]
    except PlanPolicyUnavailable as exc:
        raise PlanApprovalRequired(f"{exc}; fix config.yaml and retry. Nothing was created.") from None


def require_admission(repo: Mapping[str, Any], workstream: str, *, work: str, board: Optional[str] = None,
                      conn: Any = None) -> str:
    """The ``- Plan approval:`` stamp line new ``work`` (``Design`` / ``Build``) on ``repo`` carries, ``""`` under
    plan ``auto``; `PlanApprovalRequired` (nothing created) unless the owner approved the current revision of this
    very Repository's Workstream. Call it before any side effect and under `kanban_spawn_lock`."""
    if _policy(repo) == "auto":
        return ""
    try:
        facts, _, _ = read_plan(workstream, conn, board)
    except PlanStoreUnavailable as exc:
        raise PlanApprovalRequired(f"Plan approval cannot be checked: {exc}. Nothing was created.") from None
    if facts.repo is not None and facts.repo != str(repo.get("slug")):
        raise PlanApprovalRequired(f"Workstream {workstream!r} was started on Repository {facts.repo!r}, not "
                                   f"{repo.get('slug')!r}: plan approval never transfers. Nothing was created.")
    verdict = admission(facts, work=work)
    if not verdict.allowed or verdict.stamp is None:
        raise PlanApprovalRequired(verdict.refusal or "Plan approval is required. Nothing was created.")
    return stamp_line(verdict.stamp)


def require_direct_start_allowed(repo: Mapping[str, Any], workstream: str) -> None:
    """A quick or skip-Define start builds without a reviewable plan: refused under plan ``ask`` before anything."""
    if _policy(repo) == "ask":
        raise PlanApprovalRequired(
            f"Repository {repo.get('slug')!r} requires plan approval, so a quick or skip-Define start cannot build "
            f"Workstream {workstream!r} directly: start it with Define (`hermes factonio start <repo> \"<request>\"` "
            "without --mode quick or --skip-define); the owner then reviews the plan before Design or Build. Nothing "
            "was created.")


def _registered(needle: Optional[str]) -> Optional[dict[str, Any]]:
    """The registered entry named exactly by slug or ``owner/repo`` (read now; never a producer's patched seam)."""
    return registered_entry(list_repos(), needle.strip().lower()) if needle and needle.strip() else None


def _card_repo(facts: PlanFacts, card: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The Repository whose policy governs a Card: the Workstream's start entry, else (its first Card, created before
    that entry commits) the one the producer stamped in the body."""
    if facts.repo is not None:
        return _registered(facts.repo)
    found = _REPO_LINE_RE.search(str(card.get("body") or ""))
    return _registered(found["repo"]) if found else None


def plan_card_refusal(conn: Any, workstream: str, card: Mapping[str, Any]) -> Optional[str]:
    """Why the Card creation point refuses a Design or Build ``card`` under plan ``ask`` (``None``: it may exist):
    without the approved current revision, or without exactly its ``- Plan approval:`` stamp."""
    if card_phase(dict(card)) not in GATED_PHASES:
        return None
    facts, _, _ = read_plan(workstream, conn)
    if _policy(_card_repo(facts, card)) == "auto":
        return None
    verdict = admission(facts, work="Design" if card_phase(dict(card)) == "design" else "Build")
    if not verdict.allowed:
        return verdict.refusal
    if parse_stamp(card.get("body")) != verdict.stamp:
        return (f"the Card does not carry the current plan approval of workstream {workstream!r}: create it through "
                "factonio_spawn_build / factonio_spawn_design, which stamp the approved revision")
    return None


CardGate = Callable[[Any, str, Optional[str], Optional[Mapping[str, Any]]], Optional[str]]


def after_pause(pause_gate: CardGate) -> CardGate:
    """The registered Card creation gate: ``pause_gate`` first, then the plan gate (`card_refusal`)."""
    def gate(conn: Any, workstream: str, resume_of: Optional[str], card: Optional[Mapping[str, Any]] = None
             ) -> Optional[str]:
        return pause_gate(conn, workstream, resume_of, card) or card_refusal(conn, workstream, resume_of, card)
    return gate


def card_refusal(conn: Any, workstream: str, resume_of: Optional[str], card: Optional[Mapping[str, Any]] = None
                 ) -> Optional[str]:
    """The plan gate of the single Card creation point, registered after the pause gate (`register`): a resumed
    Verify Card is the pause gate's alone; a store that cannot be read refuses."""
    if resume_of is not None:
        return None
    try:
        return plan_card_refusal(conn, workstream, card or {})
    except PlanApprovalRequired as exc:
        return str(exc)
    except PlanStoreUnavailable as exc:
        return f"plan approval cannot be checked: {exc}"


# --- generic Kanban creation of Factonio Build / Design work ------------------------------------------------------

GENERIC_CREATE_GUIDANCE = ("Create Factonio Build work with factonio_spawn_build and Design work with "
                           "factonio_spawn_design: they check the owner's plan approval, which a generic kanban_create "
                           "never does. Nothing was created.")


def generic_create_refusal(args: Any, env_workstream: Optional[str]) -> Optional[str]:
    """Why a generic ``kanban_create`` of Factonio Build or Design work is refused (``None``: allowed): under plan
    ``ask`` it is never an alternate unchecked route; a ``factonio:*`` Build or Design skill whose Repository or policy
    cannot be told falls back to the global policy. Unrelated Hermes tasks (no Factonio skill, no Factonio Workstream)
    pass."""
    if not isinstance(args, Mapping):
        return None
    raw = args.get("skills")
    skills = {str(s).strip().lower() for s in raw} if isinstance(raw, (list, tuple)) else set()
    if card_phase({"skills": sorted(skills), "title": args.get("title")}) not in GATED_PHASES:
        return None
    factonio = any(skill.startswith("factonio:") for skill in skills)  # a Build / Design skill, legacy ones too
    workstream = args.get("tenant") or args.get("workstream") or env_workstream
    try:
        facts, _, _ = read_plan(validate_workstream_slug(workstream), board=args.get("board"))
        repo = _registered(facts.repo)
        if repo is None and not factonio:
            return None
        return GENERIC_CREATE_GUIDANCE if _policy(repo) != "auto" else None
    except (ValueError, PlanStoreUnavailable, TypeError):  # PlanApprovalRequired: an unreadable policy
        return GENERIC_CREATE_GUIDANCE if factonio else None
