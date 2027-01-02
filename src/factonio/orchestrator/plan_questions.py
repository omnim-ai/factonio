"""The terms of a completed plan or Design, read again before an answer or a revision."""

from __future__ import annotations

from typing import Any, Callable

from ..arena.arena.manifests import runs_root
from ..config.config import live_plan_approval
from ..foundation.validators import safe_workstream_dirname
from ..foundation.vocabulary import StateUnknown
from ..ledger import Event
from ..ledger.events import recorded
from ..ledger.questions import Conflict, NoteNeeded
from ..projections.plan_source import plan_excerpt
from ..verification.plan_review import (
    APPROVE, ASK, AWAITING, CHOICE_EFFECTS, HELD, HOLD, REQUEST_CHANGES, Plan, PlanRefused, PlanUnavailable,
    Producer, build_refusal, feedback_failure, plan_state, review_command,
)
from .plan_design import current_design
from .common import facade, require_active_board


def review_stamp(stream: str) -> tuple[Any, ...]:
    """Cheap local invalidation only. Answers and actions always read the actual bytes."""
    from ..config.config import repos_store_path
    from .. import ledger
    from ..foundation.vocabulary import CONTRACT_VERSIONS_DIR

    run = runs_root() / safe_workstream_dirname(stream)
    files = [repos_store_path(), run / "designs", run / "holdout", run / CONTRACT_VERSIONS_DIR]
    stamp: list[Any] = [run, ledger.latest_id()]
    for path in files:
        try:
            info = path.lstat()
            stamp.append((path, info.st_ctime_ns, info.st_ino))
            if path.is_relative_to(run) and not path.is_symlink() and path.is_dir():
                files.extend(sorted(path.iterdir()))
        except FileNotFoundError:
            stamp.append(None)
    return tuple(stamp)


def check_note(stream: str, note: str, *, exact: bool) -> str:
    """The worker receives the saved note, never the owner's withheld text."""
    from ..foundation.private_text import for_reader
    if not note or stream.startswith("repo:"):
        return str(for_reader(note, names=()))
    from ..foundation.run_files import private_names
    directory = runs_root() / safe_workstream_dirname(stream) / "holdout"
    try:
        names: list[str] | None = [name.rsplit("/", 1)[-1] for name, kind in private_names(directory) if kind != "dir"]
    except OSError:
        if exact:
            raise StateUnknown("Cannot check the scenario directory. Try again.", stream) from None
        names = None
    shown = str(for_reader(note, names))
    if exact and (failure := feedback_failure(shown, projected=True)):
        raise NoteNeeded(failure)
    return shown


def plan_terms(f: dict[str, Any]) -> dict[str, Any]:
    if f.get("lost_revision"):
        return {"question": "What should Define change in this plan?",
                "why": "The Define Card was deleted before it handed over a revision. Give Define a new note to continue."
                       + (f"\nPrevious note: {f['note']}" if f["note"] else "") + f"\n\n{f['excerpt']}",
                "blocks": "New Design and Build work", "recommended": REQUEST_CHANGES,
                "options": [{"id": REQUEST_CHANGES, "label": "Request changes", "needs_note": True,
                             "consequence": "Start a new Define Card with your new note instead of the deleted Card."}]}
    options: list[dict[str, Any]] = [{"id": APPROVE, "label": "Approve plan", "consequence": CHOICE_EFFECTS[APPROVE]}]
    if not f["held"]:
        options.append({"id": HOLD, "label": "Hold", "consequence": CHOICE_EFFECTS[HOLD], "still_waits": True})
    if f["revise"]:
        options.append({"id": REQUEST_CHANGES, "label": "Request changes", "consequence": CHOICE_EFFECTS[REQUEST_CHANGES],
                        "needs_note": True})
    why = (f"Define Card {f['card_id']} for {f['repository']}\n\n{f['excerpt']}\n\n"
           f"Read the exact plan with `{review_command(f['repository'], f['stream'])}`.")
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


def plan_change_effect(plan: Plan, finished: Callable[[str], bool]) -> str | None:
    """The offer on a governing plan. A plan still waiting has its own question instead."""
    if not plan.version or build_refusal(plan) or finished(plan.target.workstream) or not _can_revise(plan):
        return None
    effect = "Define writes a new plan with your note. New Builds, Designs and reviews wait for it. Cards that exist already finish."
    return effect + (" You approve the new plan before it is used." if plan.checkpoint.policy == ASK else "")


PLAN_NOTE_NEEDED = '"Change plan" needs a note. A reason why is required. Nothing was recorded.'


def check_plan_note(stream: str, note: str) -> str:
    if not note.strip():
        raise NoteNeeded(PLAN_NOTE_NEEDED)
    try:
        return check_note(stream, note, exact=True)
    except ValueError as exc:
        raise NoteNeeded(str(exc)) from None


def prepare_plan_change(stream: str, events: list[Event], made: dict[str, Any], previous: list[Event],
                        finished: Callable[[str], bool]) -> None:
    """Inside the append, before the new request retires this version. Repeats need no live plan."""
    from ..foundation.store_kanban import require_known_state
    from ..ledger.plans import governing_plan
    from .driver import starting_session

    version = made["digest"]
    for event in events:
        if event.type == "decision.made" and not event.cause and event.data["option"] == "change_plan" and event.data["digest"] == version:
            from ..ledger.events import same_note
            if not same_note(event.data, made):
                raise Conflict("Already answered. A different note is not recorded.")
            previous.append(event)
            return
    origin = governing_plan(events).origin
    changed = "The plan changed since it was shown. Review it again."
    if not origin:
        raise Conflict(changed)
    plan = facade().current_plan(origin.data["repository"], stream)
    if plan.version != version or not plan_change_effect(plan, finished):
        raise Conflict(changed)
    require_known_state(stream)
    # decide already checked this note against the current scenario list before the append.
    if not made["note"].strip():
        raise NoteNeeded(PLAN_NOTE_NEEDED)
    made.update(repo=origin.data["repo"], session=starting_session(stream) or "",
                facts=dict(repository=plan.target.repository, version=version, period=plan.checkpoint.period or ""))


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

    from .. import ledger
    try:
        require_active_board(stream, ledger.read(stream))
        repo = facade().get_repo(repository)
        if not repo:
            raise StateUnknown("Cannot read the Card's Repository.", stream)
        slug = repo["slug"]
        base = dict(stream=stream, slug=slug, repository=repo["repo"], unit=unit)
        if kind == "design":
            identity = current_design(stream, slug)
            if identity and identity["version"] != facade().current_plan(repository, stream).version:
                return None
            return recorded(dict(base, **identity)) if identity else None
        plan = facade().current_plan(repository, stream)
        if plan.lost_revision and isinstance(plan.result, Producer):
            from ..verification.plan_review import requested_changes
            previous = requested_changes(plan)
            return recorded(dict(base, version=plan.version, period=plan.checkpoint.period, lost_revision=plan.lost_revision,
                                 card_id=plan.result.card_id, run_id=plan.result.run_id, excerpt=plan_excerpt(plan) or "",
                                 note=previous.why if previous else ""))
        if live_plan_approval(slug).policy != ASK:
            return None
        state = plan_state(plan)
        if not isinstance(plan.result, Producer) or not plan.checkpoint.period or state not in (AWAITING, HELD):
            return None
        return recorded(dict(base, version=plan.version, period=plan.checkpoint.period, held=state == HELD, revise=_can_revise(plan),
                    documents={doc.name: doc.sha256 for doc in plan.documents},
                    card_id=plan.result.card_id, run_id=plan.result.run_id, excerpt=plan_excerpt(plan) or ""))
    except (PlanUnavailable, ValueError, OSError) as exc:
        raise StateUnknown("Cannot check the plan or Design. Try again.", stream) from exc
    except PlanRefused:
        return None
