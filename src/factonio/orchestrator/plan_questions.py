"""The terms of a completed plan or Design, read again before an answer or a revision."""

from __future__ import annotations

from typing import Any

from ..arena.arena.manifests import runs_root
from ..config.config import live_plan_approval
from ..foundation.run_files import scan_scenarios
from ..foundation.validators import safe_workstream_dirname
from ..foundation.vocabulary import StateUnknown
from ..projections.plan_source import plan_excerpt
from ..verification.define_outputs import references_scenarios
from ..verification.plan_review import (
    APPROVE, ASK, AWAITING, CHOICE_EFFECTS, HELD, HOLD, REQUEST_CHANGES, PlanRefused, PlanUnavailable,
    Producer, feedback_failure, plan_state, review_command,
)
from .plan_design import current_design
from .common import facade


def review_stamp(stream: str) -> tuple[Any, ...]:
    """Cheap local invalidation only. Answers and actions always read the actual bytes."""
    from ..config.config import repos_store_path
    from ..foundation.store_kanban import open_board_ro, KANBAN_WORKSTREAM_COLUMN

    run = runs_root() / safe_workstream_dirname(stream)
    files = [repos_store_path(), run / "spec.md", run / "acceptance.md", run / "holdout", run / "designs"]
    with open_board_ro() as conn:
        cards = tuple(tuple(row) for row in conn.execute(
            f"SELECT id, status, length(body), (SELECT max(id) FROM task_runs WHERE task_id=tasks.id) "
            f"FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN}=? "
            "AND (skills LIKE '%factonio:define%' OR skills LIKE '%factonio:design%') ORDER BY rowid", (stream,)))
    stamp: list[Any] = [run, cards]
    for path in files:
        try:
            info = path.lstat()
            stamp.append((path, info.st_ctime_ns, info.st_ino))
            if path == run / "holdout" and path.is_symlink():
                stamp.append(path.stat().st_ctime_ns)
            if path.is_relative_to(run / "designs") and not path.is_symlink() and path.is_dir():
                files.extend(sorted(path.iterdir()))
        except FileNotFoundError:
            stamp.append(None)
    return tuple(stamp)


def check_note(stream: str, note: str, *, exact: bool) -> None:
    """A worker reads the owner's note, so it never names what that worker is checked against. ``exact``: it is handed on
    as written, so what the record would replace is refused instead."""
    if not note or stream.startswith("repo:"):
        return
    if exact and (failure := feedback_failure(note)):
        raise ValueError(failure)
    directory = runs_root() / safe_workstream_dirname(stream) / "holdout"
    if references_scenarios(note, directory, scan_scenarios(directory)):
        raise ValueError("A note cannot name private verification material.")


def plan_terms(f: dict[str, Any]) -> dict[str, Any]:
    options: list[dict[str, Any]] = [{"id": APPROVE, "label": "Approve plan", "consequence": CHOICE_EFFECTS[APPROVE]}]
    if f.get("returned"):
        options.clear()
    elif not f["held"]:
        options.append({"id": HOLD, "label": "Hold", "consequence": CHOICE_EFFECTS[HOLD], "still_waits": True})
    if f["revise"]:
        options.append({"id": REQUEST_CHANGES, "label": "Request changes", "consequence": CHOICE_EFFECTS[REQUEST_CHANGES],
                        "needs_note": True})
    why = (f"Define Card {f['card_id']} for {f['repository']}\n\n{f['excerpt']}\n\n"
           f"Read the exact plan with `{review_command(f['repository'], f['stream'])}`.")
    if f.get("returned"):
        return {"question": "Request changes again?", "why": why + " The earlier request no longer applies. This plan cannot be approved.",
                "blocks": "New Design and Build work", "recommended": REQUEST_CHANGES, "options": options}
    if f["held"]:
        why += " This plan is already on hold."
    if not f["revise"]:
        why += " This plan cannot go back to Define because the original request is missing."
    return {"question": "Plan on hold: waits for your approval" if f["held"] else "Plan waits for your approval",
            "why": why, "blocks": "New Design and Build work", "recommended": APPROVE, "options": options}


def design_terms(f: dict[str, Any]) -> dict[str, Any]:
    return {"question": "Design waits for your approval", "blocks": "Build", "recommended": "approve_design",
            "why": (f"Design Card {f['card_id']} for {f['repository']}.\n"
                    f"Open the Workstream’s designs/{f['key']}/ folder:\n" + "\n".join(f"- {name}" for name in f["names"])),
            "options": [{"id": "approve_design", "label": "Approve design", "consequence": "Allow Build to use this Design."},
                        {"id": "change_design", "label": "Request revision", "needs_note": True,
                         "consequence": "Start one new Design Card with your note. Build waits for the revision."}]}


def _can_revise(plan: Any) -> bool:
    from .plan_revision import original_brief

    try:
        original_brief(plan)
        return True
    except PlanUnavailable:
        raise
    except PlanRefused:
        return False


def review_facts(stream: str, kind: str, repository: str, unit: str | None) -> dict[str, Any] | None:

    try:
        repo = facade().get_repo(repository)
        if not repo:
            raise StateUnknown("Cannot read the Card's Repository.", stream)
        slug = repo["slug"]
        base = dict(stream=stream, slug=slug, repository=repo["repo"], unit=unit)
        if kind == "design":
            identity = current_design(stream, slug)
            if identity and identity["version"] != facade().current_plan(repository, stream).version:
                return None
            return dict(base, **identity) if identity else None
        if live_plan_approval(slug).policy != ASK:
            return None
        plan = facade().current_plan(repository, stream)
        state = plan_state(plan)
        from ..verification.plan_review import CHANGES_REQUESTED, standing_request
        returned = state == CHANGES_REQUESTED and not standing_request(plan)
        if not isinstance(plan.result, Producer) or not plan.checkpoint.period or (not returned and state not in (AWAITING, HELD)):
            return None
        revise = _can_revise(plan)
        if returned and not revise:
            return None
        return dict(base, version=plan.version, period=plan.checkpoint.period, held=state == HELD, revise=revise, returned=returned,
                    documents={doc.name: doc.sha256 for doc in plan.documents},
                    card_id=plan.result.card_id, run_id=plan.result.run_id, excerpt=plan_excerpt(plan) or "")
    except (PlanUnavailable, ValueError, OSError) as exc:
        raise StateUnknown("Cannot check the plan or Design. Try again.", stream) from exc
    except PlanRefused:
        return None
