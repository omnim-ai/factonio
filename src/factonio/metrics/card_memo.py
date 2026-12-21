"""Per-read memo of the pure per-card parses a Thread Card read repeats (pure core, zero I/O).

One `kanban.db` read transaction sees exactly one task row and one run list per card id, so a card's targets,
workstream-mode stamp and each run's decoded ``metadata`` are computed once per read and shared by the page, the
workstream snapshots and the coverage cards. The memo is a plain dict owned by one read (never module state).
"""

from __future__ import annotations

import re
from functools import partial
from typing import Any, Callable, Iterable, Mapping, Optional, Pattern

from ..foundation.store_kanban import CARD_KEYS, KnownCards
from ..verification.panel import (card_targets, parse_json_dict, parse_unit_slug, parse_workstream_mode,
                                  unit_slug_anywhere)
from ..verification.panel_parts.stamps import REPO_LINE_RE, UNIT_BARE_RE, UNIT_STAMP_RE, card_header_block, classify_phase
from .workstream_summary.core import barrier_str

Targets = tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]
# `orchestrator.build.stack_sections`'s ``- Stack parent Change: `<registered repo path>#N` `` (the same `#` on every
# forge; a GitLab path keeps its subgroups, e.g. ``acme/team/sample``).
_STACK_PARENT_PREFIX = "- Stack parent Change:"
_STACK_PARENT_RE = re.compile(r"- Stack parent Change: `([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)#([1-9][0-9]{0,9})`[ \t]*")
# The structured Change handoff fields a run's metadata may record (`refs.extract_pr_ref` reads the same keys).
_HANDOFF_KEYS = ("published_pr", "pr_url", "repo", "pr_number")
# ``(kind, card or run id)`` -> parse result of one read.
CardMemo = dict[tuple[str, Any], Any]


def _once(memo: Optional[CardMemo], key: tuple[str, Any], compute: Callable[[], Any]) -> Any:
    if memo is None:
        return compute()
    if key not in memo:
        memo[key] = compute()
    return memo[key]


def header_once(task: dict[str, Any], memo: Optional[CardMemo]) -> Optional[str]:
    """`card_header_block` of a ``str`` body without ``\\r`` (then a prefix of it), cut once per card per read; else
    ``None`` (callers cut their own)."""
    body = task.get("body")
    if not isinstance(body, str) or "\r" in body:
        return None
    header: str = _once(memo, ("header", task["id"]), partial(card_header_block, body))
    return header if body.startswith(header) else None


def header_stamps(header: str) -> dict[str, Optional[str]]:
    """A Thread Card's trusted header identity: its ``- Unit:`` slug (``unit``) and its one ``- Repository:`` stamp
    (``repo_stamp``; none or several: ``None``)."""
    return {"unit": parse_unit_slug(header), "repo_stamp": _stamped_once(header, REPO_LINE_RE)}


def _stack_parent(header: str) -> Optional[dict[str, Any]]:
    """The header's one valid ``- Stack parent Change:`` stamp as ``{repo, number}``; none, several, malformed (not
    ``owner[/group...]/repo#N``) or barrier-tainted: ``None``. Internal to the `/v2` stack reason (`build_stamps`), never on a
    card row: it is unvalidated worker-visible text until `card_repos.stack_parent_targets` binds it to the registry."""
    lines = [line for line in header.split("\n") if line.startswith(_STACK_PARENT_PREFIX)]
    stack = _STACK_PARENT_RE.fullmatch(lines[0]) if len(lines) == 1 else None
    return {"repo": stack.group(1), "number": int(stack.group(2))} \
        if stack is not None and barrier_str(stack.group(1)) else None


def handoffs(runs: Iterable[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    """Each run's recorded handoff fields (`_HANDOFF_KEYS`, raw values, only the keys it has; runs with none are left
    out), oldest first: what the `/v2` stack reason checks for unreadable or conflicting evidence. Never served."""
    found = ({k: meta[k] for k in _HANDOFF_KEYS if k in meta} for meta in (parse_json_dict(r.get("metadata")) for r in runs))
    return tuple(f for f in found if f)


def _stamped_once(header: str, *patterns: Pattern[str]) -> Optional[str]:
    """The value of the header's one line matching any of ``patterns``; none or several: ``None``."""
    found = [m for regex in patterns for m in regex.findall(header)]
    return barrier_str(found[0].strip()) if len(found) == 1 else None


def build_stamps(rows: Iterable[Mapping[str, Any]], seq: Mapping[str, int]) -> list[dict[str, Any]]:
    """Each Build Card of ``rows`` (a Workstream's archival-inclusive snapshot) as the narrow facts retirement reads:
    ``id``, ``created_at``, its board order ``seq``, ``status`` and the trusted header's ``unit``, ``repo_stamp`` and
    ``stack_parent`` (`_stack_parent`), each ``None`` unless the header stamps it exactly once and validly (a missing,
    repeated or conflicting stamp identifies nothing), and the row's run ``handoffs``. A row's memoized ``header``
    (`with_units`) is read instead of cutting its body again."""
    out = []
    for row in rows:
        if classify_phase(dict(row)) != "build":
            continue
        header, cid = row.get("header"), str(row.get("id"))
        header = header if isinstance(header, str) else card_header_block(row.get("body"))
        unit = unit_slug_anywhere(header) if _stamped_once(header, UNIT_STAMP_RE, UNIT_BARE_RE) is not None else None
        out.append({"id": cid, "created_at": row.get("created_at"), "seq": seq.get(cid), "status": row.get("status"),
                    "unit": unit, "repo_stamp": _stamped_once(header, REPO_LINE_RE),
                    "stack_parent": _stack_parent(header), "handoffs": row.get("handoffs") or ()})
    return out


def targets_once(task: dict[str, Any], runs: list[dict[str, Any]], memo: Optional[CardMemo]) -> Targets:
    """`card_targets` resolved at most once per card per read; every caller gets its own ``pr`` / ``local_target``
    dict copies (they are embedded in, and may be stamped on, distinct card rows)."""
    def resolve() -> Targets:
        header = header_once(task, memo)
        return card_targets(task, runs, header=header)

    pr, local = _once(memo, ("targets", task["id"]), resolve)
    return (None if pr is None else dict(pr), None if local is None else dict(local))


def workstream_mode_once(task: dict[str, Any], runs: list[dict[str, Any]], memo: Optional[CardMemo]
                         ) -> Optional[dict[str, Any]]:
    """`parse_workstream_mode` parsed at most once per card per read (callers only read the result)."""
    mode: Optional[dict[str, Any]] = _once(memo, ("mode", task["id"]), lambda: parse_workstream_mode(
        task, runs, header=header_once(task, memo)))
    return mode


def with_units(rows: list[dict[str, Any]], memo: Optional[CardMemo]) -> list[dict[str, Any]]:
    """``rows`` with each memoized header's `parse_unit_slug` as a copied row's ``unit``: exactly the slug the Unit
    readers (`summarize_unit_retries`, `evaluate_workstream_closure`) parse from its body (`validate_unit_slug` is
    idempotent), without cutting the body again; that ``header`` rides along (`build_stamps`). Rows that already carry
    ``unit``, or whose header is not memoized (``\\r`` bodies), are kept as they are."""
    if memo is None:
        return rows
    out = []
    for row in rows:
        header = None if "unit" in row else header_once(row, memo)
        out.append(row if header is None else {**row, "unit": parse_unit_slug(header), "header": header})
    return out


def decoded_metadata(run_id: Any, raw: Any, memo: Optional[CardMemo]) -> Any:
    """`parse_json_dict` of run ``run_id``'s ``metadata`` ``raw``, decoded once per run per read (read-only)."""
    return _once(memo, ("metadata", run_id), partial(parse_json_dict, raw))


def decode_run_metadata(runs_by_task: dict[str, list[dict[str, Any]]], memo: Optional[CardMemo] = None
                        ) -> dict[str, list[dict[str, Any]]]:
    """Replace each run's ``metadata`` JSON text by its `parse_json_dict` value, decoded once per run per read (every
    reader parses it through `parse_json_dict`, which returns a dict as-is); the decoded dicts are read-only."""
    for runs in runs_by_task.values():
        for run in runs:
            run["metadata"] = decoded_metadata(run["id"], run.get("metadata"), memo)
    return runs_by_task


def remember_cards(rows: list[dict[str, Any]], runs_by_task: dict[str, list[dict[str, Any]]],
                   memo: Optional[CardMemo]) -> None:
    """Record each read card row (its `CARD_KEYS` values, copied now) and its runs for `known_cards`."""
    if memo is not None:
        for row in rows:
            memo[("card", row["id"])] = ({k: row[k] for k in CARD_KEYS}, runs_by_task.get(row["id"], []))


def known_cards(memo: Optional[CardMemo]) -> KnownCards:
    """Every card `remember_cards` recorded in this read, keyed by task id."""
    return {key[1]: value for key, value in (memo or {}).items() if key[0] == "card"}
