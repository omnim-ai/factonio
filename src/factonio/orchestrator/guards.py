"""Read-only Workstream closure projection and Unit Retry budget guards (kanban.db + trail.db); only `keep_wait` writes."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from ..config.config import PLUGIN_ID, get_root_hermes_home_path, holdout_dir_path, list_repos
from ..metrics import card_scope, define_planned_units, merged_prs_from_trail, workstream_modes_from_trail
from ..foundation.retry_decision import Ended, governing_rows
from ..foundation.store_kanban import current_board, open_board, query_workstream_cards, resolve_kanban_db_path
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS
from ..trail import (
    contains_holdout_reference, query_decisions_in_append_order, workstream_closure_marks_from_trail,
)
from ..trail.retry_continuations import recorded_pins
from ..foundation.validators import safe_workstream_dirname
from ..harness import resolve_holdout_scope, walk_scenarios
from ..metrics.workstream_closure import workstream_closure
from ..verification.panel import (
    card_targets,
    parse_workstream_mode,
)
from ..verification.findings_ledger import (
    GROUP_OPEN_CODE, build_findings_ledger, has_build_card, ledger_groups, open_non_code_only,
    newest_round_passed, newest_round_verdicts, open_advisories_only, render_findings_ledger, review_reports,
    unfinished_verify_cards, unit_builds,
)
from ..verification.retry_assessment import (
    PROMISE_APPROVAL_DECISION, RETRY_LIMIT_DECISION, AmendmentStamps, advisory_only_retry, decided_assessment, decision_effect,
    early_wait, newest_build_rejected, newest_run_id, promise_approved, render_fix_inventory, render_owner_direction, repeated_blockers,
    retry_allowance, stamp_repeated_blockers,
)
from ..verification.retry_wake_notice import pin_gaps
from .common import facade


class StoreUnreadable(ValueError):
    """`kanban.db` or `trail.db` cannot be read, so what a Unit may still spend is unknown; nothing was started."""


# ---------------------------------------------------------------------------
# Read-only Workstream closure and Unit Retry guards (no new state: kanban.db + trail.db projections)
# ---------------------------------------------------------------------------


def closure_cards(tasks: list[dict[str, Any]], runs_by_task: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Raw workstream cards plus the ``pr`` target `workstream_closure` matches against merged PRs."""
    return [{**task, "pr": card_targets(task, list(runs_by_task.get(task["id"]) or []))[0]} for task in tasks]


def card_pr_keys(cards: list[dict[str, Any]]) -> set[tuple[str, int]]:
    keys: set[tuple[str, int]] = set()
    for card in cards:
        pr = card.get("pr") or {}
        repo, number = pr.get("repo"), pr.get("number")
        if isinstance(repo, str) and repo.strip() and type(number) is int and number > 0:
            keys.add((repo.strip().lower(), number))
    return keys


def registry_repo_aliases() -> dict[str, str]:
    """Lowercase slug / ``owner/repo`` -> canonical ``owner/repo``; ``{}`` when the registry is unreadable."""
    try:
        repos = list_repos()
    except (OSError, ValueError, TypeError):
        return {}
    aliases: dict[str, str] = {}
    for slug, info in repos.items():
        full = info.get("repo") if isinstance(info, Mapping) else None
        if isinstance(full, str) and full.strip() and not contains_holdout_reference(full):
            aliases.update({str(slug).lower(): full, full.lower(): full})
    return aliases


def workstream_mode(workstream: str, cards: list[dict[str, Any]], runs_by_task: Mapping[str, Any],
                    trail_db: Optional[Path]) -> tuple[Optional[str], Optional[str]]:
    """``(mode, stamped report_path)``: the newest ``start_workstream`` row wins over the card stamp."""
    stamped = next((m for m in (parse_workstream_mode(c, list(runs_by_task.get(c["id"]) or [])) for c in cards) if m),
                   None) or {}
    trail_mode = (workstream_modes_from_trail([workstream], db_path=trail_db).get(workstream) or {}).get("mode")
    return trail_mode or stamped.get("mode"), stamped.get("report_path")


def _run_dir(workstream: str) -> Path:
    """The Workstream's run directory, never created (unlike `run_data_dir`)."""
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "runs" / safe_workstream_dirname(workstream)


def report_file_exists(workstream: str, stamped_path: Optional[str]) -> bool:
    """Read-only: is the investigation report a regular file? (never creates the run directory)"""
    path = stamped_path or str(_run_dir(workstream) / "investigation.md")
    if contains_holdout_reference(path):
        return False
    try:
        return Path(path).is_file()
    except (OSError, ValueError):
        return False


def closure_snapshot(workstream: str, board: Optional[str], trail_db: Optional[Path]
                     ) -> tuple[dict[str, Any], list[dict[str, Any]], Mapping[str, Any]]:
    """``(closure status, workstream tasks, runs_by_task)`` strictly read-only; ``ok: False`` on an unreadable DB."""
    db_path = resolve_kanban_db_path(board)
    status, tasks, runs = query_workstream_cards(db_path, workstream=workstream)
    if status == "unreadable":
        return {"ok": False, "workstream": workstream, "closed": False, "closed_reason": None,
                "error": f"kanban.db at {db_path} is unreadable; workstream closure cannot be determined"}, [], {}
    cards = closure_cards(tasks, runs)
    mode, report_path = workstream_mode(workstream, cards, runs, trail_db)
    merged = merged_prs_from_trail(
        [workstream], card_prs_by_workstream={workstream: card_pr_keys(cards)}, repo_aliases=registry_repo_aliases(),
        db_path=trail_db,
    ).get(workstream, [])
    report_exists = mode == "investigate" and report_file_exists(workstream, report_path)
    closure = workstream_closure(mode, cards, merged, planned_units=define_planned_units((tasks, runs), mode),
                                 marks=workstream_closure_marks_from_trail([workstream], db_path=trail_db).get(workstream),
                                 report_exists=report_exists)
    return {"ok": True, "workstream": workstream, "mode": mode, **closure, "closed_reason": closure["reason"],
            "merged_prs": merged, "report_exists": report_exists}, tasks, runs


def workstream_closure_status(
    workstream: str,
    *,
    board: Optional[str] = None,
    trail_db: Optional[Path] = None,
) -> dict[str, Any]:
    """Read-only `Workstream` closure: ``{ok, workstream, mode, closed, reason, closed_reason, units_total,
    merged_units, active_cards, merged_prs, report_exists}``.

    Projects `query_workstream_cards` + `workstream_modes_from_trail` + `merged_prs_from_trail` through
    `workstream_closure` (the rule `/v2` status uses); never creates `kanban.db`, `trail.db` or run directories. An unreadable
    `kanban.db` fails closed (``ok: False``, ``closed: False``, ``error``).
    """
    return facade()._closure_snapshot(workstream, board, trail_db)[0]


class WorkstreamClosed(ValueError):
    """The Workstream is closed; an unreadable one is any other ``ValueError``."""


def guard_closed_workstream(workstream: str, board: Optional[str], allow: Optional[bool]
                            ) -> tuple[bool, list[dict[str, Any]], Mapping[str, Any]]:
    """Refuse (`WorkstreamClosed`, ``ValueError``) to spawn onto a closed or undeterminable workstream unless ``allow``.
    ``None`` means the caller has no ``allow_closed_workstream`` override, so the refusal never advertises one.

    Returns ``(override_used, workstream tasks, runs_by_task)``.
    """
    closure, tasks, runs = facade()._closure_snapshot(workstream, board, None)
    if not closure["ok"]:
        raise ValueError(f"Refusing to spawn onto workstream {workstream!r}: {closure['error']}.")
    if closure["closed"] and not allow:
        override = "" if allow is None else " or pass allow_closed_workstream=True"
        raise WorkstreamClosed(
            f"Workstream {workstream!r} is closed ({closure['reason']}). Start a new workstream "
            f"(factonio_start(..., escaped_from=<card id>) for a regression){override}."
        )
    return bool(closure["closed"]), tasks, runs


def unit_label(unit: Optional[str]) -> str:
    return f"Unit {unit!r}" if unit is not None else "The implicit Unit (no `- Unit:` stamp)"


def mechanical_receipts(workstream: str) -> list[dict[str, Any]]:
    """The Workstream's Mechanical Verification receipts in Decision Trail append order (oldest first, whatever their
    ``ts``); ``ValueError`` when `trail.db` is unreadable."""
    try:
        return query_decisions_in_append_order(MECHANICAL_VERIFY_DECISIONS, workstream=workstream)
    except (sqlite3.Error, OSError, ValueError):
        raise StoreUnreadable("trail.db is unreadable; the Retry's findings ledger cannot be assembled.") from None


def linked_cards(board: Optional[str], tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`card_scope.linked_cards` on ``board`` without the specialist attempts a rerun replaced (an older attempt neither
    reports nor votes); ``ValueError`` when either store cannot be read."""
    try:
        linked = card_scope.linked_cards(resolve_kanban_db_path(board), tasks)
    except sqlite3.Error as exc:
        raise StoreUnreadable(f"kanban.db is unreadable ({exc}); the Retry's findings ledger cannot be assembled.") from None
    try:
        return card_scope.without_replaced_attempts(linked)
    except (sqlite3.Error, OSError):
        raise StoreUnreadable("trail.db is unreadable; the Retry's findings ledger cannot be assembled.") from None


def restricted_scenario_names(workstream: str) -> Optional[list[str]]:
    """Basenames of the Workstream's hidden scenario files, from a read-only listing (`walk_scenarios`; no scenario
    is read or executed): ``[]`` without the directory, ``None`` when it cannot be listed completely."""
    root = _run_dir(workstream) / "holdout"
    if not os.path.lexists(root):
        return []
    try:
        top = resolve_holdout_scope(root)["scoped_dir"]
        files, errors = walk_scenarios(top) if top is not None else ([], ["unlisted"])
    except (OSError, ValueError):
        return None
    return None if errors else sorted({f.rsplit("/", 1)[-1] for f in files})


def ledger_snapshot(board: Optional[str], repository: str, workstream: str, unit: Optional[str]) -> dict[str, Any]:
    """The scope a rendered ledger's Finding Evidence is bound to (`findings_ledger.render_finding_evidence`)."""
    return {"board": board or current_board(), "repository": repository, "workstream": workstream, "unit": unit}


def finding_sources(entries: list[dict[str, Any]]) -> dict[str, tuple[Any, Any]]:
    """Each ledger entry's source run and head by id, for `rounds.prior_sources_stamp`."""
    return {e["id"]: (e["source"].get("run_id"), e["head_sha"]) for e in entries}


def retry_findings_ledger(workstream: str, board: Optional[str], unit: Optional[str], tasks: list[dict[str, Any]],
                          runs: Mapping[str, Any], *, retry_number: int, max_retries: Optional[int],
                          repository: str) -> tuple[str, dict[str, tuple[Any, Any]]]:
    """The generated ``## Findings Ledger`` of a Retry Build Card and the `finding_sources` of the repairs it owes, from
    one read-only ledger; ``("", {})`` for the Unit's first Build.

    A Retry is any Build after an earlier Build Card of the Unit (archived or not), whatever Retry budget that Card's runs
    spent. Refuses (``ValueError``) while any Verify Card of the Unit is unfinished, so a Retry starts from complete
    rounds.
    """
    if not has_build_card(tasks, unit):
        return "", {}
    unfinished = unfinished_verify_cards(tasks, unit)
    if unfinished:
        raise ValueError(
            f"{unit_label(unit)}: a Retry needs every Verify Card of the Unit finished; still unfinished: "
            f"{', '.join(unfinished)}."
        )
    ledger = build_findings_ledger(linked_cards(board, tasks), runs, mechanical_receipts(workstream), unit=unit,
                                   restricted_names=restricted_scenario_names(workstream))
    return render_findings_ledger(ledger, retry_number=retry_number, max_retries=max_retries,
                                  snapshot=ledger_snapshot(board, repository, workstream, unit)), \
        finding_sources(ledger_groups(ledger)[GROUP_OPEN_CODE])


def guard_non_code_only(workstream: str, board: Optional[str], unit: Optional[str], tasks: list[dict[str, Any]],
                        runs: Mapping[str, Any]) -> None:
    """Refuse (``ValueError``) a Retry Build while the Unit's complete ledger holds open non-code findings and no open
    ``code`` finding: a Build cannot fix them, so they never spend a Retry. Runs before the Retry limit, so the refusal
    spawns no assessment either; with an unfinished Verify Card the later guards refuse instead."""
    if not has_build_card(tasks, unit) or unfinished_verify_cards(tasks, unit):
        return
    ids = open_non_code_only(build_findings_ledger(linked_cards(board, tasks), runs, mechanical_receipts(workstream),
                                                   unit=unit))
    if ids:
        raise ValueError(
            f"{unit_label(unit)}: open findings {', '.join(ids)} are scenario or verification findings and no code "
            "finding is open; they go to a scenario fix or a verification fix, never a Build Retry. No Build Card "
            "was created."
        )


def confirmed_repeats(workstream: str, board: Optional[str], repository: str, unit: Optional[str],
                      tasks: list[dict[str, Any]], runs: Mapping[str, Any]) -> list[str]:
    """The Unit's `repeated_blockers`, read-only; ``[]`` while a Verify Card is unfinished (its own guard refuses)."""
    if unfinished_verify_cards(tasks, unit):
        return []
    linked = linked_cards(board, tasks)
    ledger = build_findings_ledger(linked, runs, mechanical_receipts(workstream), unit=unit)
    return repeated_blockers(ledger, review_reports(linked, runs, unit=unit), unit_builds(tasks, unit), linked, runs,
                             repo=repository)


def awaited_repeats(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                    tasks: list[dict[str, Any]], runs: Mapping[str, Any], builds: list[dict[str, Any]],
                    decision: Optional[Mapping[str, Any]], allowed: bool) -> list[str]:
    """The repeated blockers this request waits on (`early_wait`), confirmed anew only for an ``allowed`` Build."""
    if not builds:
        return []
    return early_wait(tasks, unit, str(builds[-1]["id"]), decision, confirmed_repeats(
        workstream, board, str(repo["repo"]), unit, tasks, runs) if allowed else [])


class RetryContext(NamedTuple):
    """What one more Retry of a Unit is judged on. ``limit`` / ``entry``: `unit_retry_entry`; ``tasks`` / ``builds``: the
    Workstream's Cards and the Unit's Builds without merge-only ones; ``budget``: `build_budget` of ``entry``;
    ``decision``: the owner's governing Retry-limit decision, ``amended``: its amendment is done; ``mode``:
    `resolved_mode`; ``reruns``: what specialist reruns spent from that decision's fresh limit (``None``: unreadable);
    ``answered``: the `answered_stamp_line` of a Build created now."""

    limit: Optional[int]
    entry: Optional[Mapping[str, Any]]
    tasks: list[dict[str, Any]]
    builds: list[dict[str, Any]]
    budget: tuple[bool, str]
    decision: Optional[dict[str, Any]]
    amended: bool
    mode: Optional[str]
    reruns: Optional[int]
    answered: str


def directed_build(context: RetryContext) -> bool:
    """Whether the owner's governing decision directs the next Build without an amendment."""
    return context.decision is not None and decision_effect(context.mode, context.decision["choice"]) == "directed_build"


def unit_allowance(board: Optional[str], unit: Optional[str], context: RetryContext, runs: Mapping[str, Any]) -> dict[str, Any]:
    """`retry_allowance` of one more Build of ``unit`` on what ``context`` read."""
    return retry_allowance(context.builds, context.limit, context.decision, context.amended, budget=context.budget, runs=runs,
                           mode=context.mode, reruns=context.reruns, newest_rejected=directed_build(context) and newest_build_rejected(
                               context.builds, newest_round_verdicts(linked_cards(board, context.tasks), runs, unit=unit),
                               unfinished_verify_cards(context.tasks, unit)))


def advisories_alone(workstream: str, board: Optional[str], unit: Optional[str], context: RetryContext,
                     runs: Mapping[str, Any]) -> list[str]:
    """`advisory_only_retry` of ``unit`` on what ``context`` read."""
    linked = linked_cards(board, context.tasks)
    return advisory_only_retry(
        open_advisories_only(build_findings_ledger(linked, runs, mechanical_receipts(workstream), unit=unit)), context.builds,
        round_passed=newest_round_passed(linked, runs, unit=unit), unfinished=unfinished_verify_cards(context.tasks, unit),
        decision=context.decision)


def retry_decisions(workstream: str, runs: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Ended]]:
    """`governing_rows` of the Workstream's ``retry_limit_decision`` rows; ``ValueError`` if unreadable."""
    try:
        rows = query_decisions_in_append_order((RETRY_LIMIT_DECISION,), workstream=workstream)
        return governing_rows(rows, recorded_pins([str(r["id"]) for r in rows]),
                              lambda card_id: newest_run_id(runs.get(card_id)), pin_gaps)
    except (sqlite3.Error, OSError, ValueError):
        raise StoreUnreadable("trail.db is unreadable; the Unit's Retry-limit decision cannot be read.") from None


def decision_section(decision: Mapping[str, Any], runs: Mapping[str, Any], mode: Optional[str]) -> str:
    """The generated section a Build under ``decision`` carries: a ``complete_fix`` ``## Fix Inventory`` or a
    ``directed_build`` ``## Owner Direction``, else ``""``."""
    meta = decided_assessment(decision, runs)
    effect = decision_effect(mode, decision["choice"])
    if effect == "one_build":
        return render_fix_inventory(meta.get("inventory") or [], decision)
    return render_owner_direction(decision, meta.get("recommendation")) if effect == "directed_build" else ""


def resolved_mode(workstream: str, tasks: list[dict[str, Any]], runs: Mapping[str, Any]) -> Optional[str]:
    """The Workstream's resolved mode, as its closure reads it (`workstream_mode`: start evidence first)."""
    return workstream_mode(workstream, closure_cards(tasks, runs), runs, None)[0]


def keep_wait(board: Optional[str], card: Mapping[str, Any], repeats: list[str]) -> None:
    """Record the ``repeats`` a Build waits on in a reused assessment Card created without them."""
    from hermes_cli import kanban_db

    body = stamp_repeated_blockers(card["body"], repeats)
    if body != card["body"]:
        with open_board(board) as conn:
            if not kanban_db.edit_task(conn, str(card["id"]), body=body, board=board):
                raise ValueError(f"assessment Card {card['id']} cannot record the repeated blockers a Build waits on")


def promise_approval_recorded(card_id: str, workstream: str, unit: Optional[str],
                              stamps: Optional[AmendmentStamps]) -> bool:
    """Whether the owner's ``promise_approval`` binds to this digest-stamped amendment Card (`promise_approved`);
    ``False`` (fail closed) for any other Card or when ``trail.db`` cannot be read."""
    if stamps is None or stamps.digest is None:
        return False
    try:
        rows = query_decisions_in_append_order((PROMISE_APPROVAL_DECISION,), workstream=workstream)
    except (sqlite3.Error, OSError, ValueError):
        return False
    return promise_approved(rows, card_id=card_id, workstream=workstream, unit=unit, digest=stamps.digest)


def current_change(builds: list[dict[str, Any]], runs: Mapping[str, Any]) -> str:
    """The Change the Unit's newest Build that recorded one is on: ``owner/repo#N`` or ``branch@head_sha``."""
    for build in reversed(builds):
        pr, local = card_targets(build, list(runs.get(build["id"]) or []))
        if pr is not None:
            return f"`{pr['repo']}#{int(pr['number'])}`"
        if local is not None:
            return f"`{local['branch']}@{local['head_sha']}`"
    return "none recorded on the Unit's Build Cards"


def unit_scenario_dir(workstream: str, unit: Optional[str]) -> Path:
    """The Unit's hidden scenario directory: ``holdout/<unit>`` when the directory is Unit-partitioned, else the flat
    one (`resolve_holdout_scope`); ``ValueError`` when it cannot be resolved."""
    root = holdout_dir_path(workstream)
    try:
        scope = resolve_holdout_scope(root, unit=unit)
    except (OSError, ValueError) as exc:
        raise ValueError(f"the hidden scenario directory cannot be resolved: {exc}") from None
    if scope["scoped_dir"] is not None:
        return Path(scope["scoped_dir"])
    if scope["mode"] == "missing" and unit is not None:
        return Path(scope["root"]) / unit
    raise ValueError(f"the Unit's hidden scenario directory cannot be resolved: {'; '.join(scope['errors'])}")
