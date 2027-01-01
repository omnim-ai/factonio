"""Join the findings fixtures' review Cards to Build records, in memory or on a board."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from tests._repo_fixtures import HEAD_SHA, build_records, seed_check, seed_panel, seed_review

REPO = "acme/svc"
WS = "acme-svc-ledger"


def projected(tasks: list[dict[str, Any]], runs: dict[str, Any], *, entry: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Use the same admission and projection as the board cases, without writing to disk."""
    tasks = [dict(t, workstream=WS) for t in tasks]
    ordered = sorted(tasks, key=lambda t: t.get("seq", 0))
    return build_records(ordered, runs, repository=REPO, entry=entry).inputs(WS, tasks)


def findings(tasks: Any, runs: Any, *args: Any, **kw: Any) -> Any:
    from factonio.verification.findings_ledger import build_findings_ledger

    if tasks and all(isinstance(t, dict) and "id" in t and "check_report" not in t for t in tasks):
        tasks = projected(tasks, runs or {})
    return build_findings_ledger(tasks, runs, *args, **kw)


def _report(task: dict[str, Any], records: list[Any]) -> tuple[dict[str, Any], float | None] | None:
    from factonio.verification.panel import parse_json_dict

    if task.get("status", "done") not in ("done", "archived") and not task.get("reported"):
        return None
    for record in records:
        meta = parse_json_dict(record.get("metadata")) if isinstance(record, dict) else {}
        if meta.get("verdict") in ("pass", "reject", "inconclusive"):
            return meta, record.get("ended_at")
    return None


def _members(tasks: list[dict[str, Any]], start: int, stream: str, unit: str | None) -> tuple[dict, dict, dict]:
    """Adjacent checks of the same Unit form a pair or one panel; another Code Check starts another review."""
    from factonio.verification.panel import classify_phase_from_card, parse_panel_tag, parse_unit_slug

    cards: dict[str, str] = {}
    vendors: dict[str, str] = {}
    behavior: dict[str, str] = {}
    first = tasks[start]
    panel = parse_panel_tag(first.get("body"))
    for task in tasks[start:]:
        lane = (classify_phase_from_card(task) or "").removeprefix("verify-")
        tag = parse_panel_tag(task.get("body")) or {}
        key = task["unit"] if "unit" in task else parse_unit_slug(task.get("body"))
        if (task.get("workstream") or "", key, tag.get("panel_id")) != (stream, unit, (panel or {}).get("panel_id")):
            break
        if lane not in ("code", "behavior") or lane in cards and not tag:
            break
        cid = task["id"]
        cards[lane] = cid
        if tag:
            by_vendor = vendors if lane == "code" else behavior
            if tag["vendor"] in by_vendor:
                raise ValueError(f"Duplicate {lane} vendor in panel fixture")
            by_vendor[tag["vendor"]] = cid
    return cards, vendors, behavior


def _roster(tasks: list[dict[str, Any]], members: dict[str, str], stream: str, unit: str | None) -> list[dict[str, Any]]:
    """A repeat of a reviewer starts a new round, just like another Code Check."""
    from factonio.verification.panel import parse_unit_slug

    reviewers = {}
    for t in tasks:
        if not (reviewer := t.get("reviewer")) or reviewer[0] in reviewers or t.get("status") == "cancelled":
            break
        key = t["unit"] if "unit" in t else parse_unit_slug(t.get("body"))
        if (t.get("workstream") or "", key) != (stream, unit):
            break
        rid, role = reviewer
        reviewers[rid] = dict(id=rid, role=role, card_id=t["id"], name=rid, model={}, model_selection="inherit",
                              brief_sha256="a" * 64, start_error=None)
        members[t["id"]] = f"specialist:{rid}"
    return list(reviewers.values())


def review_group(tasks: list[dict[str, Any]], runs: dict[str, Any], start: int, stream: str, unit: str | None,
                 parent: str | None, repository: str, events: list[Any] | None) -> dict[str, tuple[dict, float]]:
    """An omitted lane passes in abbreviated histories. An explicit Card without a report never does."""
    from factonio.verification.panel import parse_json_dict, parse_panel_tag

    first = tasks[start]
    panel = parse_panel_tag(first.get("body"))
    cards, vendors, behavior = _members(tasks, start, stream, unit)
    members = {**{cid: lane for lane, cid in cards.items()}, **dict.fromkeys(vendors.values(), "code"),
               **dict.fromkeys(behavior.values(), "behavior")}
    reviewers = _roster(tasks[start + len(members):], members, stream, unit)
    group = [t for t in tasks[start:] if t["id"] in members]
    prior = {members[t["id"]]: t["prior"] for t in group if "prior" in t}
    reports = {t["id"]: report for t in group if (report := _report(t, runs.get(t["id"], [])))}
    base = (runs.get(parent) or [{}])[-1]
    built = parse_json_dict(base.get("metadata")) if isinstance(base, dict) else {}
    head = first.get("head") or next(iter(reports.values()), ({}, None))[0].get("head_sha", built.get("head_sha") or HEAD_SHA)
    change = first.get("change", built.get("pr_number"))
    target = dict(repository=first.get("repository", repository), head=head, unit=unit, build=parent, events=events, prior=prior,
                  round_id=first.get("round_id"), change=change, branch=None if change else built.get("branch"),
                  base=built.get("base_branch", "main"))
    if reviewers:
        target["specialists"] = dict(schema_version=1, policy_revision="1" * 64, base_branch=target["base"],
                                     reviewers=reviewers)
    if panel and len(vendors) == 1:
        raise ValueError("A panel fixture needs at least two Code Checks")
    for lane in ("code", "behavior"):
        if lane not in cards:
            cards[lane] = f"{first['id']}_{lane}"
            if not first.get("pending_pair"):
                reports[cards[lane]] = ({"verdict": "pass"}, None)
    if panel and len(behavior) > 1:
        lanes = [dict(vendor=v, verify_code_task_id=cid, verify_behavior_task_id=behavior[v],
                      code_model={}, behavior_model={}) for v, cid in vendors.items()]
        seed_review(stream, cards, rigor="high", panel_id=panel["panel_id"], panel_lanes=lanes,
                    vendors=list(vendors), **target)
    elif panel and vendors:
        seed_panel(stream, vendors, cards["behavior"], panel_id=panel["panel_id"], **target)
    else:
        seed_review(stream, cards, **target)
    timed = {}
    for cid, (report, ended) in reports.items():
        if ended is None:
            seed_check(stream, cid, events=events, **report)
        else:
            timed[cid] = (report, ended)
    return timed


def _board() -> Path:
    return Path(os.environ["HERMES_KANBAN_DB"])


def _seed(tasks: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]]) -> None:
    from hermes_cli.kanban_db_connect import connect_closing
    from factonio.verification.panel import classify_phase_from_card
    from factonio.verification.review_correction import parse_mandatory_findings

    history = []
    with connect_closing(db_path=_board()) as conn:
        for t in tasks:
            inserted = conn.execute("INSERT INTO tasks (id, title, body, assignee, status, tenant, skills, created_at) "
                                    "VALUES (?, ?, ?, 'factonio', ?, ?, ?, ?)",
                                    (t["id"], t["title"], t["body"], t["status"], WS, t["skills"], t["created_at"]))
            admission = dict(t, workstream=WS, seq=inserted.lastrowid)
            if classify_phase_from_card(t) == "build":
                admission.setdefault("mandatory", parse_mandatory_findings(t["body"]) or [])
            history.append(admission)
            for r in runs.get(t["id"], []):
                conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, error, "
                             "metadata) VALUES (?, 'factonio', ?, ?, ?, ?, ?, ?)",
                             (t["id"], r["outcome"], t["created_at"], r.get("ended_at", t["created_at"] + 1), r["outcome"],
                              r.get("error"), r["metadata"]))
            for parent in t.get("parents", ()):
                conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", (parent, t["id"]))
    build_records(history, runs, persist=True, repository=REPO)
