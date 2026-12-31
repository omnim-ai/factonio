"""Join the findings fixtures' review Cards to Build records, in memory or on a board."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from tests._repo_fixtures import build_history, seed_build

REPO = "acme/svc"
WS = "acme-svc-ledger"


def projected(tasks: list[dict[str, Any]], runs: dict[str, Any], *, entry: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The Build records in a pure round, joined to the original review Cards."""
    from factonio.entrypoints.agent_tools_verify_handoff import _delivered
    from factonio.ledger.builds import builds, review_inputs
    from factonio.verification.panel import classify_phase_from_card, parse_unit_slug

    history: list[Any] = []
    for i, t in enumerate(tasks, 1):
        if classify_phase_from_card(t) != "build":
            continue
        last = (runs.get(t["id"]) or [{}])[-1]
        meta = json.loads(last["metadata"]) if last.get("outcome") == "completed" and last.get("metadata") else {}
        if meta and entry:
            h = _delivered(meta, dict(entry, base="main"))
            meta = dict(meta, pr_number=h["change_id"], head_sha=h["head"], branch=h["branch"], base_branch=h["base"])
        seed_build(WS, t["id"], parse_unit_slug(t["body"]), repository=REPO, created=t["created_at"], seq=i,
                   seed_branch=t.get("seed_branch"), mandatory=t.get("mandatory", ()), sources=t.get("sources"), events=history,
                   handoff=meta if meta.get("pr_number") or meta.get("branch") else None)
    return review_inputs(builds(history), tasks)


def _board() -> Path:
    return Path(os.environ["HERMES_KANBAN_DB"])


def _issued_sources(conn: sqlite3.Connection, admission: dict[str, Any]) -> None:
    """The review run available when this fixture issued each required correction."""
    from factonio.verification.review_correction import parse_mandatory_findings

    owed = admission.setdefault("mandatory", parse_mandatory_findings(admission["body"]) or [])
    sources = {}
    for fid in owed:
        row = conn.execute("SELECT id, metadata FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1",
                           (fid.rsplit("#", 1)[0],)).fetchone()
        if row:
            sources[fid] = [str(row[0]), json.loads(row[1] or "{}").get("head_sha")]
    admission.setdefault("sources", sources)


def _seed(tasks: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]]) -> None:
    from hermes_cli.kanban_db_connect import connect_closing
    from factonio.verification.panel import classify_phase_from_card

    history = []
    with connect_closing(db_path=_board()) as conn:
        for t in tasks:
            inserted = conn.execute("INSERT INTO tasks (id, title, body, assignee, status, tenant, skills, created_at) "
                                    "VALUES (?, ?, ?, 'factonio', ?, ?, ?, ?)",
                                    (t["id"], t["title"], t["body"], t["status"], WS, t["skills"], t["created_at"]))
            admission = dict(t, workstream=WS, seq=inserted.lastrowid)
            if classify_phase_from_card(t) == "build":
                _issued_sources(conn, admission)
            history.append(admission)
            for r in runs.get(t["id"], []):
                conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, error, "
                             "metadata) VALUES (?, 'factonio', ?, ?, ?, ?, ?, ?)",
                             (t["id"], r["outcome"], t["created_at"], r.get("ended_at", t["created_at"] + 1), r["outcome"],
                              r.get("error"), r["metadata"]))
            for parent in t.get("parents", ()):
                conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", (parent, t["id"]))
    build_history(history, runs, persist=True, repository=REPO)
