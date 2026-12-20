"""Owner plan review after Define (#472), Thin Shell: the plan gate of every Design and Build producer, of the single
Card creation point and of generic ``kanban_create`` Build / Design work.

Every decision is `metrics.plan_review`'s; this module gathers the facts (`metrics.plan_facts.load_one` over the board,
the Decision Trail, the strict policy and the confined `spec.md` read). The gate runs before a producer's first side
effect and again at `foundation.store_kanban.create_workstream_task` (registered after the pause gate), where the Card
must carry the ``- Plan approval:`` stamp of the current approval and link the content-addressed snapshot of the
approved bytes, written once there (`config.config.approved_spec`). A stamped worker's first turn reads that snapshot
once more and receives only its verified bytes, else is refused (`worker_input_hook`): queued work never receives a
silently substituted plan. The owner's write is `orchestrator.plan_decision`.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from typing import Any, Callable, Mapping, Optional

from ..config.config import list_repos, read_plugin_settings_strict, registered_entry, spec_file_path
from ..config.config.approved_spec import (
    ApprovedSpecRefused, approved_spec_path, approved_spec_valid, read_approved_spec, snapshot_approved_spec,
)
from ..config.config.plan import PlanPolicyUnavailable, resolve_plan_approval
from ..foundation.store_kanban import (StateUnknown, open_board, open_board_ro, read_task_row, resolve_kanban_db_path,
                                       task_workstream)
from ..foundation.validators import validate_workstream_slug
from ..metrics.plan_facts import load_one, trail_ro
from ..metrics.plan_review import PlanFacts, admission, parse_stamp, stamp_line
from ..projections.plan_review import presenter
from ..projections.served import RUNS_MARKER, path_markers, withholds_line
from ..projections.watermark import host_roots
from ..verification.pause import card_phase

GATED_PHASES = frozenset({"build", "design"})
OWNER_ONLY = ("Plan decisions and the plan approval policy are owner-only: they cannot be set or recorded from the "
              "factonio worker profile or a Kanban worker run.")
_REPO_LINE_RE = re.compile(r"^- Repository: `(?P<repo>[^`]+)`", re.MULTILINE)
_STAMP_PREFIX_RE = re.compile(r"^- Plan approval:", re.MULTILINE)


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
        served = presenter(host_roots(registry))  # the very line policy the review is served with
        with trail_ro() as tconn:
            if conn is not None:
                return load_one(conn, tconn, workstream, registry, settings, served)
            with open_board_ro(board) as kconn:
                return load_one(kconn, tconn, workstream, registry, settings, served)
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
    very Repository's Workstream and its approved bytes are intact. The same checks as the Card creation point
    (`plan_card_refusal`), read-only: call it before any side effect (guards, assessments, branch seeding) and under
    `kanban_spawn_lock`."""
    if _auto_everywhere():
        return ""
    try:
        facts, _, text = read_plan(workstream, conn, board)
    except PlanStoreUnavailable as exc:
        raise PlanApprovalRequired(f"Plan approval cannot be checked: {exc}. Nothing was created.") from None
    # The Workstream's own Repository governs (as at the Card creation point), never a substituted ``repo``.
    governing = _policy(_registered(facts.repo)) if facts.repo is not None else _policy(repo)
    if governing == "auto" and _policy(repo) == "auto":
        return ""
    if facts.repo is not None and facts.repo != str(repo.get("slug")):
        raise PlanApprovalRequired(f"Workstream {workstream!r} was started on Repository {facts.repo!r}, not "
                                   f"{repo.get('slug')!r}: plan approval never transfers. Nothing was created.")
    verdict = admission(facts, work=work)
    if not verdict.allowed or verdict.stamp is None:
        raise PlanApprovalRequired(verdict.refusal or "Plan approval is required. Nothing was created.")
    refused = _approved_bytes_refusal(workstream, verdict.stamp[1], text)
    if refused is not None:
        raise PlanApprovalRequired(f"{refused}. Nothing was created.")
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


def _work_repo(facts: Optional[PlanFacts], body: Any) -> Optional[dict[str, Any]]:
    """The Repository whose policy governs Design or Build work: its Workstream's start entry, else (no Workstream, or
    its first Card, created before that entry commits) the ``- Repository:`` line of its ``body``."""
    if facts is not None and facts.repo is not None:
        return _registered(facts.repo)
    found = _REPO_LINE_RE.search(str(body or ""))
    return _registered(found["repo"]) if found else None


def plan_card_refusal(conn: Any, workstream: str, card: Mapping[str, Any]) -> Optional[str]:
    """Why the Card creation point refuses a Design or Build ``card`` under plan ``ask`` (``None``: it may exist):
    without the approved current revision, or without exactly its ``- Plan approval:`` stamp."""
    if card_phase(dict(card)) not in GATED_PHASES:
        return None
    facts, _, text = read_plan(workstream, conn)
    if _policy(_work_repo(facts, card.get("body"))) == "auto":
        return None
    verdict = admission(facts, work="Design" if card_phase(dict(card)) == "design" else "Build")
    if not verdict.allowed:
        return verdict.refusal
    if verdict.stamp is None or parse_stamp(card.get("body")) != verdict.stamp:
        return (f"the Card does not carry the current plan approval of workstream {workstream!r}: create it through "
                "factonio_spawn_build / factonio_spawn_design, which stamp the approved revision")
    return _approved_input_refusal(workstream, verdict.stamp[1], text, card.get("body"))


def _approved_input_refusal(workstream: str, digest: str, text: Optional[str], body: Any) -> Optional[str]:
    """Admitted work reads only the approved bytes: the Card may not link the mutable `spec.md`, and the approved
    snapshot its `spec_link` names is written once from this very read and verified (a tampered one refuses)."""
    if f"`{spec_file_path(workstream)}`" in str(body or ""):
        return (f"the Card links the mutable spec.md of workstream {workstream!r}, not its approved Specification "
                "snapshot: create it through factonio_spawn_build / factonio_spawn_design")
    try:
        snapshot_approved_spec(workstream, digest, (text or "").encode("utf-8"))
    except (OSError, ValueError) as exc:
        return str(exc)
    return None


def _approved_bytes_refusal(workstream: str, digest: str, text: Optional[str]) -> Optional[str]:
    """Why the approved bytes of ``digest`` cannot back new work, checked without writing (`require_admission`): the
    plan read now must be exactly those bytes, and an existing snapshot must verify (a first use writes it later, at
    the Card creation point)."""
    if text is None or hashlib.sha256(text.encode("utf-8")).hexdigest() != digest:
        return "the approved Specification bytes do not match the approved digest"
    if os.path.lexists(approved_spec_path(workstream, digest)) and not approved_spec_valid(workstream, digest):
        return (f"the approved Specification snapshot of workstream {workstream!r} does not match its approved digest "
                "(remove the snapshot to let the next admission rewrite it)")
    return None


CardGate = Callable[[Any, str, Optional[str], Mapping[str, Any], bool], Optional[str]]


def after_pause(pause_gate: CardGate) -> CardGate:
    """The registered Card creation gate: ``pause_gate`` first, then the plan gate (`card_refusal`)."""
    def gate(conn: Any, workstream: str, resume_of: Optional[str], card: Mapping[str, Any],
             pause_hold: bool = False) -> Optional[str]:
        return pause_gate(conn, workstream, resume_of, card, pause_hold) or card_refusal(conn, workstream, resume_of,
                                                                                         card)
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


def _auto_everywhere() -> bool:
    """Whether plan ``auto`` governs the global level and every registered Repository (no work can need a plan)."""
    return _policy(None) == "auto" and all(_policy(r) == "auto" for r in list_repos().values() if isinstance(r, Mapping))


def _generic_repo(args: Mapping[str, Any], workstream: Any) -> Optional[dict[str, Any]]:
    """The registered Repository of generic work (`_work_repo`; ``None``: it cannot be told)."""
    try:
        slug: Optional[str] = validate_workstream_slug(workstream)
    except (ValueError, TypeError):
        slug = None  # no usable Workstream: the body alone can name the Repository
    facts = read_plan(slug, board=args.get("board"))[0] if slug is not None else None
    return _work_repo(facts, args.get("body"))


def generic_create_refusal(args: Any, env_workstream: Optional[str]) -> Optional[str]:
    """Why a generic ``kanban_create`` of Factonio Build or Design work is refused (``None``: allowed): under plan
    ``ask`` it is never an alternate unchecked route. Under ``auto`` everywhere nothing changes; otherwise the policy of
    its Repository decides, and a ``factonio:*`` Build or Design skill whose Repository or policy cannot be told is
    refused (fail closed). Unrelated Hermes tasks (no Factonio skill, no Factonio Repository) pass."""
    if not isinstance(args, Mapping):
        return None
    raw = args.get("skills")
    skills = {str(s).strip().lower() for s in raw} if isinstance(raw, (list, tuple)) else set()
    if card_phase({"skills": sorted(skills), "title": args.get("title")}) not in GATED_PHASES:
        return None
    factonio = any(skill.startswith("factonio:") for skill in skills)  # a Build / Design skill, legacy ones too
    try:
        if _auto_everywhere():
            return None
        repo = _generic_repo(args, args.get("tenant") or args.get("workstream") or env_workstream)
        if repo is None:
            return GENERIC_CREATE_GUIDANCE if factonio else None
        return GENERIC_CREATE_GUIDANCE if _policy(repo) != "auto" else None
    except (ValueError, PlanStoreUnavailable, TypeError, OSError):  # PlanApprovalRequired: an unreadable policy
        return GENERIC_CREATE_GUIDANCE if factonio else None


# --- the worker-input boundary of stamped Design and Build work -----------------------------------------------------


def approved_worker_input(card: Mapping[str, Any]) -> Optional[tuple[str, str]]:
    """``(digest, text)`` of the verified approved Specification a Design or Build ``card`` works from (``None``: it
    carries no plan approval stamp, plan ``auto``): one confined read of its stamped snapshot (`read_approved_spec`).
    ``ValueError`` when the snapshot is missing, symlinked or not the stamped bytes, or the stamp is malformed; never
    `spec.md`."""
    if card_phase(dict(card)) not in GATED_PHASES:
        return None
    body = str(card.get("body") or "")
    stamp = parse_stamp(body)
    if stamp is None:
        if _STAMP_PREFIX_RE.search(body):
            raise ApprovedSpecRefused("the Card's plan approval stamp does not parse")
        return None
    return stamp[1], read_approved_spec(task_workstream(card), stamp[1]).decode("utf-8")


def _block_card(card_id: str, reason: str) -> None:
    """Park the refused Card for the owner (best effort: the turn is refused regardless)."""
    from hermes_cli import kanban_db as kb

    try:
        with open_board(None) as conn:
            kb.block_task(conn, card_id, reason=reason, kind="needs_input")
    except (sqlite3.Error, OSError, ValueError, StateUnknown):
        pass


def worker_input_hook(**kwargs: Any) -> Optional[dict[str, str]]:
    """``pre_llm_call``: on the first turn of a Kanban worker (never a subagent's or a later turn, so running work is
    never cancelled), a stamped Design or Build Card receives exactly the approved bytes it was admitted with, verified
    now; a missing, symlinked or changed snapshot refuses the turn and blocks the Card for the owner."""
    card_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    if not card_id or not kwargs.get("is_first_turn") or kwargs.get("parent_session_id"):
        return None
    try:
        card = read_task_row(resolve_kanban_db_path(None), card_id, "id, title, body, skills, tenant AS workstream")
        if card is None:
            raise ApprovedSpecRefused(f"Card {card_id} is not on the board")
        verified = approved_worker_input(card)
    except Exception as exc:  # fail closed: Hermes skips a raising hook, which would hand over unverified input
        reason = (f"Plan approval: the approved Specification of this Card cannot be verified ({exc}). It was not "
                  "used and spec.md is never a substitute. Remove the bad snapshot (the next admitted Card rewrites it "
                  "from the approved bytes), then unblock this Card.")
        _block_card(card_id, reason)
        return {"action": "block", "message": reason}
    if verified is None:
        return None
    digest, text = verified
    return {"context": (f"## Approved Specification (verified)\nFactonio read the approved Specification snapshot this "
                        f"Card links and verified its SHA-256 `{digest}` against the Card's plan approval stamp. Work "
                        "from exactly this text; never from spec.md.\n\n<approved-specification>\n"
                        f"{text}\n</approved-specification>")}
