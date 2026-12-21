"""Read-only Workstream closure projection and Unit Retry budget guards (kanban.db + trail.db), including the
advisory-only and repeated-defect reads of the Retry-limit guard."""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import PLUGIN_ID, get_root_hermes_home_path, list_repos
from ..metrics import define_planned_units, load_card_parents, merged_prs_from_trail, workstream_modes_from_trail
from ..foundation.store_kanban import (
    WORKSTREAM_SELECT, current_board, open_kanban_ro, query_workstream_cards, read_task_row, resolve_kanban_db_path,
)
from ..foundation.vocabulary import ASSESS_PHASE, MECHANICAL_VERIFY_DECISIONS
from ..trail import (
    contains_holdout_reference, query_decisions_in_append_order, workstream_closure_marks_from_trail,
)
from ..foundation.validators import safe_workstream_dirname
from ..harness import resolve_holdout_scope, walk_scenarios
from ..metrics.workstream_closure import workstream_closure
from ..verification.panel import (
    card_targets,
    classify_phase_from_card,
    parse_workstream_mode,
)
from ..verification.findings_ledger import (
    build_findings_ledger, has_build_card, newest_round_passed, open_advisories_only, open_non_code_only,
    render_findings_ledger, unfinished_verify_cards, unit_builds,
)
from ..verification.recurrence import RepeatEvidence, repeat_evidence
from ..verification.retry_assessment import (
    PROMISE_APPROVAL_DECISION, RETRY_LIMIT_DECISION, SPAWN_ASSESSMENT, AmendmentStamps, advisory_only_retry,
    assessment_idempotency_key, assessment_stamps, bound_decision, change_scope, creation_agrees, current_assessment,
    decision_card_agrees, keyed_card, promise_approved, repeat_decision,
)
from .common import facade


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


def resolved_mode(workstream: str, tasks: list[dict[str, Any]], runs: Mapping[str, Any]) -> Optional[str]:
    """The Workstream's resolved mode, as its closure reads it (`workstream_mode`: start evidence first)."""
    return workstream_mode(workstream, closure_cards(tasks, runs), runs, None)[0]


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


def guard_closed_workstream(workstream: str, board: Optional[str], allow: Optional[bool]
                            ) -> tuple[bool, list[dict[str, Any]], Mapping[str, Any]]:
    """Refuse (``ValueError``) to spawn onto a closed or undeterminable workstream unless ``allow``. ``None`` means
    the caller has no ``allow_closed_workstream`` override, so the refusal never advertises one.

    Returns ``(override_used, workstream tasks, runs_by_task)``.
    """
    closure, tasks, runs = facade()._closure_snapshot(workstream, board, None)
    if not closure["ok"]:
        raise ValueError(f"Refusing to spawn onto workstream {workstream!r}: {closure['error']}.")
    if closure["closed"] and not allow:
        override = "" if allow is None else " or pass allow_closed_workstream=True"
        raise ValueError(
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
        raise ValueError("trail.db is unreadable; the Retry's findings ledger cannot be assembled.") from None


def linked_cards(board: Optional[str], tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``tasks`` with their Kanban ``parents``, so a Verify Card keeps the round of the Build it was linked to."""
    try:
        conn = open_kanban_ro(resolve_kanban_db_path(board), strict=True)
        if conn is None:
            raise sqlite3.OperationalError("the database is missing")
        with closing(conn):
            parents = load_card_parents(conn, [t["id"] for t in tasks], strict=True)
    except sqlite3.Error as exc:
        raise ValueError(f"kanban.db is unreadable ({exc}); the Retry's findings ledger cannot be assembled.") from None
    return [{**t, "parents": parents.get(str(t["id"]), [])} for t in tasks]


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


def retry_findings_ledger(workstream: str, board: Optional[str], unit: Optional[str], tasks: list[dict[str, Any]],
                          runs: Mapping[str, Any], *, retry_number: int, max_retries: Optional[int],
                          repository: str) -> str:
    """The generated ``## Findings Ledger`` of a Retry Build Card, read-only; ``""`` for the Unit's first Build.

    A Retry is any Build after an earlier Build Card of the Unit (archived or not), whatever Retry budget that Card's runs
    spent. Refuses (``ValueError``) while any Verify Card of the Unit is unfinished, so a Retry starts from complete
    rounds.
    """
    if not has_build_card(tasks, unit):
        return ""
    unfinished = unfinished_verify_cards(tasks, unit)
    if unfinished:
        raise ValueError(
            f"{unit_label(unit)}: a Retry needs every Verify Card of the Unit finished; still unfinished: "
            f"{', '.join(unfinished)}."
        )
    ledger = build_findings_ledger(linked_cards(board, tasks), runs, mechanical_receipts(workstream), unit=unit,
                                   restricted_names=restricted_scenario_names(workstream))
    return render_findings_ledger(ledger, retry_number=retry_number, max_retries=max_retries,
                                  snapshot=ledger_snapshot(board, repository, workstream, unit))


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


def refuse_advisory_only(workstream: str, board: Optional[str], unit: Optional[str], tasks: list[dict[str, Any]],
                         runs: Mapping[str, Any], builds: list[dict[str, Any]],
                         decision: Optional[Mapping[str, Any]]) -> None:
    """``ValueError`` when open advisories would be a requested Retry's only reason (`advisory_only_retry`)."""
    linked = linked_cards(board, tasks)
    ids = advisory_only_retry(
        open_advisories_only(build_findings_ledger(linked, runs, mechanical_receipts(workstream), unit=unit)), builds,
        round_passed=newest_round_passed(linked, runs, unit=unit), unfinished=unfinished_verify_cards(tasks, unit),
        decision=decision)
    if ids:
        raise ValueError(f"{unit_label(unit)}: only open advisories {', '.join(ids)} remain and no repair is owed; an "
                         "advisory is optional and never spends a Retry or starts an assessment. No Build Card was "
                         "created.")


_CARD_ID_RE = re.compile(r"[td]_[A-Za-z0-9_]{1,64}")


def repeat_stop(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                tasks: list[dict[str, Any]], runs: Mapping[str, Any], decision: Optional[Mapping[str, Any]],
                keyed: Optional[Mapping[str, Any]], verdict: Mapping[str, Any], spawns: list[dict[str, Any]]
                ) -> tuple[RepeatEvidence, Optional[str], Optional[Mapping[str, Any]]]:
    """The Retry-limit guard's repeated-defect read, ``(evidence, stop, current)``: what the governing rounds prove
    (`recurrence.repeat_evidence` in the Repository's `recurrence.change_scope`; nothing with an unfinished Verify
    Card, which the complete-round guard refuses), the newest Build's `current_assessment` (``keyed``: its key's
    Card in the guard's snapshot, reconciled with the Trail's ``spawns`` (`spawn_records`)) and
    `retry_assessment.repeat_decision` over both under the allowance ``verdict``; ``stop`` ``None``: nothing stops."""
    unfinished = unfinished_verify_cards(tasks, unit)
    evidence = repeat_evidence(linked_cards(board, tasks), runs, unit=unit, scope=change_scope(repo),
                               unfinished=unfinished)
    builds = unit_builds(tasks, unit)
    current, known = current_assessment(
        keyed, key=assessment_idempotency_key(workstream, unit, str(builds[-1]["id"])), spawns=spawns, repo=repo,
        workstream=workstream, unit=unit) if builds else (None, True)
    return evidence, repeat_decision(evidence, verdict=verdict, unfinished=unfinished, decision=decision,
                                     current=current, known=known), current


def repeat_reason(links: list[dict[str, Any]], payload: Mapping[str, Any],
                  decision: Optional[Mapping[str, Any]]) -> str:
    pairs = ", ".join(f"{link['earlier']['id']} (round {link['earlier']['round']}) again in round "
                      f"{link['current']['round']} ({link['current']['id']})" for link in links)
    used, limit = int(payload["retries_used"]), payload["max_retries"]
    left = f"the owner's {decision['choice']} decision {decision['id']} still allows a Build" if decision else \
        f"{max(limit - used, 0)} of {limit} Retries remain" if type(limit) is int else "Retry budget remains"
    if not links:
        return (f"the repeated-defect assessment Card {payload['assessment_task_id']} of the newest Build still stops "
                f"the next repair, although {left}: only the owner's decision on it answers it, never a newer Verify "
                "report or silence")
    return (f"a repeated blocking defect stops the next repair for one read-only assessment first, although {left}: "
            f"{pairs}")


def repair_builds(builds: list[dict[str, Any]], runs: Mapping[str, Any], links: list[dict[str, Any]]
                  ) -> list[tuple[str, Any]]:
    """``(Build Card id, its runs)`` of each repair Build after the earliest linked round, oldest first."""
    first = min(link["earlier"]["round"] for link in links)
    return [(str(b["id"]), runs.get(b["id"])) for b in builds[first:]]


def retry_decision_rows(workstream: str) -> list[dict[str, Any]]:
    """The Workstream's ``retry_limit_decision`` rows in Decision Trail append order; ``ValueError`` if unreadable."""
    try:
        return query_decisions_in_append_order((RETRY_LIMIT_DECISION,), workstream=workstream)
    except (sqlite3.Error, OSError, ValueError):
        raise ValueError("trail.db is unreadable; the Unit's Retry-limit decision cannot be read.") from None


def spawn_records(workstream: str) -> list[dict[str, Any]]:
    """The Workstream's assessment spawn records (`retry_assessment.SPAWN_ASSESSMENT`) in Decision Trail order;
    `RetryStoreUnavailable` when trail.db cannot be read: an unread record is never a proven absence."""
    try:
        return query_decisions_in_append_order((SPAWN_ASSESSMENT,), workstream=workstream)
    except (sqlite3.Error, OSError, ValueError):
        raise RetryStoreUnavailable("trail.db is unreadable, so whether an assessment still awaits the owner is "
                                    "unknown. No Build Card or assessment Card was created.") from None


def unknown_assessment(unit: Optional[str], keyed: Optional[Mapping[str, Any]]) -> "RetryStoreUnavailable":
    """The refusal while the assessment governing the Unit is not known (`retry_assessment.current_assessment`,
    `decision_card_agrees`)."""
    cid = str((keyed or {}).get("id") or "")
    why = (f"Card {cid if _CARD_ID_RE.fullmatch(cid) else 'that'} is no assessment Card whose header states this "
           "Repository, Workstream and Unit and the Build and trigger it was created for") if keyed is not None else \
        "the Decision Trail records an assessment Card spawned under its key, but no Card holds that key"
    return RetryStoreUnavailable(
        f"{unit_label(unit)}: the governing assessment Card cannot be read consistently: {why}, so whether an "
        "assessment still holds this repair is unknown. No Build Card or assessment Card was created, nothing was "
        "decided and no Retry was spent; retry once that Card reads consistently again.")


def governing_retry_decision(workstream: str, repo: Mapping[str, Any], unit: Optional[str], tasks: list[dict[str, Any]],
                             runs: Mapping[str, Any], spawns: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The Unit's governing `bound_decision`; `RetryStoreUnavailable` while the assessment Card it answers contradicts
    its creation record (`decision_card_agrees`)."""
    decision = bound_decision(retry_decision_rows(workstream), repo=repo, workstream=workstream, unit=unit,
                              tasks=tasks, runs=runs)
    if decision is not None and not decision_card_agrees(decision, tasks, spawns, repo_slug=repo["slug"]):
        raise unknown_assessment(unit, {"id": decision["assessment_card_id"]})
    return decision


def load_assessment_card(card_id: str, board: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The Card ``card_id`` (read-only) when it is an assessment Card, else ``None`` (also with no `kanban.db`).
    `RetryStoreUnavailable` while its creation record contradicts it or cannot be read (`creation_agrees`): what its
    result owes, and which episode a decision on it would answer, is unknown."""
    card = read_task_row(resolve_kanban_db_path(board), card_id,
                         f"id, title, body, skills, idempotency_key, {WORKSTREAM_SELECT}")
    if card is None or classify_phase_from_card(card) != ASSESS_PHASE:
        return None
    full_repo, _, unit = assessment_stamps(card["body"])
    repo = facade().get_repo(full_repo) if full_repo else None
    if not creation_agrees(card, spawn_records(str(card["workstream"])), key=str(card["idempotency_key"] or ""),
                           repo_slug=repo["slug"] if repo else None):
        raise unknown_assessment(unit, card)
    return card


def unavailable_evidence(unit: Optional[str], evidence: RepeatEvidence) -> "RetryStoreUnavailable":
    """The refusal while governing evidence cannot be read: nothing is created, decided or spent."""
    ids = ", ".join(i for i in evidence.unreadable if _CARD_ID_RE.fullmatch(i)) or "a governing Card"
    return RetryStoreUnavailable(
        f"{unit_label(unit)}: the completed run record of {ids} cannot be read, so whether a repeated defect stops "
        "this repair is unknown. No Build Card or assessment Card was created, nothing was decided and no Retry was "
        "spent; retry once that record reads again.")


class RetryStoreUnavailable(ValueError):
    """`kanban.db` cannot be read (or reads inconsistently), so the assessment Card cannot be checked; nothing was
    recorded or created."""


def keyed_assessment(workstream: str, board: Optional[str], unit: Optional[str], tasks: list[dict[str, Any]],
                     builds: list[dict[str, Any]]) -> Optional[Mapping[str, Any]]:
    """The newest Build's assessment Card (`keyed_card`, archived too) in the guard's snapshot ``tasks``, its key read
    strictly; ``None`` only on proven absence. `RetryStoreUnavailable` when the key cannot be read or names a Card
    outside the snapshot: an unknown episode authorizes no Build and no second assessment."""
    if not builds:
        return None
    key = assessment_idempotency_key(workstream, unit, str(builds[-1]["id"]))
    try:
        conn = open_kanban_ro(resolve_kanban_db_path(board), strict=True)
        if conn is None:
            raise sqlite3.OperationalError("kanban.db is missing")
        with closing(conn):
            ids = [str(r[0]) for r in conn.execute("SELECT id FROM tasks WHERE idempotency_key = ?", (key,))]
    except sqlite3.Error as exc:
        why = f"its key cannot be read ({type(exc).__name__})"
    else:
        snapshot = {str(t.get("id")) for t in tasks}
        if all(i in snapshot for i in ids):
            return keyed_card(tasks, dict.fromkeys(ids, key), key)
        why = "its key names a Card the Workstream's snapshot cannot be read with"
    raise RetryStoreUnavailable(
        f"{unit_label(unit)}: the newest Build's assessment Card cannot be read: {why}, so whether an assessment "
        "still awaits the owner is unknown. No Build Card or assessment Card was created; retry once kanban.db reads "
        "consistently.")
