"""Read-only Workstream closure projection and Unit Retry budget guards (kanban.db + trail.db)."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ..config.config import PLUGIN_ID, get_root_hermes_home_path, list_repos
from ..metrics import define_planned_units, load_card_parents, merged_prs_from_trail, workstream_modes_from_trail
from ..foundation.registries import resolve_repo_forge_id
from ..foundation.validators import DEFAULT_GITHUB_HOST, DEFAULT_GITLAB_HOST, validate_forge_host
from ..foundation.store_kanban import (
    chunked_in_query, current_board, open_kanban_ro, query_workstream_cards, resolve_kanban_db_path, table_columns,
)
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS, PAUSE_HOLD_KEY_PREFIX
from ..trail import (
    contains_holdout_reference, query_decisions_in_append_order, workstream_closure_marks_from_trail,
)
from ..foundation.validators import safe_workstream_dirname
from ..harness import resolve_holdout_scope, walk_scenarios
from ..metrics.workstream_closure import workstream_closure
from ..verification.panel import (
    card_targets,
    parse_workstream_mode,
)
from ..verification.findings_ledger import (
    build_findings_ledger, has_build_card, render_findings_ledger, unfinished_verify_cards,
)
from ..verification.rounds import ROUND_DECISION, Evidence, binder
from ..verification.retry_assessment import (
    PROMISE_APPROVAL_DECISION, AmendmentStamps, promise_approved, retry_eligibility,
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


def read_workstream(board: Optional[str], workstream: str, unreadable: str) -> tuple[list[dict[str, Any]], Any]:
    """``(the Workstream's Cards, runs by Card)``, read-only; an unreadable board refuses with ``ValueError(unreadable)``
    (fail closed) before anything is written. The one board-read guard of the Verify and Build handoffs."""
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status == "unreadable":
        raise ValueError(unreadable)
    return tasks, runs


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


def _retry_trail_rows(workstream: str, decisions: Sequence[str], unreadable: str) -> list[dict[str, Any]]:
    """The Workstream's ``decisions`` rows in Decision Trail append order (oldest first, whatever their ``ts``);
    ``ValueError(unreadable)`` when `trail.db` is unreadable."""
    try:
        return query_decisions_in_append_order(tuple(decisions), workstream=workstream)
    except (sqlite3.Error, OSError, ValueError):
        raise ValueError(f"trail.db is unreadable; {unreadable}") from None


def mechanical_receipts(workstream: str) -> list[dict[str, Any]]:
    """The Workstream's Mechanical Verification receipts (`_retry_trail_rows`)."""
    return _retry_trail_rows(workstream, MECHANICAL_VERIFY_DECISIONS, "the Retry's findings ledger cannot be assembled.")


def verify_rounds(workstream: str, repo: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The Workstream's ``spawn_verify`` rows of ``repo`` (`_retry_trail_rows`): its Verify rounds."""
    rows = _retry_trail_rows(workstream, (ROUND_DECISION,), "the Retry's Verify rounds cannot be read.")
    return [r for r in rows if r.get("repo_slug") == repo["slug"]]


def hold_ids(conn: sqlite3.Connection, ids: Sequence[str]) -> set[str]:
    """Which of Cards ``ids`` are a pause's hold Card (unassigned, keyed `PAUSE_HOLD_KEY_PREFIX`, as
    `verification.pause.is_hold` tells them); none on a board without idempotency keys."""
    if not ids or "idempotency_key" not in table_columns(conn, "tasks"):
        return set()
    return {str(r["id"]) for r in chunked_in_query(
        conn, "SELECT id FROM tasks WHERE id IN ({placeholders}) AND substr(idempotency_key, 1, ?) = ? "
        "AND (assignee IS NULL OR assignee = '')", ids, suffix_params=(len(PAUSE_HOLD_KEY_PREFIX), PAUSE_HOLD_KEY_PREFIX))}


def linked_cards(board: Optional[str], tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``tasks`` with their Kanban ``parents``, so a Verify Card keeps the round of the Build it was linked to. An edge
    from a pause's hold Card (`hold_ids`: the owner's resume links each Card it releases or creates under it) is no
    work parent and is left out, so a resumed review keeps its one Build link (`rounds.binder`)."""
    ids = [t["id"] for t in tasks]
    try:
        conn = open_kanban_ro(resolve_kanban_db_path(board), strict=True)
        if conn is None:
            raise sqlite3.OperationalError("the database is missing")
        with closing(conn):
            parents = load_card_parents(conn, ids, strict=True)
            holds = hold_ids(conn, sorted({str(p) for found in parents.values() for p in found} - {str(i) for i in ids}))
    except sqlite3.Error as exc:
        raise ValueError(f"kanban.db is unreadable ({exc}); the Retry's findings ledger cannot be assembled.") from None
    return [{**t, "parents": [p for p in parents.get(str(t["id"]), []) if str(p) not in holds]} for t in tasks]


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


def registered_scope(repo: Mapping[str, Any]) -> dict[str, Any]:
    """The registry entry with its resolved ``forge`` and effective ``host`` (its own, else the forge's default host):
    what every Change URL of Retry evidence must name (`rounds.binder`). An unknown forge or a malformed host names no
    Change (both blank: every finding stays unbound). ``aliases`` holds its slug when no other entry's full name is
    that slug (a report naming it names this Repository), else nothing."""
    try:
        forge = resolve_repo_forge_id(repo)
        host = validate_forge_host(repo["host"], "repos.host") if repo.get("host") is not None \
            else {"github": DEFAULT_GITHUB_HOST, "gitlab": DEFAULT_GITLAB_HOST}.get(forge)
    except ValueError:
        forge, host = "", None
    slug, entries = str(repo.get("slug") or "").strip().lower(), list_repos()
    others = [info for key, info in entries.items() if str(key).lower() != slug]
    unambiguous = slug in {str(key).lower() for key in entries} and not any(
        isinstance(i, Mapping) and str(i.get("repo") or "").strip().lower() == slug for i in others)
    return {**repo, "forge": forge, "host": host, "aliases": [slug] if unambiguous else []}


def unit_eligibility(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                     tasks: list[dict[str, Any]], runs: Mapping[str, Any], *,
                     restricted_names: Optional[Sequence[str]] = ()) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """``(findings ledger, retry_assessment.retry_eligibility)`` of the Unit from the board's linked Cards, the
    Mechanical Verification receipts and the Verify rounds, read-only: one binding (`rounds.binder`) decides both the
    ledger's specialist status and the Retry reasons, so the Build, assessment and amendment agree."""
    linked = linked_cards(board, tasks)
    evidence = Evidence(linked, runs, verify_rounds(workstream, repo), registered_scope(repo), workstream, unit)
    bound = binder(evidence)
    ledger = build_findings_ledger(linked, runs, mechanical_receipts(workstream), unit=unit,
                                   restricted_names=restricted_names, bind=bound)
    return ledger, retry_eligibility(ledger, evidence, bound)


def retry_findings_ledger(workstream: str, board: Optional[str], unit: Optional[str], tasks: list[dict[str, Any]],
                          runs: Mapping[str, Any], *, retry_number: int, max_retries: Optional[int],
                          repo: Mapping[str, Any]) -> str:
    """The generated ``## Findings Ledger`` of a Retry Build Card, read-only; ``""`` for the Unit's first Build.

    A Retry is any Build after an earlier Build Card of the Unit (archived or not), whatever Retry budget that Card's runs
    spent. Refuses (``ValueError``) while any Verify Card of the Unit is unfinished, so a Retry starts from complete
    rounds. It names the findings `retry_eligibility` qualifies as this Retry's reason apart from the repairs owed.
    """
    if not has_build_card(tasks, unit):
        return ""
    unfinished = unfinished_verify_cards(tasks, unit)
    if unfinished:
        raise ValueError(
            f"{unit_label(unit)}: a Retry needs every Verify Card of the Unit finished; still unfinished: "
            f"{', '.join(unfinished)}."
        )
    ledger, eligible = unit_eligibility(workstream, board, repo, unit, tasks, runs,
                                        restricted_names=restricted_scenario_names(workstream))
    return render_findings_ledger(ledger, retry_number=retry_number, max_retries=max_retries,
                                  snapshot=ledger_snapshot(board, str(repo["repo"]), workstream, unit),
                                  qualifying=eligible["reasons"])


QUALIFYING = ("only a required specialist's rejection or a Code Check rejection with an open blocking code finding "
              "does")


def local_target_note(ids: Sequence[str]) -> str:
    """Why findings ``ids`` (`retry_eligibility`'s ``local_target``) give no reason (``""`` for none)."""
    return (f" {', '.join(ids)} concern a local branch target: a finding drives a Retry only on a numbered Change (a "
            "Pull Request at one full head), never an unpublished branch, even once published." if ids else "")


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
