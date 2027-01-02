"""Keep the checked definition and views before recording a plan; publish working copies only afterwards."""

from __future__ import annotations

import contextlib
from typing import Any

from .. import ledger
from ..config.config import kanban_spawn_lock, live_plan_approval, plan_approval_lock, run_data_dir
from ..config.config.settings import private_digest
from ..foundation.run_files import document_text, replace_public_documents
from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..ledger.plans import governing_plan, submit
from ..projections.plan_source import recorded_definition, recorded_document
from ..verification.define_outputs import DefineCard, HandoffState
from ..verification.definition import Definition, acceptance_view, specification_view
from ..verification.definition.model import UnitScope
from ..verification.definition.rules import check_outcome_ids
from ..verification.plan_review import ASK, AUTO
from .run_documents import board_id, store_contract


def record_report(card: DefineCard, metadata: Any) -> None:
    from ..foundation.private_text import for_reader
    from ..ledger.observations import handoff
    from .guards import restricted_scenario_names

    meta = metadata if isinstance(metadata, dict) else {}
    cause = meta.get("root_cause", "")
    if not isinstance(cause, str) or meta.get("report_path", str(card.primary_path)) != str(card.primary_path):
        raise ValueError("Use the assigned report_path and give any root_cause as text.")
    mark = private_digest([card.card_id, cause])
    hidden = restricted_scenario_names(card.workstream)
    data = dict(kind="report", card_id=card.card_id, root_cause=for_reader(cause, hidden))
    ledger.append(card.workstream, lambda events: handoff(events, data, original_mark=mark))


def _promise(definition: Definition, unit: str) -> list[Any]:
    """What a plan promises one Unit. Neither the names, the order and the approach nor the way a promise is checked is part of it."""
    terms = sorted((c.kind, c.outcome, sorted((case.start, case.action, case.expected) for case in c.cases))
                   for c in definition.criteria if not isinstance(c.scope, UnitScope) or unit in c.scope.units)
    return [terms, sorted(definition.non_goals)]


def submission_data(stream: str, request: str, card: str, run: int, text: str, definition: Definition,
                    policy: str) -> dict[str, Any]:
    from ..verification.retry_assessment import promise_digest
    promise_mark = promise_digest(definition)
    views = {"spec.md": specification_view(definition), "acceptance.md": acceptance_view(definition)}
    for name, view in views.items():
        try:
            document_text(view.encode())
        except ValueError as exc:
            raise ValueError(f"The generated {name} {exc}.") from None
    documents = {name: store_contract(stream, value.encode(), name=name)[0] for name, value in {"definition.json": text, **views}.items()}
    content = dict(card_id=card, documents=documents, has_ui=definition.has_ui)
    units = [dict(id=u.id, title=u.title, depends_on=sorted(u.depends_on), promise=private_digest(_promise(definition, u.id)))
             for u in definition.units]
    criteria = [dict(id=c.id, kind=c.kind, outcome=c.outcome, outcome_mark=private_digest(c.outcome),
                     scope={"units": sorted(c.scope.units)} if isinstance(c.scope, UnitScope) else {"workstream": True},
                     cases=[vars(case) for case in c.cases], checks=list(c.checks)) for c in definition.criteria]
    return dict(content, units=units, criteria=criteria, non_goals=list(definition.non_goals), version=private_digest(dict(content, request=request)),
                run_id=run, waits=policy == ASK, promise_mark=promise_mark)


def _lineage(definition: Definition, saved: ledger.Event | None = None) -> list[tuple[str, str]]:
    """Compare keyed outcomes without manufacturing a second, unchecked Definition."""
    if not saved or ledger.plans.before_marks(saved):
        return [(c.id, private_digest(c.outcome)) for c in definition.criteria]
    marks = {c["id"]: c.get("outcome_mark") for c in saved.data["criteria"]}
    if not all(ledger.events.valid_mark(marks.get(c.id)) for c in definition.criteria):
        raise ValueError("Cannot compare the recorded outcomes. Check the original plan before resubmitting.")
    return [(c.id, marks[c.id]) for c in definition.criteria]


def publish_views(stream: str, documents: dict[str, str]) -> None:
    views = {name: recorded_document(stream, name, documents[name]).text for name in ("spec.md", "acceptance.md")}
    from .run_documents import document_copy
    replace_public_documents(run_data_dir(stream), {k: document_copy(v, k) for k, v in views.items() if v is not None}, lambda: True)


def repair_views(stream: str, submission: ledger.Event, previous: tuple[Any, ...] | None) -> tuple[Any, ...]:
    """Publish once per submission on this dispatcher, retrying failures even if old copies exist.

    On restart there is no proof a prior process finished both replacements. Never inspect a copy's contents.
    Called under the plan lock.
    """
    stamp = (submission.id, submission.data["version"])
    directory = run_data_dir(stream)
    if previous != stamp or not all((directory / name).is_file() for name in ("spec.md", "acceptance.md")):
        if governing_plan(ledger.read(stream)).submission != submission:
            return ()
        try:
            publish_views(stream, submission.data["documents"])
        except (OSError, ValueError):
            return ()
    return stamp


def plan_notice(text: str) -> str:
    import json
    from ..foundation.private_text import for_record
    from .common import hidden_notice

    fields = json.loads(text)
    shown = for_record(fields, writing=True)  # without the filter nothing is recorded, and the worker is told why
    changes = [(f"outcome {i}", original, cut) for i, (original, cut) in
               enumerate(zip(fields["criteria"], shown["criteria"], strict=True), 1)]
    changes.extend((key.replace("_", " "), fields.get(key), shown.get(key)) for key in
                   ("title", "units", "non_goals", "approach", "regression", "gap_analysis", "synthesis"))
    return hidden_notice(*changes).get("message", "")


def record_plan(card: DefineCard, state: HandoffState, run_id: int | None) -> int:
    stream = card.workstream
    if not state.definition or card.primary_path != run_data_dir(stream) / "definition.json":
        raise ValueError("Missing definition.json at the Workstream's output path.")
    db = resolve_kanban_db_path()
    with kanban_spawn_lock(db), plan_approval_lock():
        events = ledger.read(stream)
        plan = governing_plan(events)
        if not plan.origin or not plan.request or plan.origin.data["board"] != board_id():
            raise ValueError("No plan was requested for this Workstream on this board.")
        if plan.card_id != card.card_id:
            raise ValueError("A newer plan was requested. This Define Card is no longer needed.")
        row = read_task_row(db, card.card_id, "current_run_id, status")
        if not row or row["status"] != "running" or not row["current_run_id"] or run_id not in (None, row["current_run_id"]):
            raise ValueError("Not the active Define run.")
        policy = live_plan_approval(plan.origin.data["repo"]).policy
        if policy not in (AUTO, ASK):
            raise ValueError("Unknown approval policy.")
        check_outcome_ids(_lineage(state.definition), (_lineage(recorded_definition(e), e) for e in events if e.type == "plan.submitted"))
        data = submission_data(stream, plan.request.id, card.card_id, row["current_run_id"], state.text, state.definition, policy)
        ledger.append(stream, lambda current: submit(current, data))
        # A failed copy is recoverable on the next dispatch tick. The submission already governs.
        with contextlib.suppress(OSError, ValueError):
            publish_views(stream, data["documents"])
        return int(row["current_run_id"])
