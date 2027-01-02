"""Recall prior notes and owner decisions, never the private inputs of a review."""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

from .. import ledger
from ..config.config import resolve_repo_slug
from ..foundation.vocabulary import RECALL_CATEGORIES, one_read
from .history import history_rows

RECALL_DEFAULT_LIMIT = 12
RECALL_MAX_LIMIT = 100
_STOP = set("about after again also because before being between both could does doing from have into just like make "
            "more most only other over same should some such than that their them then there these they this those "
            "through under until very what when where which while will with would your feature request issue please factonio".split())
_BAD = {"reject", "rejected", "blocked", "needs_input", "escalated", "inconclusive", "conflict", "proof_failed", "fail", "failed"}
Row = dict[str, Any]


def _brief(row: Row) -> Row:
    from .reader_text import clip
    brief = {k: str(row.get(k) or "") for k in ("id", "ts", "workstream", "repo_slug", "phase", "card_id")}
    for key in ("decision", "why", "result"):
        brief[key] = clip(" ".join(str(row.get(key) or "").split()), 240)
    return brief


def _corrections(row: Row, by_id: dict[str, Row]) -> list[Row]:
    current = []
    pending = list(row["superseded_by"])
    while pending:
        if child := by_id.get(pending.pop()):
            if child["is_superseded"]:
                pending.extend(child["superseded_by"])
            else:
                current.append(child)
    return [_brief(c) for c in sorted(current, key=lambda c: -c["seq"])]


def _aliases(names: list[str]) -> set[str]:
    repos = {alias.lower() for n in names for alias in (n, resolve_repo_slug(n)) if alias}
    if repos:
        from ..config.config import list_repos
        for slug, record in list_repos().items():
            aliases = {slug.lower(), str(record.get("repo") or "").lower()} - {""}
            if aliases & repos:
                repos.update(aliases)
    return repos


def _category(row: Row, hits: list[str]) -> str | None:
    if row["is_superseded"]:
        return "superseded"
    if row["phase"] == "escape" or row["type"] == "request.accepted" and row["evidence"].get("escaped_from"):
        return "escapes"
    if row["result"] in _BAD:
        return "rejects_and_blocks"
    return "keyword" if hits or row["type"] == "decision.made" else None


@one_read()
def recall_decisions(*, repo: str | Iterable[str] | None = None, query: str | None = None,
                     exclude_workstream: str | None = None, limit: Any = RECALL_DEFAULT_LIMIT) -> Row:
    try:
        cap = max(1, min(RECALL_MAX_LIMIT, int(limit)))
    except (TypeError, ValueError):
        cap = RECALL_DEFAULT_LIMIT
    names = [repo] if isinstance(repo, str) else list(repo or ())
    repos = _aliases(names)
    from .readers import local_reply
    filters = local_reply(dict(repo=names[0] if len(names) == 1 else names or None, query=query,
                               exclude_workstream=exclude_workstream, limit=cap), exclude_workstream)
    words = re.findall(r"[a-z0-9][a-z0-9_]{3,}", (filters["query"] or "").lower().replace("-", "_"))
    terms = list(dict.fromkeys(t for w in words for t in (w, *w.split("_")) if len(t) >= 4 and t not in _STOP))[:24]
    result = dict(filters=filters, query_terms=terms)
    try:
        histories = ledger.histories(("request.accepted", "note.recorded", "decision.made", "check.reported", "observation.recorded"))
        rows = [r for r in history_rows(histories) if (not exclude_workstream or r["workstream"] != exclude_workstream)
                and (not repos or str(r["repo_slug"]).lower() in repos)]
        for row in rows:
            keys = ("decision", "why", "result", "repo_slug", "evidence")
            values = local_reply([row.get(k) for k in keys], row["workstream"])
            row.update(zip(keys, values, strict=True))
    except ledger.LedgerUnavailable:
        return dict(result, ok=False, error="The ledger could not be read.", items=[], count=0, scanned=0, counts={})
    by_id = {r["id"]: r for r in rows}
    buckets: dict[str, list[Row]] = {k: [] for k in RECALL_CATEGORIES}
    for r in rows:
        if r["supersedes_id"] in by_id:
            continue
        text = json.dumps([r["why"], r["decision"], r["result"], r["evidence"]], ensure_ascii=False).lower().replace("-", "_")
        hits = [t for t in terms if t in text]
        corrections = _corrections(r, by_id)
        category = _category(r, hits)
        if category is None:
            continue
        buckets[category].append(dict(_brief(r), category=category, evidence=r["evidence"], matched_terms=hits,
                                      correction=corrections[0] if corrections else None, corrections=corrections,
                                      correction_out_of_scope=r["is_superseded"] and not corrections))
    for bucket in buckets.values():
        bucket.sort(key=lambda i: -len(i["matched_terms"]))
    items = [b[n] for n in range(cap) for b in buckets.values() if n < len(b)][:cap]
    return dict(result, ok=True, items=items, count=len(items), scanned=len(rows),
                counts={k: sum(i["category"] == k for i in items) for k in buckets})
