"""Commit the exact public bytes the Define gate checked, before handing control back to Hermes."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping

from .. import ledger
from ..config.config import kanban_spawn_lock, live_plan_approval, plan_approval_lock
from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..ledger.plans import governing_plan, submit
from ..projections.dependencies import plan_units
from ..verification.decision_host import terms_digest
from ..verification.define_outputs import DefineCard, HandoffState
from ..verification.plan_review import ASK, AUTO, ui_signal
from ..verification.use_cases import goals_span
from .run_documents import board_id, store_contract


def synthesis(card: DefineCard) -> tuple[DefineCard, HandoffState] | None:
    from ..config.config import spec_file_path
    from ..foundation.run_files import private_names, read_public_document
    from ..verification.define_outputs import generate_contract

    spec = spec_file_path(card.workstream)
    if card.primary_path != spec:
        return None
    scenarios = spec.parent / "holdout"
    names = private_names(scenarios)
    document = read_public_document(spec.parent, spec.name)
    acceptance, _ = generate_contract(document, scenarios, names)
    judge = replace(card, mode="feature", spec_path=spec, acceptance_path=spec.parent / "acceptance.md",
                    scenario_dir=scenarios, generated=True)
    return judge, HandoffState(document[0], acceptance, False, names, contract=(document, (acceptance, ""), names))


def plan_contents(spec: str) -> dict[str, Any]:
    """The Markdown boundary, until Define delivers the typed definition."""
    units = plan_units(spec)
    if not units:
        raise ValueError("The Unit list under `## Task DAG` cannot be read. Write one numbered line per Unit, for example "
                         "1. `unit-slug`: what it delivers (depends on: none). Name the Units it needs instead of `none`.")
    return {"units": units, "criteria": goals_span(spec.encode()).decode().strip()}


def record_plan(card: DefineCard, state: HandoffState, metadata: Mapping[str, Any], run_id: int | None) -> None:
    stream = card.workstream
    spec, acceptance = state.spec_text, state.acceptance_text
    if not spec or not acceptance:
        raise ValueError("Missing public plan documents.")
    facts = plan_contents(spec)
    db = resolve_kanban_db_path()
    with kanban_spawn_lock(db), plan_approval_lock():
        plan = governing_plan(ledger.read(stream))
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
        data = submission_data(stream, plan.request.id, card.card_id, row["current_run_id"], spec, acceptance,
                               metadata, policy, facts)
        ledger.append(stream, lambda events: submit(events, data))


def submission_data(stream: str, request: str, card: str, run: int, spec: str, acceptance: str,
                    metadata: Mapping[str, Any], policy: str, facts: dict[str, Any]) -> dict[str, Any]:
    documents = {name: store_contract(stream, text.encode())[0]
                 for name, text in (("spec.md", spec), ("acceptance.md", acceptance))}
    content = dict(card_id=card, documents=documents, has_ui=ui_signal(metadata))
    version = terms_digest(dict(content, request=request))
    return dict(content, **facts, version=version, run_id=run, waits=policy == ASK)
