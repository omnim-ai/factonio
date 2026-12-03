"""Thread Cards over `kanban.db` (read-only): card rows, runs, parents, verdict/attention counts, and the
additive workstream (mode, report, fix-round budget, merged PRs) and `/arena` summary enrichment.

Patchable seams (``list_repos``, ``resolve_default_max_retries``, ``get_root_hermes_home_path``,
``list_arena_summaries``, ``workstream_modes_from_trail``, ``workstream_repos_from_trail``, ``merged_prs_from_trail``,
``mechanical_verify_from_trail``,
``read_live_check_progress``, ``_open_ro``, ``_table_columns``, ``logger``) are looked up on the `metrics` facade at call time, so
``mock.patch("factonio.metrics.<name>")`` reaches them.
"""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import sys
import time
from contextlib import closing
from pathlib import Path
from types import ModuleType
from typing import Any, Iterable, Mapping, Optional, Sequence

from ..config import infer_model_vendor, resolve_repo_max_retries
from ..store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    WORKSTREAM_SELECT,
    chunked_in_query,
    load_runs_by_task,
    query_workstream_cards,
)
from ..trail import merge_live_gates
from ..validators import OWNER_REPO_RE, SLUG_RE, safe_workstream_dirname
from ..verification import (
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
from ..vocabulary import (
    INCONCLUSIVE_VERDICTS,
    PLUGIN_ID,
    REJECT_VERDICTS,
    VERIFY_PHASES,
    WORKER_PROFILE,
    contains_holdout_reference,
    normalize_card_phase,
)
from .card_summaries import enrich_with_summaries, latest_run_starts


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


# --- Unit-scoped attention (pure core; mirrors desktop `deliveryUnitKey` / `isSupersededVerdict` / `isAttention`)
_UNIT_PHASES = frozenset({"build", "verify-code", "verify-behavior"})
_ATTENTION_STATUSES = frozenset({"blocked", "triage"})
_OPEN_VERDICTS = REJECT_VERDICTS | INCONCLUSIVE_VERDICTS


def _norm_phase(card: Mapping[str, Any]) -> Any:
    """``card["phase"]`` with canonical / legacy spellings folded onto the canonical key (raw value otherwise)."""
    phase = card.get("phase")
    try:
        return normalize_card_phase(phase)
    except ValueError:
        return phase


def _barrier_str(value: Any) -> Optional[str]:
    """``value`` when it is a non-blank string that does not mention holdout (desktop `barrierStr`)."""
    if isinstance(value, str) and value.strip() and not contains_holdout_reference(value):
        return value
    return None


def _target_unit_key(card: Mapping[str, Any]) -> Optional[str]:
    """``pr:<repo_lower>#<n>``, else ``local:<branch>``, else ``None``."""
    pr = card.get("pr")
    if isinstance(pr, Mapping) and _positive_int(pr.get("number")) is not None:
        return f"pr:{(_barrier_str(pr.get('repo')) or '').strip().lower()}#{pr['number']}"
    local = card.get("local_target")
    branch = _barrier_str(local.get("branch")) if isinstance(local, Mapping) else None
    return f"local:{branch}" if branch else None


def _unit_slug(card: Mapping[str, Any]) -> Optional[str]:
    """Barrier-safe, trimmed, lower-cased ``unit`` slug (desktop ``unitSlug``)."""
    raw = _barrier_str(card.get("unit"))
    return raw.strip().lower() if raw else None


def _can_inherit_parent(
    node: Mapping[str, Any], parent: Mapping[str, Any], active_unit: Optional[str]
) -> bool:
    """May targetless ``node`` inherit ``parent``'s unit (desktop ``canInheritParent``)?

    Distinct slugs never fold; build -> build needs equal slugs, or (both unstamped) a
    parent that owns no PR / local branch yet.
    """
    parent_unit = _unit_slug(parent)
    if active_unit and parent_unit and active_unit != parent_unit:
        return False
    if _norm_phase(node) != "build" or _norm_phase(parent) != "build":
        return True
    if active_unit or parent_unit:
        return active_unit == parent_unit
    return _target_unit_key(parent) is None


def _next_unit_parent(
    node: Mapping[str, Any],
    parents: Iterable[Any],
    cards_by_id: Mapping[str, Mapping[str, Any]],
    seen: set[str],
    active_unit: Optional[str],
) -> Optional[Mapping[str, Any]]:
    """The next unvisited, inheritable delivery-unit parent of ``node``, consuming ``parents`` lazily."""
    for pid in parents:
        parent = cards_by_id.get(str(pid))
        if (
            parent is not None
            and _norm_phase(parent) in _UNIT_PHASES
            and str(parent.get("id")) not in seen
            and _can_inherit_parent(node, parent, active_unit)
        ):
            return parent
    return None


def _accept_inherited_key(node: Mapping[str, Any], key: str, merged_prs: Sequence[Any]) -> bool:
    """May ``node`` take ``key`` from a parent? Never ``unlinked``, and a targetless Build card
    never folds into an already-merged PR unit (desktop ``canUseInheritedKey``)."""
    if key == "unlinked":
        return False
    return not (_norm_phase(node) == "build" and _key_is_merged(key, merged_prs))


def _exhausted_unit_key(node: Mapping[str, Any]) -> str:
    return f"card:{node.get('id')}" if _norm_phase(node) == "build" else "unlinked"


def _card_unit_key(
    card: Mapping[str, Any], cards_by_id: Mapping[str, Mapping[str, Any]], *, merged_prs: Iterable[Any] = ()
) -> str:
    """Delivery unit of ``card``: target key -> cycle-safe parent unit -> ``card:<id>`` (build) -> ``unlinked``.

    Iterative depth-first walk over ``parents`` with one shared ``seen`` set (no recursion limit). A
    card's key is its target, else the first parent key it accepts (``_accept_inherited_key`` against
    ``merged_prs``), else ``_exhausted_unit_key``; each hop must pass ``_can_inherit_parent`` against the
    first ``unit`` slug on the walk. Non-unit phases get ``other:<phase>`` so they never share a unit
    with delivery cards.
    """
    if _norm_phase(card) not in _UNIT_PHASES:
        return f"other:{card.get('phase')}"
    merged = tuple(merged_prs) if merged_prs else ()
    seen: set[str] = set()
    stack: list[tuple[Mapping[str, Any], Optional[Iterable[Any]], Optional[str]]] = [
        (card, None, _unit_slug(card))
    ]
    resolved: Optional[str] = None
    while stack:
        node, parents, active_unit = stack[-1]
        if parents is None:
            resolved = _target_unit_key(node)
            if resolved:
                stack.pop()
                continue
            seen.add(str(node.get("id")))
            raw = node.get("parents")
            parents = iter(raw if isinstance(raw, list) else ())
            stack[-1] = (node, parents, active_unit)
        elif resolved is not None:
            if _accept_inherited_key(node, resolved, merged):
                stack.pop()
                continue
            resolved = None
        parent = _next_unit_parent(node, parents, cards_by_id, seen, active_unit)
        if parent is not None:
            stack.append((parent, None, active_unit or _unit_slug(parent)))
            continue
        stack.pop()
        resolved = _exhausted_unit_key(node)
    return resolved or "unlinked"


def _chrono_key(card: Mapping[str, Any]) -> tuple[float, str]:
    created = card.get("created_at")
    if isinstance(created, bool) or not isinstance(created, (int, float)) or created != created:
        return (0.0, str(card.get("id")))
    return (float(created), str(card.get("id")))


def _is_superseded_in_unit(card: Mapping[str, Any], unit_cards: Iterable[Mapping[str, Any]]) -> bool:
    """A strictly newer build or same-phase card of ``card``'s unit exists (panel peers never count)."""
    panel_id = card.get("panel_id")
    mine = _chrono_key(card)
    phases = ("build", _norm_phase(card))
    return any(
        other.get("id") != card.get("id")
        and _norm_phase(other) in phases
        and _chrono_key(other) > mine
        and not (panel_id and other.get("panel_id") == panel_id)
        for other in unit_cards
    )


def _is_superseded_verdict(card: Mapping[str, Any], unit_cards: Iterable[Mapping[str, Any]]) -> bool:
    """A reject / inconclusive is superseded by a strictly newer build or same-phase card of its unit."""
    return card.get("verdict") in _OPEN_VERDICTS and _is_superseded_in_unit(card, unit_cards)


def _is_hard_block(card: Mapping[str, Any]) -> bool:
    status = card.get("status")
    return status == "triage" or (status == "blocked" and card.get("block_kind") != "needs_input")


def _is_superseded_block(card: Mapping[str, Any], unit_cards: Iterable[Mapping[str, Any]]) -> bool:
    """A delivery-unit non-``needs_input`` block or triage card is superseded like a verdict.

    ``needs_input`` blocks and shared framing cards (Define / Design) never are.
    """
    return _is_hard_block(card) and _norm_phase(card) in _UNIT_PHASES and _is_superseded_in_unit(card, unit_cards)


def _parse_pr_unit_key(unit_key: str) -> Optional[tuple[str, int]]:
    """``(repo_lower, number)`` of a ``pr:<repo_lower>#<n>`` unit key, else ``None``."""
    if not unit_key.startswith("pr:"):
        return None
    repo, _, number = unit_key[3:].rpartition("#")
    return (repo, int(number)) if number.isdigit() and int(number) >= 1 else None


def _merged_pr_matches(entry: Any, repo: str, number: int) -> bool:
    """A ``merged_prs`` entry names PR ``number``; a blank repo on either side matches within the workstream."""
    if not isinstance(entry, Mapping) or _positive_int(entry.get("number")) != number:
        return False
    other = entry.get("repo")
    other_repo = other.strip().lower() if isinstance(other, str) else ""
    return not repo or not other_repo or other_repo == repo


def _key_is_merged(unit_key: str, merged_prs: Iterable[Any]) -> bool:
    ref = _parse_pr_unit_key(unit_key)
    return ref is not None and any(_merged_pr_matches(entry, *ref) for entry in merged_prs)


def _is_block_peer_slug(peer: Optional[str], mine: Optional[str], unlinked: bool) -> bool:
    """May a card stamped ``peer`` supersede a hard block stamped ``mine`` (desktop ``isBlockPeerSlug``)?

    ``unlinked`` is a sentinel, not a shared Unit: there only an equal explicit slug matches; elsewhere
    distinct explicit slugs never do.
    """
    if unlinked:
        return mine is not None and peer == mine
    return peer is None or mine is None or peer == mine


def _block_peers(
    card: Mapping[str, Any], unit_key: str, unit_cards: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """The cards that may supersede hard block ``card``: its unit, within explicit ``unit`` boundaries."""
    mine = _unit_slug(card)
    unlinked = unit_key == "unlinked"
    return [other for other in unit_cards if _is_block_peer_slug(_unit_slug(other), mine, unlinked)]


def _card_needs_attention(card: Mapping[str, Any], unit_key: str, unit_cards: Sequence[Mapping[str, Any]]) -> bool:
    if card.get("status") in _ATTENTION_STATUSES and not _is_superseded_block(
        card, _block_peers(card, unit_key, unit_cards)
    ):
        return True
    return card.get("verdict") in _OPEN_VERDICTS and not _is_superseded_verdict(card, unit_cards)


def _workstream_unresolved_attention(workstream_cards: Sequence[Mapping[str, Any]], merged_prs: Sequence[Any] = ()) -> int:
    by_id = {str(c.get("id")): c for c in workstream_cards}
    keyed = [(c, _card_unit_key(c, by_id, merged_prs=merged_prs)) for c in workstream_cards]
    units: dict[str, list[Mapping[str, Any]]] = {}
    for card, key in keyed:
        units.setdefault(key, []).append(card)
    return sum(
        1
        for card, key in keyed
        if not _key_is_merged(key, merged_prs) and _card_needs_attention(card, key, units[key])
    )


def _unresolved_attention_count(
    cards: Iterable[Mapping[str, Any]], *, merged_prs_by_workstream: Optional[Mapping[str, Sequence[Any]]] = None
) -> int:
    """Cards that are blocked, in triage, or carry an unresolved reject / inconclusive (each counted once).

    Cards are grouped by ``workstream or ""``; ``cards`` are already non-archived (filtered in SQL). A
    non-``needs_input`` block or triage card superseded inside its unit is resolved, and every card of a
    PR unit confirmed merged in ``merged_prs_by_workstream`` (`GET /cards` ``merged_prs``) is settled.
    """
    by_workstream: dict[str, list[Mapping[str, Any]]] = {}
    for card in cards:
        by_workstream.setdefault(str(card.get("workstream") or ""), []).append(card)
    merged = merged_prs_by_workstream or {}
    return sum(_workstream_unresolved_attention(group, merged.get(t) or ()) for t, group in by_workstream.items())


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


def _positive_int(value: Any) -> Optional[int]:
    return value if type(value) is int and value >= 1 else None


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
    info = (
        next((i for i in card_infos if i is not None), None)
        or _registered_repo(trail_repo, repos)
        or _workstream_prefix_repo(workstream.lower(), repos)
    )
    if info is None:
        return None
    # A present key is authoritative (explicit null fails closed); only an omitted key inherits the default.
    return resolve_repo_max_retries(info, default_max=default_max)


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


def _repo_aliases(repos: Mapping[str, Any]) -> dict[str, str]:
    """Lowercase slug and ``owner/repo`` keys onto each registered repo's canonical ``owner/repo``."""
    aliases: dict[str, str] = {}
    for slug, info in repos.items():
        full = info.get("repo") if isinstance(info, Mapping) else None
        if isinstance(full, str) and OWNER_REPO_RE.match(full) and not contains_holdout_reference(full):
            aliases[str(slug).lower()] = full
            aliases[full.lower()] = full
    return aliases


def _registry_snapshot() -> tuple[dict[str, Any], Any]:
    """``(repos, default_max_retries)`` read-only from the root profile; fail-closed ``({}, None)``."""
    try:
        repos = _facade().list_repos()
        default_max = _facade().resolve_default_max_retries()
    except (ImportError, OSError, ValueError, TypeError) as exc:  # the enrichment degrades; /cards never fails
        _facade().logger.debug("factonio metrics: repo registry unavailable: %s", exc)
        return {}, None
    return (repos if isinstance(repos, dict) else {}), default_max


_UNIT_FIELDS = (
    "card_ids", "card_count", "run_count", "executions", "retries", "max_retries", "retries_remaining",
    "budget_exhausted",
)


WorkstreamSnapshot = Optional[tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]]


def _workstream_snapshot(db_path: Optional[Path], workstream: str, assignee: str) -> WorkstreamSnapshot:
    """``(rows with "pr" and "local_target", runs_by_task)`` for every card of ``workstream`` (archived included,
    never paginated); both `card_targets` halves are kept so repo inference sees unpublished local Builds.

    ``None`` when `kanban.db` is missing or unreadable (fail closed).
    """
    if db_path is None:
        return None
    status, tasks, runs = query_workstream_cards(db_path, workstream=workstream, assignee=assignee, open_ro=_facade()._open_ro)
    if status != "ok":
        return None
    return [_snapshot_row(t, runs.get(t["id"], [])) for t in tasks], runs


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


def _resolve_workstreams(
    workstream_ids: list[str],
    card_modes: Mapping[str, dict[str, Any]],
    *,
    trail_db: Optional[Path] = None,
    cards: Sequence[Mapping[str, Any]] = (),
    db_path: Optional[Path] = None,
    assignee: str = WORKER_PROFILE,
) -> dict[str, dict[str, Any]]:
    """``{workstream: {mode, read_only, report_exists, max_retries, merged_prs,
    mechanical_verifications, closed, closed_reason, units, planned_units}}``; ``mechanical_verifications`` merges completed receipts with
    active live Mechanical Verification progress per ``(repo_slug, target)`` (`merge_live_gates`).

    Strictly read-only (never mkdir, never creates `kanban.db` / `trail.db` / `repos.json` / `config.yaml`).
    """
    trail_modes = _facade().workstream_modes_from_trail(workstream_ids, db_path=trail_db)
    runs_root = _facade().get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "runs"
    repos, default_max = _registry_snapshot() if workstream_ids else ({}, None)
    trail_repos = _facade().workstream_repos_from_trail(workstream_ids, db_path=trail_db)
    snapshots = {workstream: _workstream_snapshot(db_path, workstream, assignee) for workstream in workstream_ids}
    # Merge correlation spans every workstream card, so closure never depends on the displayed page (`limit`).
    snapshot_rows = [row for snap in snapshots.values() if snap is not None for row in snap[0]]
    merged = _facade().merged_prs_from_trail(
        workstream_ids, card_prs_by_workstream=_collect_card_prs_by_workstream([*cards, *snapshot_rows]),
        repo_aliases=_repo_aliases(repos), db_path=trail_db,
    )
    gates = _facade().mechanical_verify_from_trail(workstream_ids, db_path=trail_db)
    live = _facade().read_live_check_progress(workstream_ids)
    out: dict[str, dict[str, Any]] = {}
    for workstream in workstream_ids:
        card = _workstream_card_mode(snapshots[workstream], card_modes.get(workstream))
        mode = (trail_modes.get(workstream) or {}).get("mode") or card.get("mode")
        entry: dict[str, Any] = {"mode": mode, "read_only": False, "report_exists": False}
        if mode == "investigate":
            entry["read_only"] = True
            entry["report_exists"] = _report_exists(runs_root, workstream)
        page_cards = [c for c in cards if c.get("workstream") == workstream]
        entry["max_retries"] = _resolve_repo_max_retries(
            workstream, _repo_cards(snapshots[workstream], page_cards), trail_repos.get(workstream), repos, default_max
        )
        entry["merged_prs"] = merged.get(workstream, [])
        entry["mechanical_verifications"] = merge_live_gates(gates.get(workstream, []), live.get(workstream, []))
        entry.update(_unit_projection(
            snapshots[workstream], mode=mode, report_exists=entry["report_exists"],
            max_retries=entry["max_retries"], merged_prs=entry["merged_prs"],
        ))
        entry["planned_units"] = _define_planned_units(snapshots[workstream], mode)
        out[workstream] = entry
    return out


def thread_cards(
    db_path: Path,
    *,
    session_id: Optional[str] = None,
    workstream: Optional[str] = None,
    assignee: str = WORKER_PROFILE,
    limit: int = 100,
    trail_db: Optional[Path] = None,
) -> dict[str, Any]:
    """Return Factonio Kanban cards for a chat session (or all active cards if omitted).

    Additive read-only context: ``workstreams`` (mode per in-scope workstream, plus an explicitly queried
    ``workstream``), ``arenas`` (Dashboard-safe `/arena` summaries for the same workstream_ids, newest first) and the
    opt-in `summaries.db` names / attention summaries (`card_summaries`; never created or enqueued here).
    """
    result, card_modes, run_starts = _thread_card_rows(
        db_path, session_id=session_id, workstream=workstream, assignee=assignee, limit=limit
    )
    # A session-scoped query never surfaces context for a workstream outside its own cards.
    queried = {workstream} if workstream and session_id is None else set()
    workstream_ids = sorted({str(c["workstream"]) for c in result["cards"] if c.get("workstream")} | queried)
    workstreams = _resolve_workstreams(
        workstream_ids, card_modes, trail_db=trail_db, cards=result["cards"], db_path=db_path, assignee=assignee
    )
    for card in result["cards"]:
        card["workstream_mode"] = (workstreams.get(str(card.get("workstream") or "")) or {}).get("mode")
    result["workstreams"] = workstreams
    result["counts"]["unresolved_attention"] = _unresolved_attention_count(
        result["cards"], merged_prs_by_workstream={t: entry.get("merged_prs") or () for t, entry in workstreams.items()}
    )
    result["arenas"] = _arena_summaries(workstream_ids, db_path)
    enrich_with_summaries(result["cards"], workstreams, run_starts)
    return result


def _arena_summaries(workstream_ids: list[str], db_path: Path) -> list[dict[str, Any]]:
    if not workstream_ids:
        return []
    try:
        return _facade().list_arena_summaries(workstreams=workstream_ids, db_path=db_path)
    except (sqlite3.Error, OSError, ValueError):
        return []


def _session_scope(
    conn: sqlite3.Connection, session_id: str, assignee: str, where: list[str], params: list[Any]
) -> None:
    # Include cards directly stamped with session_id, subscribed via kanban_notify_subs,
    # and sibling cards sharing their workstream. Only live cards of ``assignee`` seed a workstream:
    # an archived or foreign task reusing a workstream slug must not pull another session's cards in.
    matched_ids: set[str] = set()
    seed_workstreams_set: set[str] = set()
    for r in conn.execute(
        f"SELECT id, {WORKSTREAM_SELECT} FROM tasks WHERE session_id = ? AND assignee = ? AND status != 'archived'",
        (session_id, assignee),
    ).fetchall():
        matched_ids.add(r["id"])
        if str(r["workstream"] or "").strip():
            seed_workstreams_set.add(r["workstream"])
    try:
        for r in conn.execute(
            f"""
            SELECT t.id, t.{KANBAN_WORKSTREAM_COLUMN} AS workstream
              FROM kanban_notify_subs s
              JOIN tasks t ON t.id = s.task_id
             WHERE s.chat_id = ? AND t.assignee = ? AND t.status != 'archived'
            """,
            (session_id, assignee),
        ).fetchall():
            matched_ids.add(r["id"])
            if str(r["workstream"] or "").strip():
                seed_workstreams_set.add(r["workstream"])
    except sqlite3.Error:
        pass
    clauses = ["session_id = ?"]
    params.append(session_id)
    if matched_ids:
        ph_ids = ",".join("?" for _ in matched_ids)
        clauses.append(f"id IN ({ph_ids})")
        params.extend(sorted(matched_ids))
    if seed_workstreams_set:
        ph_t = ",".join("?" for _ in seed_workstreams_set)
        clauses.append(f"{KANBAN_WORKSTREAM_COLUMN} IN ({ph_t})")
        params.extend(sorted(seed_workstreams_set))
    where.append("(" + " OR ".join(clauses) + ")")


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


def _query_thread_task_rows(
    conn: sqlite3.Connection, *, session_id: Optional[str], workstream: Optional[str], assignee: str, limit: int
) -> list[dict[str, Any]]:
    """Newest-first card rows scoped to ``workstream`` (or the chat ``session_id``) for ``assignee``.

    Archived cards (closed PRs, archived workstreams) leave every live view here, at the SQL boundary.
    """
    where = ["assignee = ?", "status != 'archived'"]
    params: list[Any] = [assignee]
    if workstream:
        where.append(f"{KANBAN_WORKSTREAM_COLUMN} = ?")
        params.append(workstream)
    if session_id is not None:
        # An explicit session_id always applies (ANDed with any workstream); a blank one fails closed.
        session_id = session_id.strip()
        if not session_id:
            return []
        _session_scope(conn, session_id, assignee, where, params)

    task_cols = _facade()._table_columns(conn, "tasks")
    task_extra = ", last_failure_error" if "last_failure_error" in task_cols else ""
    return [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, title, assignee, status, {WORKSTREAM_SELECT}, session_id, skills,
                   model_override, provider_override, block_kind,
                   created_at, started_at, completed_at, result, body{task_extra}
              FROM tasks
             WHERE {' AND '.join(where)}
             ORDER BY created_at DESC
             LIMIT ?
            """,
            [*params, int(limit)],
        ).fetchall()
    ]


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


def _thread_card_rows(
    db_path: Path,
    *,
    session_id: Optional[str],
    workstream: Optional[str],
    assignee: str,
    limit: int,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, Optional[float]]]:
    """``({cards, counts}, {workstream: card-stamped mode}, {card id: latest run start})`` from a read-only
    `kanban.db` connection; empty when the database is missing or unreadable (fail closed)."""
    empty: tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, Optional[float]]] = (
        {"cards": [], "counts": _empty_counts()}, {}, {}
    )
    try:
        conn = _facade()._open_ro(db_path)
        if conn is None:
            return empty
        with closing(conn):
            rows = _query_thread_task_rows(conn, session_id=session_id, workstream=workstream, assignee=assignee, limit=limit)
            task_ids = [r["id"] for r in rows]
            runs_by_task: dict[str, list[dict[str, Any]]] = {}
            parents_by_child: dict[str, list[str]] = {}
            if task_ids:
                runs_by_task = load_runs_by_task(conn, task_ids)
                parents_by_child = _card_parents(conn, task_ids)
            card_modes = _stamp_card_modes(rows, runs_by_task)
            return _build_thread_cards(rows, runs_by_task, parents_by_child), card_modes, latest_run_starts(runs_by_task)
    except (sqlite3.Error, OSError):
        return empty
