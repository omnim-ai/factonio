"""Read-only Workstream closure projection and Unit Retry budget guards (kanban.db + trail.db), including the
advisory-only and repeated-defect reads of the Retry-limit guard."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Optional

from ..config.config import list_repos, resolve_repo_max_retries
from ..metrics import define_planned_units, load_card_parents, merged_prs_from_trail, workstream_modes_from_trail
from ..metrics.card_scope import build_parents
from ..foundation.store_kanban import (
    WORKSTREAM_SELECT, current_board, open_kanban_ro, query_workstream_cards, read_task_row, resolve_kanban_db_path,
)
from ..foundation.vocabulary import ASSESS_PHASE, MECHANICAL_VERIFY_DECISIONS
from ..trail import (
    assessment_rows, contains_holdout_reference, query_decisions_in_append_order, query_retry_decisions,
    retry_decided_id, workstream_closure_marks_from_trail,
)
from ..metrics.scenario_names import (
    restricted_scenario_names as restricted_scenario_names, workstream_run_dir as _run_dir,
)
from ..metrics.workstream_closure import workstream_closure
from ..verification.panel import (
    card_targets,
    classify_phase_from_card,
    parse_workstream_mode,
    summarize_unit_retries,
)
from ..verification.findings_ledger import (
    build_findings_ledger, has_build_card, newest_round_passed, open_advisories_only, open_non_code_only,
    render_findings_ledger, unfinished_verify_cards, unit_builds,
)
from ..verification.recurrence import (
    INCONSISTENT_EPISODE, PENDING_EPISODE, SPAWN_BUILD, UNAVAILABLE_EPISODE, RetryAuthority, RetrySnapshot, decides_for,
    decision_cards, report_names, retry_authority,
)
from ..verification.retry_assessment import (
    PROMISE_APPROVAL_DECISION, REPEATED_DEFECT, RETRY_LIMIT, SPAWN_ASSESSMENT, AmendmentStamps,
    advisory_only_retry, assessment_card, assessment_idempotency_key, assessment_stamps, creation_agrees, promise_approved, withheld_terms,
)
from ..verification.rounds import SPAWN_VERIFY, retries
from .common import facade, registered_now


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
    ``ts``); `RetryStoreUnavailable` when `trail.db` is unreadable."""
    try:
        return query_decisions_in_append_order(MECHANICAL_VERIFY_DECISIONS, workstream=workstream)
    except (sqlite3.Error, OSError, ValueError):
        raise RetryStoreUnavailable("trail.db is unreadable; the Retry's findings ledger cannot be assembled.") from None


def linked_cards(board: Optional[str], tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``tasks`` with their Kanban ``parents``, so a Verify Card keeps the round of the Build it was linked to, and
    which of them are Builds of any Unit (`build_parents`); `RetryStoreUnavailable` when the links cannot be read."""
    try:
        conn = open_kanban_ro(resolve_kanban_db_path(board), strict=True)
        if conn is None:
            raise sqlite3.OperationalError("the database is missing")
        with closing(conn):
            parents = load_card_parents(conn, [t["id"] for t in tasks], strict=True)
            builds = build_parents(conn, tasks, parents)
    except sqlite3.Error as exc:
        raise RetryStoreUnavailable(
            f"kanban.db is unreadable ({exc}); the Retry's findings ledger cannot be assembled.") from None
    return [{**t, "parents": parents.get(str(t["id"]), []), "build_parents": [], **builds.get(str(t["id"]), {})}
            for t in tasks]


def withheld_names(workstream: str, unit: Optional[str], tasks: list[dict[str, Any]], runs: Mapping[str, Any]
                   ) -> Optional[list[str]]:
    """What no section of any Card generated for ``unit`` may show (`report_names` over the Workstream's hidden scenario
    files): one set for the whole handoff; ``None`` when those files could not be listed (everything is withheld)."""
    names = report_names(tasks, runs, unit, restricted_scenario_names(workstream))
    return None if names is None else sorted(names)


def ledger_snapshot(board: Optional[str], repository: str, workstream: str, unit: Optional[str]) -> dict[str, Any]:
    """The scope a rendered ledger's Finding Evidence is bound to (`findings_ledger.render_finding_evidence`)."""
    return {"board": board or current_board(), "repository": repository, "workstream": workstream, "unit": unit}


def retry_findings_ledger(workstream: str, board: Optional[str], unit: Optional[str], tasks: list[dict[str, Any]],
                          runs: Mapping[str, Any], *, retry_number: int, max_retries: Optional[int],
                          repository: str, budget: Optional[str] = None) -> str:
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
                                   restricted_names=withheld_names(workstream, unit, tasks, runs))
    return render_findings_ledger(ledger, retry_number=retry_number, max_retries=max_retries, budget=budget,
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


def repeat_reason(auth: RetryAuthority, card_id: Any) -> str:
    """Why a repair the allowance would permit waits for the newest Build's assessment ``card_id``."""
    links = auth.evidence.links
    pairs = ", ".join(f"{link['earlier']['id']} (round {link['earlier']['round']}) again in round "
                      f"{link['current']['round']} ({link['current']['id']})" for link in links)
    left = f"{max(auth.limit - auth.used, 0)} of {retries(auth.limit)} remain" if type(auth.limit) is int \
        else "Retry budget remains"
    if auth.decision:
        left += f" under the owner's {auth.decision['choice']} decision {auth.decision['id']}"
    if not links:
        kind = "repeated-defect" if auth.trigger == REPEATED_DEFECT else "Retry-limit"
        return (f"the {kind} assessment Card {card_id} of the newest Build still stops "
                f"the next repair, although {left}: only the owner's decision on it answers it, never a newer Verify "
                "report, a changed limit or silence")
    return (f"a repeated blocking defect stops the next repair for one read-only assessment first, although {left}: "
            f"{pairs}")


def refusal_reason(auth: RetryAuthority, payload: Mapping[str, Any]) -> str:
    """Why the next Build of a Unit is refused (``payload``: the ``retry_limit`` refusal fields)."""
    card_id, early = payload["assessment_task_id"], bool(auth.stop) and auth.verdict["allowed"]
    reason = repeat_reason(auth, card_id) if early else auth.verdict["reason"]
    if auth.stop == PENDING_EPISODE and early and auth.evidence.links and auth.trigger == RETRY_LIMIT:
        reason = (f"{reason}; the newest Build's Retry-limit assessment Card {card_id}, created "
                  "before, answers it (one assessment per Build)")
    elif auth.stop == PENDING_EPISODE and not early and auth.trigger == REPEATED_DEFECT:
        reason = (f"{reason}; the newest Build's repeated-defect assessment Card {card_id}, "
                  "created before, answers it with its diagnosis (one assessment per Build)")
    if auth.used != auth.lifetime:
        reason = f"{reason}; {retries(auth.lifetime)} {'was' if auth.lifetime == 1 else 'were'} used over the Unit's lifetime"
    if auth.problem:
        return f"{reason}; {auth.problem}, so no choice can be recorded or used until it reads again"
    return f"{reason}; {auth.unproven}, so no choice can be recorded until it reads as recorded or that Card completes a " \
        "new run" if auth.unproven else reason


def repair_builds(builds: list[dict[str, Any]], runs: Mapping[str, Any], links: list[dict[str, Any]]
                  ) -> list[tuple[str, Any]]:
    """``(Build Card id, its runs)`` of each repair Build after the earliest linked round, oldest first."""
    first = min(link["earlier"]["round"] for link in links)
    return [(str(b["id"]), runs.get(b["id"])) for b in builds[first:]]


def retry_decision_rows(workstream: str, card_ids: Collection[str]) -> list[dict[str, Any]]:
    """The ``retry_limit_decision`` rows of the Workstream or on its assessment Cards ``card_ids`` in Decision Trail
    append order (`query_retry_decisions`); `RetryStoreUnavailable` if unreadable."""
    try:
        return query_retry_decisions(workstream, card_ids)
    except (sqlite3.Error, OSError, ValueError):
        raise RetryStoreUnavailable("trail.db is unreadable; the Unit's Retry-limit decision cannot be read.") from None


def decided_scope(repo_spec: Any, workstream: Any, unit: Optional[str], card_id: str) -> Callable[[Any], bool]:
    """Which Trail rows answer assessment Card ``card_id`` for this Repository, Workstream and Unit: those naming it
    (`decision_cards`) that may be this scope's (`decides_for`)."""
    slug = (facade().get_repo(repo_spec) or {}).get("slug")
    return lambda row: card_id in decision_cards(row) and decides_for(row, repo_slug=slug, workstream=workstream, unit=unit)


def require_open_episode(auth: RetryAuthority, unit: Optional[str], card_id: str, key: str) -> None:
    """Refuse a decision on ``card_id`` (its idempotency ``key``) unless it can answer the Unit now:
    `RetryStoreUnavailable` while the episode or its governing proof cannot be read; ``ValueError`` when it assesses
    an older Build. A Card from before keys names no Build."""
    refuse_unavailable(unit, auth)
    if key and (auth.current is None or str(auth.current["id"]) != card_id):
        raise ValueError(f"{card_id} is not the assessment Card of the newest Build of {unit_label(unit)}; an earlier "
                         "episode's answer allows no later Build")
    if auth.problem:
        raise unavailable_proof(unit, auth.problem)


def require_deliverable(card: Mapping[str, Any], choice: str, result: Mapping[str, Any], why: Optional[str],
                        hidden: Optional[Collection[str]]) -> None:
    """Refuse a decision whose terms the Trail or the worker it directs could not receive as they are worded
    (`withheld_terms`): ``ValueError`` naming the fields; `RetryStoreUnavailable` while the ``hidden`` names are unknown."""
    if hidden is None:
        raise RetryStoreUnavailable("the restricted names of this Workstream cannot be listed, so whether this decision "
                                    "can be delivered is unknown; nothing was recorded.")
    lost = withheld_terms(card, spawn_records(str(card.get("workstream")), [str(card.get("id"))]), choice, result, why, hidden)
    if lost:
        raise ValueError(f"{choice} cannot be recorded on assessment Card {card.get('id')}: {', '.join(lost)} names a "
                         "restricted file or holds a URL, an absolute or parent path or a secret, which no Card may show; "
                         "word it without that, or complete a new assessment run")


def require_deliverable_answer(decision: Optional[Mapping[str, Any]], tasks: list[dict[str, Any]], workstream: str,
                               hidden: Optional[Collection[str]]) -> None:
    """`require_deliverable` of the recorded ``decision`` an amendment Card is about to carry (``None``: it carries none):
    the owner's reason arrives as it was approved, or no Card starts."""
    card = None if decision is None else assessment_card(tasks, decision["assessment_card_id"])
    if decision is not None and card is not None:
        require_deliverable({**card, "workstream": workstream}, decision["choice"], decision["result"], decision["why"], hidden)


def spawn_records(workstream: str, assessments: Collection[str] = ()) -> list[dict[str, Any]]:
    """The Workstream's assessment, Build and Verify creation records (`SPAWN_ASSESSMENT`, `SPAWN_BUILD`, `SPAWN_VERIFY`)
    and Mechanical Verification receipts in Trail order, then what the Trail holds on the completions and answers of its
    assessment Cards (``assessments`` and every recorded one: `trail.assessment_rows`);
    `RetryStoreUnavailable` when trail.db cannot be read: an unread record is never a proven absence."""
    try:
        rows = query_decisions_in_append_order(
            (SPAWN_ASSESSMENT, SPAWN_BUILD, SPAWN_VERIFY, *MECHANICAL_VERIFY_DECISIONS), workstream=workstream)
        return rows + assessment_rows({*assessments, *(str(r["card_id"]) for r in rows if r["decision"] == SPAWN_ASSESSMENT)})
    except (sqlite3.Error, OSError, ValueError):
        raise RetryStoreUnavailable("trail.db is unreadable, so whether an assessment still awaits the owner is "
                                    "unknown. No Build Card or assessment Card was created.") from None


def unknown_assessment(unit: Optional[str], card_id: str = "") -> "RetryStoreUnavailable":
    """The refusal while the newest Build's assessment, or the Card ``card_id``, is not known
    (`retry_assessment.current_assessment`, `retry_assessment.creation_agrees`)."""
    named = f"Card {card_id}" if _CARD_ID_RE.fullmatch(card_id) else "its Card"
    return RetryStoreUnavailable(
        f"{unit_label(unit)}: the governing assessment Card cannot be read consistently: {named} or the Build it "
        "assessed is lost or no longer reads as this Unit's, or it is no "
        "assessment Card whose header states this Repository, Workstream and Unit and the key, Build and trigger the "
        "Decision Trail recorded when it was created (or that record is lost), so whether an assessment still holds this repair is unknown. No "
        "Build Card or assessment Card was created, nothing was decided and no Retry was spent; retry once that Card "
        "reads consistently again.")


def read_retry_authority(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                         tasks: list[dict[str, Any]], runs: Mapping[str, Any]
                         ) -> tuple[RetryAuthority, Optional[dict[str, Any]]]:
    """``(the Unit's `retry_authority`, its Retry entry)`` over the caller's snapshot ``tasks`` / ``runs`` and the
    keys, links and Trail rows read now. `RetryStoreUnavailable` when a key or a Trail row cannot be read."""
    limit = resolve_repo_max_retries(repo)
    entry = summarize_unit_retries(tasks, runs, max_retries=limit, implicit_unit=True)["by_unit"].get(unit)
    assessments = [str(t["id"]) for t in tasks if classify_phase_from_card(t) == ASSESS_PHASE]
    spawns, decisions = spawn_records(workstream, assessments), retry_decision_rows(workstream, assessments)
    snapshot = RetrySnapshot(
        repo=repo, workstream=workstream, unit=unit, max_retries=limit, mode=resolved_mode(workstream, tasks, runs),
        tasks=linked_cards(board, tasks), runs=runs,
        keys=assessment_keys(workstream, board, unit, tasks, unit_builds(tasks, unit)), decisions=decisions,
        spawns=spawns, restricted=restricted_scenario_names(workstream))
    return retry_authority(snapshot, entry), entry


def refuse_unavailable(unit: Optional[str], auth: RetryAuthority) -> None:
    """`RetryStoreUnavailable` while the authority's governing assessment is not known or its recorded proof cannot be
    read or used: nothing is created, decided or spent."""
    if auth.stop == INCONSISTENT_EPISODE:
        raise unknown_assessment(unit)
    if auth.stop == UNAVAILABLE_EPISODE:
        raise unavailable_proof(unit, auth.problem)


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
    if not creation_agrees(card, spawn_records(str(card["workstream"]), [card_id]), key=str(card["idempotency_key"] or ""),
                           repo_slug=repo["slug"] if repo else None):
        raise unknown_assessment(unit, card_id)
    return card


def unavailable_proof(unit: Optional[str], problem: str) -> "RetryStoreUnavailable":
    """The refusal while the governing proof cannot be read or used (``problem``)."""
    return RetryStoreUnavailable(
        f"{unit_label(unit)}: {problem}, so what may happen to this repair is unknown. No Build Card or assessment "
        "Card was created, nothing was decided and no Retry was spent; retry once that record reads as it was "
        "recorded.")


class RetryStoreUnavailable(ValueError):
    """`kanban.db` or `trail.db` cannot be read (or reads inconsistently), so what may happen is unknown; nothing was
    recorded or created. Never an invalid request."""


def assessment_keys(workstream: str, board: Optional[str], unit: Optional[str], tasks: list[dict[str, Any]],
                    builds: list[dict[str, Any]]) -> dict[str, str]:
    """``{Card id: its assessment key}`` for the guard's snapshot ``tasks``, read strictly. `RetryStoreUnavailable`
    when the keys cannot be read or the newest Build's names a Card outside the snapshot: an unknown episode
    authorizes no Build and no second assessment."""
    key = assessment_idempotency_key(workstream, unit, str(builds[-1]["id"]) if builds else "")
    try:
        conn = open_kanban_ro(resolve_kanban_db_path(board), strict=True)
        if conn is None:
            raise sqlite3.OperationalError("kanban.db is missing")
        with closing(conn):
            keys = {str(r[0]): str(r[1]) for r in conn.execute(
                "SELECT id, idempotency_key FROM tasks WHERE idempotency_key = ? OR idempotency_key GLOB "
                "'retry-assessment:*'", (key,))}
    except sqlite3.Error as exc:
        why = f"its key cannot be read ({type(exc).__name__})"
    else:
        snapshot = {str(t.get("id")) for t in tasks}
        if all(i in snapshot for i, k in keys.items() if k == key):
            return {i: k for i, k in keys.items() if i in snapshot}
        why = "its key names a Card the Workstream's snapshot cannot be read with"
    raise RetryStoreUnavailable(
        f"{unit_label(unit)}: the newest Build's assessment Card cannot be read: {why}, so whether an assessment "
        "still awaits the owner is unknown. No Build Card or assessment Card was created; retry once kanban.db reads "
        "consistently.")


def retry_cards(workstream: Any, board: Optional[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status != "ok":
        raise RetryStoreUnavailable(f"kanban.db is {status}; the assessment Card cannot be read.")
    return tasks, runs


def _admission(auth: RetryAuthority) -> tuple[Any, ...]:
    return (auth.allowed, auth.verdict, auth.decision, auth.stop, auth.problem, auth.evidence, auth.used, auth.limit, auth.hidden)


def require_same_admission(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                           before: RetryAuthority) -> None:
    """The Build guard's decision ``before`` read again at the write it allowed: `RetryStoreUnavailable` when a record it
    rests on was lost or changed since, so nothing is seeded, created or spent on it."""
    tasks, runs = retry_cards(workstream, board)
    now, _ = read_retry_authority(workstream, board, registered_now(repo["slug"]), unit, tasks, runs)
    refuse_unavailable(unit, now)
    if _admission(now) != _admission(before):
        raise RetryStoreUnavailable(f"{unit_label(unit)}: the evidence or owner decision this Card rests on changed while it "
                                    "was being prepared. No Card was created and no Retry was spent; ask again.")


def current_change(builds: list[dict[str, Any]], runs: Mapping[str, Any]) -> str:
    """The Change the Unit's newest Build that recorded one is on: ``owner/repo#N`` or ``branch@head_sha``."""
    for build in reversed(builds):
        pr, local = card_targets(build, list(runs.get(build["id"]) or []))
        if pr is not None:
            return f"`{pr['repo']}#{int(pr['number'])}`"
        if local is not None:
            return f"`{local['branch']}@{local['head_sha']}`"
    return "none recorded on the Unit's Build Cards"


def decided_id(conn: sqlite3.Connection, decision: str, card_id: str, mine: Optional[Callable[[Any], bool]]
               ) -> Optional[str]:
    if mine is not None:
        return retry_decided_id(conn, card_id, mine)
    row = conn.execute("SELECT id FROM decisions WHERE decision = ? AND card_id = ? LIMIT 1",
                       (decision, card_id)).fetchone()
    return None if row is None else str(row[0])
