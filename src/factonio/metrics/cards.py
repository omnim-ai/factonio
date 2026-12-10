"""Thread Cards over `kanban.db` (read-only): card rows, runs, parents, verdict/attention counts, and the
additive workstream (mode, report, fix-round budget, merged PRs) and `/arena` summary enrichment.

Patchable seams (``list_repos``, ``resolve_default_max_retries``, ``get_root_hermes_home_path``,
``list_arena_summaries``, ``workstream_modes_from_trail``, ``workstream_repos_from_trail``, ``merged_prs_from_trail``,
``published_changes_from_trail``,
``mechanical_verify_from_trail``, ``governing_decisions_from_trail``,
``read_live_check_progress``, ``_open_ro``, ``_table_columns``, ``logger``) are looked up on the `metrics` facade at call time, so
``mock.patch("factonio.metrics.<name>")`` reaches them.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import sys
import time
from contextlib import closing, nullcontext
from pathlib import Path
from types import ModuleType
from typing import Any, Iterable, Mapping, Optional, Sequence

from ..config.config import infer_model_vendor, resolve_repo_max_retries
from ..foundation.registries import resolve_repo_forge_id
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    WORKSTREAM_SELECT,
    chunked_in_query,
    load_runs_by_task,
    open_kanban_ro,
    query_workstream_cards,
    query_workstreams_cards,
    read_snapshot,
)
from ..trail import merge_live_gates
from ..foundation.validators import (
    OWNER_REPO_RE, SLUG_RE, is_full_sha, is_local_only_entry, safe_workstream_dirname, validate_repo_path,
)
from ..verification.panel import (
    card_targets,
    card_verdict,
    classify_phase,
    evaluate_workstream_closure,
    parse_arena_tag,
    parse_json_dict,
    parse_panel_tag,
    parse_unit_slug,
    parse_workstream_mode,
    summarize_unit_retries,
    text_or_none,
)
from ..foundation.vocabulary import (
    HOLDOUT_REDACTED,
    INCONCLUSIVE_VERDICTS,
    PLUGIN_ID,
    REJECT_VERDICTS,
    VERIFY_PHASES,
    WORKER_PROFILE,
    contains_holdout_reference,
)
from .card_summaries import enrich_with_summaries, latest_run_starts
from .workstream_summary import (
    barrier_str,
    card_unit_key,
    empty_session,
    is_superseded_block,
    is_superseded_verdict,
    key_is_merged,
    order_workstreams,
    positive_int,
    public_governing_row,
    session_counts,
    summarize_workstream,
    workstream_unresolved_attention,
)


def _facade() -> ModuleType:
    """The `metrics` package facade: patchable seams resolve there at call time."""
    return sys.modules[__name__.rpartition(".")[0]]


_REPO_STAMP_RE = re.compile(r"^- Repository: `([^`\n]+)`", re.MULTILINE)

_COUNT_KEYS = ("running", "blocked", "triage", "ready", "done", "todo", "review")

# Run outcomes that are not failures: a clean latest run clears any stale error.
_CLEAN_OUTCOMES = frozenset({"completed", "review_requested", "changes_requested", "scheduled", "approved"})


def _empty_counts() -> dict[str, int]:
    counts = {k: 0 for k in _COUNT_KEYS}
    counts.update({"rejected": 0, "inconclusive": 0, "attention": 0, "unresolved_attention": 0, "total": 0})
    return counts


# Legacy private names (older callers and tests); the rules live in the `workstream_summary` pure core.
_barrier_str = barrier_str
_positive_int = positive_int
_card_unit_key = card_unit_key
_key_is_merged = key_is_merged
_is_superseded_block = is_superseded_block
_is_superseded_verdict = is_superseded_verdict


def _unresolved_attention_count(
    cards: Iterable[Mapping[str, Any]], *, merged_prs_by_workstream: Optional[Mapping[str, Sequence[Any]]] = None,
    governing_by_workstream: Optional[Mapping[str, Optional[Sequence[Mapping[str, Any]]]]] = None,
    coverage_by_workstream: Optional[Mapping[str, Sequence[Mapping[str, Any]]]] = None,
) -> int:
    """Cards that are blocked, in triage, or carry an unresolved reject / inconclusive (each counted once).

    Cards are grouped by ``workstream or ""``; ``cards`` are already non-archived (filtered in SQL). A
    non-``needs_input`` block or triage card superseded inside its unit is resolved, every card of a
    PR unit confirmed merged in ``merged_prs_by_workstream`` (`GET /cards` ``merged_prs``) is settled, and a verdict
    an owner countersign in ``governing_by_workstream`` (`GET /cards` ``governing_trail``) covers is resolved; that
    coverage is decided over ``coverage_by_workstream`` (the complete live workstream) when given, never a page.
    """
    by_workstream: dict[str, list[Mapping[str, Any]]] = {}
    for card in cards:
        by_workstream.setdefault(str(card.get("workstream") or ""), []).append(card)
    merged = merged_prs_by_workstream or {}
    governing, coverage = governing_by_workstream or {}, coverage_by_workstream or {}
    return sum(workstream_unresolved_attention(group, merged.get(t) or (), governing.get(t), coverage.get(t))
               for t, group in by_workstream.items())


def _active_duration_seconds(runs: list[dict[str, Any]], now_ts: float) -> Optional[int]:
    """Sum of run durations, including live elapsed time for an in-flight run."""
    total = 0.0
    seen = False
    for run in runs:
        started = run.get("started_at")
        if started is None:
            continue
        try:
            start_f = float(started)
            ended = run.get("ended_at")
            end_f = float(ended) if ended is not None else now_ts
        except (TypeError, ValueError):
            continue
        seen = True
        total += max(0.0, end_f - start_f)
    return int(total) if seen else None


def _card_summary(task: dict[str, Any], status: str, runs: list[dict[str, Any]]) -> Optional[str]:
    for run in reversed(runs):
        text = text_or_none(run.get("summary"))
        if text:
            return text
    if status not in ("blocked", "triage"):
        return text_or_none(task.get("result"))
    return None


def _card_last_error(task: dict[str, Any], status: str, runs: list[dict[str, Any]]) -> Optional[str]:
    if runs:
        last = runs[-1]
        if last.get("outcome") in _CLEAN_OUTCOMES:
            return None
        err = text_or_none(last.get("error"))
        if err:
            return err
    if status != "done":
        return text_or_none(task.get("last_failure_error"))
    return None


_REPORT_NAME = "investigation.md"
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def _report_exists(runs_root: Path, workstream: str) -> bool:
    """True when ``<runs_root>/<safe workstream>/investigation.md`` is a non-empty regular file.

    Only the trusted ``runs_root`` anchor is resolved (``realpath``); the workstream directory and the report are
    opened relative to pinned descriptors with ``O_NOFOLLOW`` and checked with ``fstat``, so a card can never
    point this check at another path and a symlink, directory or FIFO reads as absent (``False``).
    """
    fds: list[int] = []
    try:
        fds.append(os.open(os.path.realpath(runs_root), _DIR_FLAGS))
        fds.append(os.open(safe_workstream_dirname(workstream), _DIR_FLAGS, dir_fd=fds[-1]))
        fds.append(os.open(_REPORT_NAME, _FILE_FLAGS, dir_fd=fds[-1]))
        st = os.fstat(fds[-1])
        return stat.S_ISREG(st.st_mode) and st.st_size > 0
    except (OSError, ValueError, NotImplementedError):
        return False
    finally:
        for fd in fds:
            os.close(fd)


def _card_repo(card: Mapping[str, Any]) -> Optional[str]:
    for target in (card.get("pr"), card.get("local_target")):
        repo = target.get("repo") if isinstance(target, Mapping) else None
        if isinstance(repo, str) and repo.strip():
            return repo.strip()
    return None


def _registered_repo(needle: Optional[str], repos: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The registry entry whose slug or ``owner/repo`` equals ``needle`` (case-insensitive)."""
    key = (needle or "").strip().lower()
    if not key:
        return None
    for slug, info in repos.items():
        if isinstance(info, Mapping) and key in (str(slug).lower(), str(info.get("repo") or "").lower()):
            return info
    return None


def _workstream_prefix_repo(workstream: str, repos: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """Longest registered ``slug-`` / ``owner-name-`` prefix of ``workstream`` (`make_workstream` naming)."""
    best: tuple[int, Optional[Mapping[str, Any]]] = (0, None)
    for slug, info in repos.items():
        if not isinstance(info, Mapping):
            continue
        for base in {SLUG_RE.sub("-", str(name).lower()).strip("-") for name in (slug, info.get("repo") or "")}:
            if base and (workstream == base or workstream.startswith(base + "-")) and len(base) > best[0]:
                best = (len(base), info)
    return best[1]


def _body_repo(card: Mapping[str, Any]) -> Optional[str]:
    """The orchestrator-stamped ``- Repository: `owner/repo``` line of a card body, else ``None``."""
    body = card.get("body")
    match = _REPO_STAMP_RE.search(body) if isinstance(body, str) else None
    return match.group(1).strip() if match else None


def _repo_needles(cards_newest_first: Sequence[Mapping[str, Any]], trail_repo: Optional[str]) -> Iterable[Optional[str]]:
    """The shared repo resolution chain: each card's PR / local target then ``- Repository:`` stamp, then the
    trail slug (the registered workstream prefix is the callers' last fallback)."""
    for card in cards_newest_first:
        yield _card_repo(card)
        yield _body_repo(card)
    yield trail_repo


def _resolve_repo_max_retries(
    workstream: str,
    cards_for_workstream: Sequence[Mapping[str, Any]],
    trail_repo: Optional[str],
    repos: Mapping[str, Any],
    default_max: Any,
) -> Optional[int]:
    """Retry budget of the workstream's registered repo: the newest card whose PR / local target or
    ``- Repository:`` stamp names a registered repo, else the trail slug, else the workstream prefix.

    ``None`` when no registered repo resolves or the configured budget is not a positive ``int``
    (``default_max`` is already ``None`` when config.yaml is corrupt or unreadable).
    """
    card_infos = (
        _registered_repo(needle, repos) for card in cards_for_workstream for needle in (_card_repo(card), _body_repo(card))
    )
    # Not `_repo_needles`: an empty (falsy) card-matched entry must still fall through to the trail slug.
    info = (
        next((i for i in card_infos if i is not None), None)
        or _registered_repo(trail_repo, repos)
        or _workstream_prefix_repo(workstream.lower(), repos)
    )
    if info is None:
        return None
    # A present key is authoritative (explicit null fails closed); only an omitted key inherits the default.
    return resolve_repo_max_retries(info, default_max=default_max)


def _repo_path(value: Any) -> Optional[str]:
    try:
        return validate_repo_path(value)
    except ValueError:
        return None


def resolve_workstream_repo(
    workstream: str,
    cards_for_workstream: Sequence[Mapping[str, Any]],
    trail_repo: Optional[str],
    repos: Mapping[str, Any],
) -> Optional[str]:
    """Public ``owner/repo`` of the workstream, PR or not: the first `_repo_needles` value that is (or names a
    registered slug of) a valid repo path, else the registered repo whose prefix names the workstream.

    Fails closed to ``None`` when nothing resolves or the first barrier-tainted candidate is reached (a
    ``HOLDOUT_REDACTED`` ``trail_repo`` marks a tainted newest trail slug: no older row or prefix stands in).
    """
    for needle in _repo_needles(cards_for_workstream, trail_repo):
        if needle is None:
            continue
        info = _registered_repo(needle, repos)
        candidate = info.get("repo") if info is not None else needle
        if needle == HOLDOUT_REDACTED or contains_holdout_reference(needle) or contains_holdout_reference(candidate):
            return None
        if (repo := _repo_path(candidate)) is not None:
            return repo
    info = _workstream_prefix_repo(workstream.lower(), repos)
    return _repo_path(info.get("repo")) if info is not None else None


def _repo_cards(snapshot: WorkstreamSnapshot, page_cards: Sequence[Mapping[str, Any]]) -> Sequence[Mapping[str, Any]]:
    """Newest-first cards for repo inference: the full workstream snapshot (never the ``limit`` page) when readable."""
    return list(reversed(snapshot[0])) if snapshot is not None else page_cards


def _collect_card_prs_by_workstream(cards: Iterable[Mapping[str, Any]]) -> dict[str, set[tuple[str, int]]]:
    """``{workstream: {(owner/repo lowercase, pr_number)}}`` for the PRs present on each workstream's cards."""
    out: dict[str, set[tuple[str, int]]] = {}
    for card in cards:
        pr, workstream = card.get("pr"), card.get("workstream")
        if not isinstance(pr, Mapping) or not isinstance(workstream, str) or not workstream:
            continue
        repo, number = pr.get("repo"), _positive_int(pr.get("number"))
        if isinstance(repo, str) and repo.strip() and number is not None:
            out.setdefault(workstream, set()).add((repo.strip().lower(), number))
    return out


def _published_match(target: Mapping[str, Any], entry: Mapping[str, Any]) -> bool:
    """An exact ``(repo, branch, head_sha)`` match (repo case-insensitive, SHA lowercased; ``base_branch`` equal
    when both name one) of a local target against a published Change entry."""
    repo, branch, head, base = (target.get(k) for k in ("repo", "branch", "head_sha", "base_branch"))
    if not isinstance(repo, str) or not isinstance(branch, str) or not isinstance(head, str):
        return False
    if repo.strip().lower() != entry["repo"].lower() or branch != entry["branch"]:
        return False
    if head.strip().lower() != entry["head_sha"]:
        return False
    return not (isinstance(base, str) and base and entry.get("base_branch") and base != entry["base_branch"])


def promote_published_cards(
    cards: Iterable[dict[str, Any]], published_by_ws: Mapping[str, Sequence[Mapping[str, Any]]]
) -> None:
    """Stamp ``pr`` (``{repo, number, change_id, url, head_sha, published: True}``) onto each card without one whose
    dict ``local_target`` exactly matches one of its workstream's published Changes (`published_changes_from_trail`);
    ``local_target`` is kept. Pure and idempotent: mutates the freshly built card rows in place, no I/O."""
    for card in cards:
        target, workstream = card.get("local_target"), card.get("workstream")
        if card.get("pr") is not None or not isinstance(target, Mapping) or not isinstance(workstream, str):
            continue
        entry = next((e for e in published_by_ws.get(workstream) or () if _published_match(target, e)), None)
        if entry is not None:
            n = entry["change_id"]
            card["pr"] = {"repo": entry["repo"], "number": n, "change_id": n, "url": entry["url"],
                          "head_sha": entry["head_sha"], "published": True}


def _borrowed(trail_conn: Optional[sqlite3.Connection]) -> dict[str, Any]:
    """``conn=`` for a `trail` reader only when the caller lends its open `trail.db` (patched seams keep their
    historical signature otherwise)."""
    return {"conn": trail_conn} if trail_conn is not None else {}


def _promote_published(
    workstream_ids: Sequence[str], trail_db: Optional[Path], *card_groups: Iterable[dict[str, Any]],
    trail_conn: Optional[sqlite3.Connection] = None,
) -> None:
    """`promote_published_cards` over every card group against the workstreams' published Changes (read-only)."""
    published = _facade().published_changes_from_trail(
        workstream_ids, db_path=trail_db, **_borrowed(trail_conn)) if workstream_ids else {}
    if published:
        for group in card_groups:
            promote_published_cards(group, published)


def _repo_aliases(repos: Mapping[str, Any]) -> dict[str, str]:
    """Lowercase slug and ``owner/repo`` keys onto each registered repo's canonical ``owner/repo``."""
    aliases: dict[str, str] = {}
    for slug, info in repos.items():
        full = info.get("repo") if isinstance(info, Mapping) else None
        if isinstance(full, str) and OWNER_REPO_RE.match(full) and not contains_holdout_reference(full):
            aliases[str(slug).lower()] = full
            aliases[full.lower()] = full
    return aliases


_GATE_FORGES = ("github", "gitlab")


def _remote_repo_index(repos: Mapping[str, Any]) -> dict[str, tuple[str, str, str]]:
    """Lowercase ``owner/repo`` and slug keys onto ``(slug, forge, owner/repo)`` of each registered GitHub / GitLab repository
    (local-forge, local-only and unreadable entries are left out)."""
    index: dict[str, tuple[str, str, str]] = {}
    for slug, info in repos.items():
        if not isinstance(info, Mapping) or not isinstance(info.get("repo"), str) or is_local_only_entry(info):
            continue
        try:
            forge = resolve_repo_forge_id(info)
        except ValueError:
            continue
        if forge in _GATE_FORGES:
            hit = (str(info.get("slug") or slug), forge, info["repo"].strip())
            index[info["repo"].strip().lower()] = hit
            index.setdefault(str(slug).lower(), hit)
    return index


def change_gate_targets(cards: Iterable[Mapping[str, Any]], repos: Mapping[str, Any]) -> list[dict[str, Any]]:
    """``{forge, repo, repo_slug, change_id, head_sha}`` of each distinct numbered remote Change (GitHub PR / GitLab MR) on
    ``cards`` whose repository is registered on a numbered forge; ``head_sha`` is the first full SHA in card order."""
    index = _remote_repo_index(repos)
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for card in cards:
        pr = card.get("pr")
        if not isinstance(pr, Mapping) or not isinstance(pr.get("repo"), str):
            continue
        hit, number = index.get(pr["repo"].strip().lower()), _positive_int(pr.get("number"))
        if hit is None or number is None:
            continue
        target = out.setdefault((hit[0], number), {"forge": hit[1], "repo": hit[2], "repo_slug": hit[0],
                                                   "change_id": number, "head_sha": None})
        if target["head_sha"] is None and is_full_sha(pr.get("head_sha")):
            target["head_sha"] = str(pr["head_sha"]).lower()
    return list(out.values())


def open_gate_targets(entry: Mapping[str, Any], targets: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The `repos.kick_gate_refresh_if_due` targets of one `thread_cards` workstream ``entry``: none once it is
    ``closed``, else each of ``targets`` (`change_gate_targets`) flagged ``merged`` when its Change landed."""
    if entry.get("closed") is True:
        return []
    merged = {(str(m.get("repo") or "").lower(), m.get("number")) for m in entry.get("merged_prs") or ()
              if isinstance(m, Mapping)}
    return [{**t, "merged": (str(t["repo"]).lower(), t["change_id"]) in merged} for t in targets]


def _registry_snapshot() -> tuple[Optional[dict[str, Any]], Any]:
    """``(repos, default_max_retries)`` read-only from the root profile; fail-closed ``(None, None)`` when the
    registry is unreadable (an absent ``repos.json`` reads as ``{}``)."""
    try:
        repos = _facade().list_repos()
        default_max = _facade().resolve_default_max_retries()
    except (ImportError, OSError, ValueError, TypeError) as exc:  # the enrichment degrades; /cards never fails
        _facade().logger.debug("factonio metrics: repo registry unavailable: %s", exc)
        return None, None
    return (repos if isinstance(repos, dict) else None), default_max


_UNIT_FIELDS = (
    "card_ids", "card_count", "run_count", "executions", "retries", "max_retries", "retries_remaining",
    "budget_exhausted",
)


WorkstreamSnapshot = Optional[tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]]


def _workstream_snapshot(
    db_path: Optional[Path], workstream: str, assignee: str, conn: Optional[sqlite3.Connection] = None
) -> WorkstreamSnapshot:
    """``(rows with "pr" and "local_target", runs_by_task)`` for every card of ``workstream`` (archived included,
    never paginated); both `card_targets` halves are kept so repo inference sees unpublished local Builds.

    A supplied ``conn`` is reused. ``None`` when `kanban.db` is missing or unreadable (fail closed).
    """
    if db_path is None:
        return None
    status, tasks, runs = query_workstream_cards(
        db_path, workstream=workstream, assignee=assignee, open_ro=_facade()._open_ro, conn=conn
    )
    if status != "ok":
        return None
    return [_snapshot_row(t, runs.get(t["id"], [])) for t in tasks], runs


def _load_snapshots(
    conn: Optional[sqlite3.Connection], db_path: Optional[Path], workstream_ids: list[str], assignee: str,
    strict: bool = False,
) -> dict[str, WorkstreamSnapshot]:
    """Every workstream's full snapshot over the request's one connection (``None`` each when it is unusable;
    ``strict`` raises ``sqlite3.DatabaseError`` instead)."""
    if conn is None or db_path is None or not workstream_ids:
        return {t: None for t in workstream_ids}
    if len(workstream_ids) == 1:
        out = {workstream_ids[0]: _workstream_snapshot(db_path, workstream_ids[0], assignee, conn=conn)}
    else:
        status, tasks, runs = query_workstreams_cards(db_path, workstreams=workstream_ids, assignee=assignee,
                                                      conn=conn)
        out = {t: ([_snapshot_row(r, runs.get(r["id"], [])) for r in tasks.get(t, [])], runs)
               if status == "ok" else None for t in workstream_ids}
    if strict and any(snap is None for snap in out.values()):
        raise sqlite3.DatabaseError("kanban.db workstream snapshot unreadable")
    return out


def _open_ro_safe(db_path: Optional[Path]) -> Optional[sqlite3.Connection]:
    """The request's one read-only `kanban.db` connection, or ``None`` (fail closed, never a raise).

    The default opener runs strict and is probed once, so a missing, ``chmod 000``, directory, dangling-symlink or
    corrupt database reads as absent; a patched ``factonio.metrics._open_ro`` seam is called as-is.
    """
    if db_path is None:
        return None
    opener = _facade()._open_ro
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = open_kanban_ro(db_path, strict=True) if opener is open_kanban_ro else opener(db_path)
        if conn is not None:
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        return conn
    except (sqlite3.Error, OSError):
        if conn is not None:
            conn.close()
        return None


def _snapshot_row(task: dict[str, Any], runs: list[dict[str, Any]]) -> dict[str, Any]:
    pr, local_target = card_targets(task, runs)
    return {**task, "pr": pr, "local_target": local_target}


def _unit_projection(
    snapshot: WorkstreamSnapshot,
    *,
    mode: Optional[str],
    report_exists: bool,
    max_retries: Optional[int],
    merged_prs: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """``{closed, closed_reason, units}`` over a full workstream snapshot; ``None`` fails closed (never ``closed``)."""
    if snapshot is None:
        return {"closed": False, "closed_reason": None, "units": {}}
    rows, runs = snapshot
    closure = evaluate_workstream_closure(mode, rows, merged_prs, report_exists=report_exists)
    by_unit = summarize_unit_retries(rows, runs, max_retries=max_retries)["by_unit"]
    return {
        "closed": closure["closed"] is True,
        "closed_reason": closure["reason"],
        "units": {str(slug): {k: entry[k] for k in _UNIT_FIELDS} for slug, entry in by_unit.items()},
    }


def _workstream_card_mode(snapshot: WorkstreamSnapshot, page_mode: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    """Card-stamped ``{mode, report_path}`` from every live card of the full workstream snapshot (never the
    ``limit`` page); only an unreadable snapshot falls back to the displayed page's stamp."""
    if snapshot is None:
        return page_mode or {}
    rows, runs = snapshot
    live_newest_first = [r for r in reversed(rows) if r.get("status") != "archived"]
    return next(iter(_stamp_card_modes(live_newest_first, runs).values()), {})


def _define_planned_units(snapshot: WorkstreamSnapshot, mode: Optional[str]) -> Optional[int]:
    """``planned_units`` from the latest done canonical (non-Arena-candidate) ``define`` card's latest run;
    ``None`` fails closed (unreadable snapshot, ``investigate``, or an absent / non-positive-int value)."""
    if snapshot is None or mode == "investigate":
        return None
    rows, runs_by_task = snapshot
    row = next((r for r in reversed(rows) if r.get("status") == "done" and classify_phase(r) == "define"
                and (parse_arena_tag(r.get("body")) or {}).get("role") != "candidate"), None)
    runs = runs_by_task.get(row["id"], []) if row is not None else []
    if not runs:
        return None
    return _positive_int(parse_json_dict(runs[-1].get("metadata")).get("planned_units"))


GateTargets = dict[str, list[dict[str, Any]]]


def _resolve_workstreams(
    workstream_ids: list[str],
    card_modes: Mapping[str, dict[str, Any]],
    *,
    trail_db: Optional[Path] = None,
    cards: Sequence[Mapping[str, Any]] = (),
    db_path: Optional[Path] = None,
    assignee: str = WORKER_PROFILE,
    snapshots: Optional[Mapping[str, WorkstreamSnapshot]] = None,
    gate_targets: Optional[GateTargets] = None,
    trail_conn: Optional[sqlite3.Connection] = None,
    live_checks: Optional[Mapping[str, list[dict[str, Any]]]] = None,
) -> dict[str, dict[str, Any]]:
    """``{workstream: {mode, read_only, report_exists, repo, max_retries, merged_prs,
    mechanical_verifications, closed, closed_reason, units, planned_units, governing_trail, change_gates}}``;
    ``change_gates`` holds the stored public Merge Gate snapshot of each registered remote Change on the workstream's
    cards (`change_gate_targets`, `trail.read_gate_snapshots_for_targets`), whose targets also fill the optional
    ``gate_targets`` sink per workstream; ``mechanical_verifications`` merges completed receipts with
    active live Mechanical Verification progress per ``(repo_slug, target)`` (`merge_live_gates`); ``governing_trail``
    is every panel, design and merged-PR `trail.db` row of the workstream, unwindowed and projected to its allowlisted
    public shape (`public_governing_row`; ``None``: `trail.db` unreadable).

    ``snapshots`` are the workstreams' full snapshots preloaded on the caller's connection; when omitted they are
    batch-loaded over one fresh connection. A lent ``trail_conn`` serves every `trail.db` read (`_borrowed`); a lent
    ``live_checks`` (`read_live_check_progress` of these workstreams) replaces the live progress read.
    Strictly read-only (never mkdir, never creates `kanban.db` /
    `trail.db` / `repos.json` / `config.yaml`).
    """
    if snapshots is None:
        conn = _open_ro_safe(db_path) if workstream_ids else None
        with closing(conn) if conn is not None else nullcontext():
            snapshots = _load_snapshots(conn, db_path, workstream_ids, assignee)
    lent = _borrowed(trail_conn)
    trail_modes = _facade().workstream_modes_from_trail(workstream_ids, db_path=trail_db, **lent)
    runs_root = _facade().get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "runs"
    registry, default_max = _registry_snapshot() if workstream_ids else ({}, None)
    repos = registry if registry is not None else {}
    trail_repos = _facade().workstream_repos_from_trail(workstream_ids, db_path=trail_db, **lent)
    newest_trail_repos = _facade().workstream_repos_from_trail(workstream_ids, db_path=trail_db, fail_closed=True,
                                                               **lent)
    # Merge correlation spans every workstream card, so closure never depends on the displayed page (`limit`).
    snapshot_rows = [row for snap in snapshots.values() if snap is not None for row in snap[0]]
    merged = _facade().merged_prs_from_trail(
        workstream_ids, card_prs_by_workstream=_collect_card_prs_by_workstream([*cards, *snapshot_rows]),
        repo_aliases=_repo_aliases(repos), db_path=trail_db, **lent,
    )
    gates = _facade().mechanical_verify_from_trail(workstream_ids, db_path=trail_db, **lent)
    governing = _facade().governing_decisions_from_trail(workstream_ids, db_path=trail_db, **lent)
    live = _facade().read_live_check_progress(workstream_ids) if live_checks is None else live_checks
    page_by_workstream: dict[Any, list[Mapping[str, Any]]] = {}
    for c in cards:
        page_by_workstream.setdefault(c.get("workstream"), []).append(c)
    out: dict[str, dict[str, Any]] = {}
    for workstream in workstream_ids:
        snapshot = snapshots.get(workstream)
        card = _workstream_card_mode(snapshot, card_modes.get(workstream))
        mode = (trail_modes.get(workstream) or {}).get("mode") or card.get("mode")
        entry: dict[str, Any] = {"mode": mode, "read_only": False, "report_exists": False}
        if mode == "investigate":
            entry["read_only"] = True
            entry["report_exists"] = _report_exists(runs_root, workstream)
        repo_cards = _repo_cards(snapshot, page_by_workstream.get(workstream, []))
        # Fail closed before any fallback: an unreadable snapshot, `repos.json` or `trail.db` (governing ``None``).
        stores_readable = snapshot is not None and registry is not None and governing.get(workstream) is not None
        entry["repo"] = (
            resolve_workstream_repo(workstream, repo_cards, newest_trail_repos.get(workstream), repos)
            if stores_readable else None
        )
        entry["max_retries"] = _resolve_repo_max_retries(
            workstream, repo_cards, trail_repos.get(workstream), repos, default_max
        )
        entry["merged_prs"] = merged.get(workstream, [])
        entry["mechanical_verifications"] = merge_live_gates(gates.get(workstream, []), live.get(workstream, []))
        entry.update(_unit_projection(
            snapshot, mode=mode, report_exists=entry["report_exists"],
            max_retries=entry["max_retries"], merged_prs=entry["merged_prs"],
        ))
        entry["planned_units"] = _define_planned_units(snapshot, mode)
        rows = governing.get(workstream, [])
        entry["governing_trail"] = None if rows is None else [public_governing_row(r) for r in rows]
        gate_cards = [*page_by_workstream.get(workstream, []), *(snapshot[0] if snapshot is not None else [])]
        targets = change_gate_targets(gate_cards, repos)
        if gate_targets is not None:
            gate_targets[workstream] = targets
        entry["change_gates"] = _facade().read_gate_snapshots_for_targets(targets)
        out[workstream] = entry
    return out


Loaded = tuple[dict[str, Any], dict[str, dict[str, Any]], list[str], dict[str, Optional[float]],
               dict[str, list[dict[str, Any]]]]


def _complete_live_cards(
    conn: Optional[sqlite3.Connection], page: Sequence[dict[str, Any]], snapshots: Mapping[str, WorkstreamSnapshot],
    assignee: str, strict: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Every in-scope workstream's complete live Thread Cards: the page's own when it already holds every live card
    of the workstream snapshot, else one batched `_workstream_key_cards` read over the same connection (only for the
    clipped workstreams). An unreadable snapshot or read yields ``[]`` (fail closed: no countersign coverage)."""
    on_page: dict[str, list[dict[str, Any]]] = {}
    for card in page:
        on_page.setdefault(str(card.get("workstream") or ""), []).append(card)
    out: dict[str, list[dict[str, Any]]] = {}
    clipped: list[str] = []
    for workstream, snapshot in snapshots.items():
        mine = on_page.get(workstream, [])
        if snapshot is None or conn is None:
            out[workstream] = []
        elif {str(r["id"]) for r in snapshot[0] if r.get("status") != "archived"} == {str(c["id"]) for c in mine}:
            out[workstream] = mine
        else:
            clipped.append(workstream)
    if clipped and conn is not None:
        try:
            loaded: list[dict[str, Any]] = _workstream_key_cards(conn, clipped, assignee)
        except sqlite3.Error:
            if strict:
                raise
            loaded = []
        for workstream in clipped:
            out[workstream] = [c for c in loaded if c.get("workstream") == workstream]
    return out


def _load_thread_cards(
    db_path: Path,
    *,
    session_id: Optional[str],
    workstream: Optional[str],
    assignee: str,
    limit: Optional[int],
    ungrouped: bool,
    trail_db: Optional[Path],
    gate_targets: Optional[GateTargets] = None,
    workstreams: Optional[Sequence[str]] = None,
    conn: Optional[sqlite3.Connection] = None,
    trail_conn: Optional[sqlite3.Connection] = None,
    live_checks: Optional[Mapping[str, list[dict[str, Any]]]] = None,
) -> Loaded:
    """``({cards, counts}, workstreams, workstream ids, run starts, complete live cards per workstream)`` read over
    ONE `kanban.db` connection and read transaction (the caller's lent ``conn`` when given: never closed, and any
    ``sqlite3.Error`` on it propagates instead of reading as empty).

    A session scope resolves ``workstreams`` for every workstream of the session, never just the displayed page.
    """
    strict = conn is not None
    conn = conn if strict else _open_ro_safe(db_path)
    # One read transaction: the card page and the workstream snapshots see one committed `kanban.db` revision.
    with closing(conn) if conn is not None and not strict else nullcontext(), read_snapshot(conn):
        result, card_modes, run_starts, scope_workstreams = _thread_card_page(
            conn, session_id=session_id, workstream=workstream, assignee=assignee, limit=limit, ungrouped=ungrouped,
            workstreams=workstreams, strict=strict,
        )
        # A session-scoped query never surfaces context for a workstream outside its own cards.
        queried = {workstream} if workstream and session_id is None else set()
        workstream_ids = sorted({str(c["workstream"]) for c in result["cards"] if c.get("workstream")} | queried | scope_workstreams)
        snapshots = _load_snapshots(conn, db_path, workstream_ids, assignee, strict=strict)
        complete = _complete_live_cards(conn, result["cards"], snapshots, assignee, strict=strict)
    page_ids = {id(c) for c in result["cards"]}
    _promote_published(workstream_ids, trail_db, result["cards"],
                       [c for cards in complete.values() for c in cards if id(c) not in page_ids],
                       *(snap[0] for snap in snapshots.values() if snap is not None), trail_conn=trail_conn)
    metas = _resolve_workstreams(
        workstream_ids, card_modes, trail_db=trail_db, cards=result["cards"], db_path=db_path, assignee=assignee,
        snapshots=snapshots, gate_targets=gate_targets, trail_conn=trail_conn, live_checks=live_checks,
    )
    return result, metas, workstream_ids, run_starts, complete


def thread_cards(
    db_path: Path,
    *,
    session_id: Optional[str] = None,
    workstream: Optional[str] = None,
    assignee: str = WORKER_PROFILE,
    limit: Optional[int] = None,
    trail_db: Optional[Path] = None,
    ungrouped: bool = False,
    gate_targets: Optional[GateTargets] = None,
    workstreams: Optional[Sequence[str]] = None,
    conn: Optional[sqlite3.Connection] = None,
    trail_conn: Optional[sqlite3.Connection] = None,
    live_checks: Optional[Mapping[str, list[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """Return Factonio Kanban cards for a chat session, one ``workstream`` (or all active cards if omitted).

    ``workstream`` (optionally ANDed with ``session_id``) returns that workstream's complete live card set and a
    ``session_id`` scope every card of every session workstream, unclipped unless ``limit`` is given; ``ungrouped``
    (with ``session_id``) returns the session's workstream-less cards. A ``workstreams`` batch (alone) returns the
    complete live card set of every listed workstream in one read. The unscoped view keeps the newest ``limit``
    (default 100). Additive read-only context: ``workstreams`` (every in-scope workstream, plus an explicitly queried
    ``workstream``), ``arenas`` (Dashboard-safe `/arena` summaries for the same workstreams, newest first) and the
    opt-in `summaries.db` names / attention summaries (`card_summaries`; never created or enqueued here). An optional
    ``gate_targets`` dict receives each in-scope workstream's complete `change_gate_targets` (every card, not the page).
    A lent open ``conn`` (`kanban.db`) / ``trail_conn`` (`trail.db`), each inside the caller's read snapshot, serves
    every store read (no other connection is opened; neither is closed) and any ``sqlite3.Error`` on them propagates.
    A lent ``live_checks`` (`read_live_check_progress`) is the live Mechanical Verification progress read.
    """
    result, metas, workstream_ids, run_starts, complete = _load_thread_cards(
        db_path, session_id=session_id, workstream=workstream, assignee=assignee, limit=limit, ungrouped=ungrouped,
        trail_db=trail_db, gate_targets=gate_targets, workstreams=workstreams, conn=conn, trail_conn=trail_conn,
        live_checks=live_checks,
    )
    for card in result["cards"]:
        card["workstream_mode"] = (metas.get(str(card.get("workstream") or "")) or {}).get("mode")
    result["workstreams"] = metas
    result["counts"]["unresolved_attention"] = _unresolved_attention_count(
        result["cards"], merged_prs_by_workstream={t: entry.get("merged_prs") or () for t, entry in metas.items()},
        governing_by_workstream={t: entry.get("governing_trail") for t, entry in metas.items()},
        coverage_by_workstream=complete,
    )
    result["arenas"] = _arena_summaries(workstream_ids, db_path, conn)
    enrich_with_summaries(result["cards"], metas, run_starts)
    return result


def session_workstreams(
    db_path: Path,
    *,
    session_id: Optional[str],
    assignee: str = WORKER_PROFILE,
    trail_db: Optional[Path] = None,
) -> dict[str, Any]:
    """Workstream-first collapsed summaries of every live workstream of chat ``session_id`` (`GET /workstreams`).

    ``{session_id, workstreams: [...], counts: {all, active, attention, done, unresolved_attention, total_cards}}``,
    ordered newest Workstream first by creation time: never ``cards``, never
    ``mechanical_verifications``, never ``report_path``. A blank / missing ``session_id`` fails closed to the
    empty payload; `kanban.db` is opened at most once and a missing or unreadable one reads as empty. Arena
    summaries (each row's ``fallback_name`` topic) come from the same loader as `GET /cards`.
    """
    sid = session_id.strip() if isinstance(session_id, str) else ""
    if not sid:
        return empty_session()
    result, workstreams, workstream_ids, run_starts, _complete = _load_thread_cards(
        db_path, session_id=sid, workstream=None, assignee=assignee, limit=None, ungrouped=False, trail_db=trail_db
    )
    cards = result["cards"]
    enrich_with_summaries(cards, workstreams, run_starts)
    repos = sorted({str(c["pr"]["repo"]) for c in cards if isinstance(c.get("pr"), dict) and c["pr"].get("repo")})
    by_workstream: dict[str, list[dict[str, Any]]] = {}
    for card in cards:
        workstream = card.get("workstream")
        by_workstream.setdefault(workstream if isinstance(workstream, str) and workstream.strip() else "", []).append(card)
    arenas = _arena_summaries(workstream_ids, db_path)
    summaries = [
        summarize_workstream(t, group, workstreams.get(t), (workstreams.get(t) or {}).get("governing_trail", []),
                             repos=repos, arenas=arenas)
        for t, group in by_workstream.items()
    ]
    ordered = order_workstreams(summaries)
    return {"session_id": sid, "workstreams": ordered, "counts": session_counts(ordered)}


# Latest run of every live card whose verdict could be reject / inconclusive: any non-empty run metadata (parsed
# by `card_verdict`'s exact JSON parser, so an escaped ``verdict`` key still counts) or a fail-closed run outcome
# (`explicit_verify_verdict`). `card_verdict` re-decides each candidate exactly.
_VERDICT_OUTCOMES = tuple(sorted({"changes_requested", *INCONCLUSIVE_VERDICTS}))
_VERDICT_CANDIDATES_SQL = (
    f"SELECT t.id, t.title, t.status, t.{WORKSTREAM_SELECT}, t.skills, r.outcome, r.metadata FROM tasks t "
    "JOIN task_runs r ON r.id = (SELECT MAX(r2.id) FROM task_runs r2 WHERE r2.task_id = t.id) "
    "WHERE t.assignee = ? AND t.status != 'archived' AND (coalesce(r.metadata, '') != ''"
    + "".join(" OR instr(lower(coalesce(r.outcome, '')), ?) > 0" for _ in _VERDICT_OUTCOMES) + ")"
)


def _status_tally(conn: sqlite3.Connection, assignee: str) -> dict[str, int]:
    """`_empty_counts` with exact per-status and ``total`` counts over every live card of ``assignee`` (no clip)."""
    counts = _empty_counts()
    for r in conn.execute(
        "SELECT status, COUNT(*) AS n FROM tasks WHERE assignee = ? AND status != 'archived' GROUP BY status",
        (assignee,),
    ):
        st, n = str(r["status"] or ""), int(r["n"])
        if st in _COUNT_KEYS:
            counts[st] += n
        counts["total"] += n
    return counts


def _verdict_tally(conn: sqlite3.Connection, assignee: str) -> tuple[int, int, set[str]]:
    """``(rejected, inconclusive, their workstream keys)`` over every live card's latest-run verdict."""
    rejected = inconclusive = 0
    keys: set[str] = set()
    for r in conn.execute(_VERDICT_CANDIDATES_SQL, (assignee, *_VERDICT_OUTCOMES)):
        row = dict(r)
        verdict = card_verdict(classify_phase(row), str(row["status"] or ""), [row])
        if verdict in REJECT_VERDICTS:
            rejected += 1
        elif verdict in INCONCLUSIVE_VERDICTS:
            inconclusive += 1
        else:
            continue
        keys.add(str(row["workstream"] or ""))
    return rejected, inconclusive, keys


def _held_workstream_keys(conn: sqlite3.Connection, assignee: str) -> set[str]:
    rows = conn.execute(
        f"SELECT DISTINCT {WORKSTREAM_SELECT} FROM tasks WHERE assignee = ? AND status IN ('blocked', 'triage')",
        (assignee,),
    ).fetchall()
    return {str(r["workstream"] or "") for r in rows}


def _workstream_key_cards(conn: sqlite3.Connection, keys: list[str], assignee: str) -> list[dict[str, Any]]:
    """Every live Thread Card of the ``keys`` groups (``""``: the workstream-less cards), unclipped."""
    cols, live, col = _task_columns(conn), "assignee = ? AND status != 'archived'", KANBAN_WORKSTREAM_COLUMN
    named = [k for k in keys if k]
    rows = [dict(r) for r in chunked_in_query(
        conn, f"SELECT {cols} FROM tasks WHERE {live} AND {col} IN ({{placeholders}}) ORDER BY created_at DESC",
        named, prefix_params=(assignee,),
    )]
    if "" in keys:
        rows += [dict(r) for r in conn.execute(
            f"SELECT {cols} FROM tasks WHERE {live} AND ({col} IS NULL OR {col} = '') ORDER BY created_at DESC",
            (assignee,),
        )]
    ids = [r["id"] for r in rows]
    runs = load_runs_by_task(conn, ids) if ids else {}
    parents = _card_parents(conn, ids) if ids else {}
    cards: list[dict[str, Any]] = _build_thread_cards(rows, runs, parents)["cards"]
    return cards


def _status_unresolved(
    conn: sqlite3.Connection, db_path: Path, keys: list[str], *, assignee: str,
    repos: Optional[Mapping[str, Any]], trail_db: Optional[Path],
) -> int:
    """`_unresolved_attention_count` over every live card of the attention ``keys`` groups, merged PR units settled
    from `trail.db` (read only when a named workstream needs attention)."""
    cards = _workstream_key_cards(conn, keys, assignee)
    named = [k for k in keys if k]
    merged: Mapping[str, Sequence[Any]] = {}
    if named:
        snapshots = _load_snapshots(conn, db_path, named, assignee)
        snapshot_rows = [row for snap in snapshots.values() if snap is not None for row in snap[0]]
        _promote_published(named, trail_db, cards, snapshot_rows)
        registry = repos if repos is not None else (_registry_snapshot()[0] or {})
        merged = _facade().merged_prs_from_trail(
            named, card_prs_by_workstream=_collect_card_prs_by_workstream([*cards, *snapshot_rows]),
            repo_aliases=_repo_aliases(registry), db_path=trail_db,
        )
    return _unresolved_attention_count(cards, merged_prs_by_workstream=merged)


def _status_counts_on_conn(
    conn: sqlite3.Connection, db_path: Path, *, assignee: str, repos: Optional[Mapping[str, Any]],
    trail_db: Optional[Path],
) -> dict[str, int]:
    counts = _status_tally(conn, assignee)
    if not counts["total"]:
        return counts
    rejected, inconclusive, keys = _verdict_tally(conn, assignee)
    counts["rejected"], counts["inconclusive"] = rejected, inconclusive
    counts["attention"] = counts["blocked"] + counts["triage"] + rejected + inconclusive
    keys |= _held_workstream_keys(conn, assignee)
    if keys:
        counts["unresolved_attention"] = _status_unresolved(
            conn, db_path, sorted(keys), assignee=assignee, repos=repos, trail_db=trail_db
        )
    return counts


def status_counts(
    db_path: Path,
    *,
    assignee: str = WORKER_PROFILE,
    repos: Optional[Mapping[str, Any]] = None,
    trail_db: Optional[Path] = None,
) -> dict[str, int]:
    """Exact, unclipped `GET /status` ``counts`` (every `thread_cards` ``counts`` key) over all live cards.

    One read-only `kanban.db` connection and read snapshot: SQL ``GROUP BY status`` for the status / ``total``
    counts and a latest-run projection for ``rejected`` / ``inconclusive``. Only attention-bearing workstreams
    load their cards (and read `trail.db` merged PRs, ``repos`` registry aliases) for ``unresolved_attention``;
    no `summaries.db`, arena or live-progress I/O ever. A missing, unreadable or corrupt `kanban.db` yields zeros.
    """
    conn = _open_ro_safe(db_path)
    if conn is None:
        return _empty_counts()
    try:
        with closing(conn), read_snapshot(conn):
            return _status_counts_on_conn(conn, db_path, assignee=assignee, repos=repos, trail_db=trail_db)
    except sqlite3.Error:
        return _empty_counts()


def _arena_summaries(workstream_ids: list[str], db_path: Path,
                     conn: Optional[sqlite3.Connection] = None) -> list[dict[str, Any]]:
    if not workstream_ids:
        return []
    if conn is not None:  # a lent connection: its sqlite3.Error propagates (the caller fails closed)
        return _facade().list_arena_summaries(workstreams=workstream_ids, db_path=db_path, conn=conn)
    try:
        return _facade().list_arena_summaries(workstreams=workstream_ids, db_path=db_path)
    except (sqlite3.Error, OSError, ValueError):
        return []


def _discover_session_scope(conn: sqlite3.Connection, session_id: str, assignee: str) -> tuple[list[str], list[str]]:
    """``(sorted workstreams, sorted workstream-less card ids)`` of chat ``session_id`` (no ``LIMIT``).

    Cards stamped with ``session_id`` or subscribed via ``kanban_notify_subs`` count. Only live cards of
    ``assignee`` seed a workstream: an archived or foreign task reusing a workstream slug never pulls another session in.
    """
    rows = conn.execute(
        f"SELECT id, {WORKSTREAM_SELECT} FROM tasks WHERE session_id = ? AND assignee = ? AND status != 'archived'",
        (session_id, assignee),
    ).fetchall()
    try:
        rows += conn.execute(
            f"""
            SELECT t.id, t.{KANBAN_WORKSTREAM_COLUMN} AS workstream
              FROM kanban_notify_subs s
              JOIN tasks t ON t.id = s.task_id
             WHERE s.chat_id = ? AND t.assignee = ? AND t.status != 'archived'
            """,
            (session_id, assignee),
        ).fetchall()
    except sqlite3.Error:
        pass
    workstream_ids = {r["workstream"] for r in rows if str(r["workstream"] or "").strip()}
    loose = {r["id"] for r in rows if not str(r["workstream"] or "").strip()}
    return sorted(workstream_ids), sorted(loose)


def scope_workstream_ids(conn: sqlite3.Connection, session_id: Optional[str], assignee: str = WORKER_PROFILE
                         ) -> list[str]:
    """Sorted workstreams with a live card of ``assignee``: every one (``session_id`` ``None``) or those of chat
    ``session_id`` (`_discover_session_scope`). ``sqlite3.Error`` propagates (callers fail closed)."""
    if session_id is not None:
        return _discover_session_scope(conn, session_id, assignee)[0]
    rows = conn.execute(f"SELECT DISTINCT {KANBAN_WORKSTREAM_COLUMN} FROM tasks WHERE assignee = ? "
                        "AND status != 'archived'", (assignee,)).fetchall()
    return sorted(str(r[0]) for r in rows if str(r[0] or "").strip())


def scope_running_count(conn: sqlite3.Connection, session_id: Optional[str], assignee: str = WORKER_PROFILE) -> int:
    """Live ``running`` cards of ``assignee``: every one (``session_id`` ``None``, workstream-less included, exactly
    the `status_counts` ``running``) or the `thread_cards` session scope of ``session_id`` (its stamped and
    subscribed cards and every card of its workstreams). ``sqlite3.Error`` propagates (callers fail closed)."""
    where, params = ["assignee = ?", "status = 'running'"], [assignee]
    if session_id is not None:
        _session_scope(conn, session_id, assignee, where, params)
    return int(conn.execute(f"SELECT COUNT(*) FROM tasks WHERE {' AND '.join(where)}", params).fetchone()[0])


def scope_loose_held_cards(conn: sqlite3.Connection, session_id: Optional[str], assignee: str = WORKER_PROFILE
                           ) -> list[dict[str, Any]]:
    """Thread Cards of every live ``blocked`` / ``triage`` workstream-less (NULL / blank workstream) card of
    ``assignee``: all of them (``session_id`` ``None``) or chat ``session_id``'s stamped and subscribed ones.
    ``sqlite3.Error`` propagates (callers fail closed)."""
    col = KANBAN_WORKSTREAM_COLUMN
    where = ["assignee = ?", "status IN ('blocked', 'triage')",
             f"({col} IS NULL OR TRIM({col}, char(9, 10, 11, 12, 13, 32)) = '')"]
    params: list[Any] = [assignee]
    if session_id is not None:
        _session_scope(conn, session_id, assignee, where, params)
    rows = [dict(r) for r in conn.execute(
        f"SELECT {_task_columns(conn)} FROM tasks WHERE {' AND '.join(where)} ORDER BY created_at DESC", params)]
    ids = [r["id"] for r in rows]
    runs = load_runs_by_task(conn, ids) if ids else {}
    cards: list[dict[str, Any]] = _build_thread_cards(rows, runs, _card_parents(conn, ids) if ids else {})["cards"]
    return cards


def _session_scope(
    conn: sqlite3.Connection, session_id: str, assignee: str, where: list[str], params: list[Any]
) -> list[str]:
    """AND the session scope (its stamped cards, workstream-less subscribed cards and every card of its workstreams)
    onto ``where``; returns the session's workstreams."""
    workstream_ids, loose = _discover_session_scope(conn, session_id, assignee)
    clauses = ["session_id = ?"]
    params.append(session_id)
    for column, values in (("id", loose), (KANBAN_WORKSTREAM_COLUMN, workstream_ids)):
        if values:
            clauses.append(f"{column} IN ({','.join('?' for _ in values)})")
            params.extend(values)
    where.append("(" + " OR ".join(clauses) + ")")
    return workstream_ids


def _card_parents(conn: sqlite3.Connection, task_ids: list[Any]) -> dict[str, list[str]]:
    parents_by_child: dict[str, list[str]] = {}
    for link_table in ("task_links", "task_deps"):
        try:
            for edge in chunked_in_query(
                conn,
                f"SELECT parent_id, child_id FROM {link_table} WHERE child_id IN ({{placeholders}})",
                task_ids,
            ):
                parents_by_child.setdefault(edge["child_id"], []).append(edge["parent_id"])
            break
        except sqlite3.Error:
            continue
    return parents_by_child


def _stamp_card_modes(
    rows: list[dict[str, Any]], runs_by_task: dict[str, list[dict[str, Any]]]
) -> dict[str, dict[str, Any]]:
    card_modes: dict[str, dict[str, Any]] = {}
    # Oldest first, so a workstream's root card stamps its mode before any follow-up card.
    for r in reversed(rows):
        mode = parse_workstream_mode(r, runs_by_task.get(r["id"], [])) if r.get("workstream") else None
        if mode is not None:
            workstream_modes = card_modes.setdefault(str(r["workstream"]), {"mode": mode["mode"], "report_path": None})
            if workstream_modes["mode"] == mode["mode"] and not workstream_modes["report_path"]:
                workstream_modes["report_path"] = mode["report_path"]
    return card_modes


def _card_vendor(r: Mapping[str, Any], panel_vendor: Any) -> Optional[str]:
    """The Card's model vendor: the panel lane stamp, else inferred from ``(provider, model)``.

    A tainted panel stamp fails closed to ``None`` instead of falling back to the model fields.
    """
    if isinstance(panel_vendor, str) and panel_vendor.strip():
        return _barrier_str(panel_vendor.strip())
    return _barrier_str(infer_model_vendor(r.get("provider_override"), r.get("model_override")))


def _newest_run_head_sha(runs: list[dict[str, Any]]) -> Optional[str]:
    """The lowercase full ``head_sha`` of the newest run's metadata, else ``None`` (abbreviated / missing / malformed)."""
    head = parse_json_dict(runs[-1].get("metadata")).get("head_sha") if runs else None
    return str(head).lower() if is_full_sha(head) else None


def _thread_card(
    r: dict[str, Any], st: str, runs: list[dict[str, Any]], parents: list[str], now_ts: float
) -> dict[str, Any]:
    created = r.get("created_at")
    completed = r.get("completed_at")
    elapsed = None
    if created:
        end = float(completed) if completed else now_ts
        elapsed = max(0, int(end - float(created)))
    phase = classify_phase(r)
    verdict = card_verdict(phase, st, runs)
    panel_tag = parse_panel_tag(r.get("body")) if phase in VERIFY_PHASES else None
    arena_tag = parse_arena_tag(r.get("body"))
    pr_ref, local_target = card_targets(r, runs)
    if pr_ref is not None:
        pr_ref = {**pr_ref, "head_sha": _newest_run_head_sha(runs)}
    panel_vendor = (panel_tag or {}).get("vendor")
    return {
        "id": r["id"],
        "title": r["title"],
        "status": st,
        "phase": phase,
        "workstream": r.get("workstream"),
        "parents": parents,
        "model": r.get("model_override"),
        "provider": r.get("provider_override"),
        "block_kind": r.get("block_kind"),
        "block_reason": r.get("result") if st in ("blocked", "triage") else None,
        "pr": pr_ref,
        "local_target": local_target,
        "runs": len(runs),
        "retries": max(0, len(runs) - 1),
        "unit": parse_unit_slug(r.get("body")),
        "elapsed_seconds": elapsed,
        "created_at": created,
        "completed_at": completed,
        "started_at": r.get("started_at"),
        "session_id": r.get("session_id"),
        "active_duration_seconds": _active_duration_seconds(runs, now_ts),
        "verdict": verdict,
        "summary": _card_summary(r, st, runs),
        "last_outcome": runs[-1].get("outcome") if runs else None,
        "last_error": _card_last_error(r, st, runs),
        "panel_id": (panel_tag or {}).get("panel_id"),
        "panel_vendor": panel_vendor,
        "vendor": _card_vendor(r, panel_vendor),
        "arena_id": (arena_tag or {}).get("arena_id"),
        "arena_role": (arena_tag or {}).get("role"),
        "arena_slot": (arena_tag or {}).get("slot"),
        "arena_vendor": (arena_tag or {}).get("vendor"),
        "arena_target": (arena_tag or {}).get("target"),
    }


_UNSCOPED_LIMIT = 100


def _query_thread_task_rows(
    conn: sqlite3.Connection,
    *,
    session_id: Optional[str],
    workstream: Optional[str],
    assignee: str,
    limit: Optional[int],
    ungrouped: bool = False,
    workstreams: Optional[Sequence[str]] = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """``(newest-first card rows, scope workstreams)`` scoped to ``workstream``, the ``workstreams`` batch and / or chat
    ``session_id`` for ``assignee``.

    Archived cards (closed PRs, archived workstreams) leave every live view here, at the SQL boundary. Only the
    unscoped view is clipped by default; ``ungrouped`` needs a session and no workstream (fail closed otherwise).
    """
    where = ["assignee = ?", "status != 'archived'"]
    params: list[Any] = [assignee]
    if ungrouped and (workstream or session_id is None):
        return [], []
    if workstreams is not None:
        if workstream or session_id is not None or ungrouped:
            return [], []
        batch = sorted(set(workstreams))
        where.append(f"{KANBAN_WORKSTREAM_COLUMN} IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(batch))
        rows = conn.execute(
            f"SELECT {_task_columns(conn)} FROM tasks WHERE {' AND '.join(where)} ORDER BY created_at DESC", params
        ).fetchall()
        return [dict(r) for r in rows], batch
    if workstream:
        where.append(f"{KANBAN_WORKSTREAM_COLUMN} = ?")
        params.append(workstream)
    elif ungrouped:
        col = KANBAN_WORKSTREAM_COLUMN
        where.append(f"({col} IS NULL OR TRIM({col}, char(9, 10, 11, 12, 13, 32)) = '')")
    workstream_ids: list[str] = []
    if session_id is not None:
        # An explicit session_id always applies (ANDed with any workstream); a blank one fails closed.
        session_id = session_id.strip()
        if not session_id:
            return [], []
        workstream_ids = _session_scope(conn, session_id, assignee, where, params)
    elif not workstream and limit is None:
        limit = _UNSCOPED_LIMIT

    clip = " LIMIT ?" if limit is not None else ""
    rows = conn.execute(
        f"SELECT {_task_columns(conn)} FROM tasks WHERE {' AND '.join(where)} ORDER BY created_at DESC{clip}",
        [*params, int(limit)] if limit is not None else params,
    ).fetchall()
    return [dict(r) for r in rows], ([] if workstream or ungrouped else workstream_ids)


def _task_columns(conn: sqlite3.Connection) -> str:
    """The `tasks` columns a Thread Card is built from (``last_failure_error`` only when the schema has it)."""
    task_extra = ", last_failure_error" if "last_failure_error" in _facade()._table_columns(conn, "tasks") else ""
    return (f"id, title, assignee, status, {WORKSTREAM_SELECT}, session_id, skills, model_override, provider_override, "
            f"block_kind, created_at, started_at, completed_at, result, body{task_extra}")


def _build_thread_cards(
    rows: list[dict[str, Any]],
    runs_by_task: dict[str, list[dict[str, Any]]],
    parents_by_child: dict[str, list[str]],
) -> dict[str, Any]:
    """``{cards, counts}`` with status, rejected/inconclusive verdict, and attention counts."""
    counts = _empty_counts()
    cards: list[dict[str, Any]] = []
    now_ts = time.time()
    for r in rows:
        st = str(r.get("status") or "")
        if st in counts:
            counts[st] += 1
        card = _thread_card(r, st, runs_by_task.get(r["id"], []), parents_by_child.get(r["id"], []), now_ts)
        if card["verdict"] in REJECT_VERDICTS:
            counts["rejected"] += 1
        elif card["verdict"] in INCONCLUSIVE_VERDICTS:
            counts["inconclusive"] += 1
        cards.append(card)
    counts["attention"] = (
        counts["blocked"] + counts["triage"] + counts["rejected"] + counts["inconclusive"]
    )
    counts["total"] = len(cards)
    return {"cards": cards, "counts": counts}


Page = tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, Optional[float]], set[str]]


def _thread_card_page(
    conn: Optional[sqlite3.Connection],
    *,
    session_id: Optional[str],
    workstream: Optional[str],
    assignee: str,
    limit: Optional[int],
    ungrouped: bool = False,
    workstreams: Optional[Sequence[str]] = None,
    strict: bool = False,
) -> Page:
    """``({cards, counts}, {workstream: card-stamped mode}, {card id: latest run start}, session workstreams)`` over the
    request's connection; empty when the database is missing or unreadable (fail closed; ``strict`` re-raises)."""
    empty: Page = ({"cards": [], "counts": _empty_counts()}, {}, {}, set())
    if conn is None:
        return empty
    try:
        rows, workstream_ids = _query_thread_task_rows(
            conn, session_id=session_id, workstream=workstream, assignee=assignee, limit=limit, ungrouped=ungrouped,
            workstreams=workstreams,
        )
        task_ids = [r["id"] for r in rows]
        runs_by_task: dict[str, list[dict[str, Any]]] = {}
        parents_by_child: dict[str, list[str]] = {}
        if task_ids:
            runs_by_task = load_runs_by_task(conn, task_ids)
            parents_by_child = _card_parents(conn, task_ids)
        card_modes = _stamp_card_modes(rows, runs_by_task)
        built = _build_thread_cards(rows, runs_by_task, parents_by_child)
        return built, card_modes, latest_run_starts(runs_by_task), set(workstream_ids)
    except sqlite3.Error:
        if strict:
            raise
        return empty
