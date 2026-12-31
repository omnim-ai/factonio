"""Read merge-only questions once per snapshot and key their cached projections."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..foundation.store_kanban import table_columns
from ..trail.reserved_rows import merge_only_rows_on
from ..verification.merge_only import open_questions
from .owner_gates import GateInputs

Questions = dict[str, list[Mapping[str, Any]]]


class GateReads(NamedTuple):
    questions: Questions = {}


NO_READS = GateReads()


def load_questions(tconn: Optional[sqlite3.Connection], registry: Mapping[str, Any]) -> Questions:
    if tconn is None or not table_columns(tconn, "decisions", strict=True):
        return {}
    try:
        found = open_questions(merge_only_rows_on(tconn))
    except (ValueError, KeyError, TypeError):
        return {}
    out: Questions = {}
    for question in found:
        if question["repo_slug"] in registry:
            out.setdefault(str(question["workstream"]), []).append(question)
    return out


def gate_tokens(names: Sequence[str], registry: Mapping[str, Any], questions: Questions) -> tuple[dict[str, str], GateReads]:
    out = {}
    for name in names:
        raw = [[q["id"], q["evidence"]] for q in questions.get(name, ())]
        out[name] = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest() if raw else ""
    return out, GateReads(questions)


def load_gates(kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection], names: Sequence[str],
               registry: Mapping[str, Any], cards: Sequence[Mapping[str, Any]],
               blocks: Mapping[str, Mapping[str, Any]], reads: GateReads) -> dict[str, GateInputs]:
    return {name: GateInputs(reads.questions[name]) for name in names if reads.questions.get(name)}
