"""Per-read memo of the pure per-card parses a Thread Card read repeats (pure core, zero I/O).

One `kanban.db` read transaction sees exactly one task row and one run list per card id, so a card's targets,
workstream-mode stamp and each run's decoded ``metadata`` are computed once per read and shared by the page, the
workstream snapshots and the coverage cards. The memo is a plain dict owned by one read (never module state).
"""

from __future__ import annotations

import re
from functools import partial
from typing import Any, Callable, Optional

from ..foundation.store_kanban import CARD_KEYS, KnownCards
from ..verification.panel import card_targets, parse_json_dict, parse_workstream_mode
from ..verification.panel_parts.stamps import card_header_block

Targets = tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]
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


# shortcut: restates necessary conditions of two `verification` parsers because that formally covered package cannot
# change in this Unit: a `refs.pr_ref_from_text` match needs ``https://`` (PR URL token) or a ``/<segment>#<1-9>``
# reference, and a `parse_workstream_mode` contract heading contains ``Contract (``. A property test pins both cuts
# against the full-body parsers. Upgrade: move these prefilters into the parsers at the next panel-consensus re-proof.
_REF_HINT_RE = re.compile(r"/[A-Za-z0-9_.-]+[#!][1-9]")


def _header_task(task: dict[str, Any], memo: Optional[CardMemo], keeps: Callable[[str], bool]) -> dict[str, Any]:
    """``task`` with its body cut to its header when the cut-off tail (it starts on a heading line) ``keeps`` nothing
    the caller's parser could match; the parser then reads the same header and the same matches."""
    header = header_once(task, memo)
    if header is None or len(header) == len(task["body"]) or keeps(task["body"][len(header):]):
        return task
    return {**task, "body": header}


def _may_ref(tail: str) -> bool:
    return "https://" in tail or _REF_HINT_RE.search(tail) is not None


def _may_mode(tail: str) -> bool:
    return "Contract (" in tail


def targets_once(task: dict[str, Any], runs: list[dict[str, Any]], memo: Optional[CardMemo]) -> Targets:
    """`card_targets` resolved at most once per card per read; every caller gets its own ``pr`` / ``local_target``
    dict copies (they are embedded in, and may be stamped on, distinct card rows)."""
    pr, local = _once(memo, ("targets", task["id"]), lambda: card_targets(_header_task(task, memo, _may_ref), runs))
    return (None if pr is None else dict(pr), None if local is None else dict(local))


def workstream_mode_once(task: dict[str, Any], runs: list[dict[str, Any]], memo: Optional[CardMemo]
                         ) -> Optional[dict[str, Any]]:
    """`parse_workstream_mode` parsed at most once per card per read (callers only read the result)."""
    mode: Optional[dict[str, Any]] = _once(memo, ("mode", task["id"]), lambda: parse_workstream_mode(
        _header_task(task, memo, _may_mode), runs))
    return mode


def decode_run_metadata(runs_by_task: dict[str, list[dict[str, Any]]], memo: Optional[CardMemo] = None
                        ) -> dict[str, list[dict[str, Any]]]:
    """Replace each run's ``metadata`` JSON text by its `parse_json_dict` value, decoded once per run per read (every
    reader parses it through `parse_json_dict`, which returns a dict as-is); the decoded dicts are read-only."""
    for runs in runs_by_task.values():
        for run in runs:
            run["metadata"] = _once(memo, ("metadata", run["id"]), partial(parse_json_dict, run.get("metadata")))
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
