"""Exercise the normal review handoff and decision writers after synthetic worker reports."""

import hashlib
from typing import Any
from unittest.mock import patch


def question(card: str, repo: str, slug: str, change: int | str, head: str, **facts: Any) -> Any:
    from factonio.orchestrator.review_questions import _data

    review = {"repo": repo, "head_sha": head, "base_branch": "main", "round_id": f"d_{card}",
              "verify_card_ids": [card], "verdicts": {card: "reject"}, "panel_id": None, "consensus": None}
    return _data({"repository": repo, "slug": slug, "unit": None, "round": review["round_id"], "change_id": change,
                  "scope": "built_in", "after": "", "before_publication": False, "reruns": {}, "review": review,
                  "card_id": card, "findings": ["Code Check · Rejected: Synthetic finding."], **facts}, "")


def acceptance(change: int | str, head: str, cards: list[str]) -> dict[str, Any]:
    return {"id": "d_cs1", "decision": "review_rejected", "ts": "2026-09-21T12:00:00+00:00",
            "result": "accepted", "is_superseded": False, "actor": "owner",
            "evidence": {"repo": "acme/api", "change_id": change, "head_sha": head, "verify_card_ids": cards}}


def review_cards(cards: list[dict[str, Any]], records: Any = None, runs: Any = None) -> tuple[list[dict[str, Any]], Any]:
    """Overlay recorded reviews on pure projection inputs, keeping the test clock and target variations.

    Simple fixtures give each Build one pair (or Code alone). Panels and repeat reviews supply their own starts.
    """
    from factonio.metrics.card_scope import include_checks
    from tests._repo_fixtures import build_records

    rows = [dict(c) for c in cards]
    if not records or not records.rounds:
        for code in rows:
            if code["phase"] != "verify-code" or code.get("panel_id"):
                continue
            pair = {c["phase"].removeprefix("verify-"): c for c in rows
                    if c["phase"] in ("verify-code", "verify-behavior") and c["parents"] == code["parents"]}
            target = code["pr"] or code["local_target"]
            start = dict(cards={k: c["id"] for k, c in pair.items()}, verdicts={k: c["verdict"] for k, c in pair.items()},
                         build=code["parents"][0], unit=code["unit"], head=target["head_sha"], change=target.get("number"),
                         branch=target.get("branch"), base=target.get("base_branch", "main"))
            if "behavior" not in pair:
                start["mechanical_checks_receipt"] = {"ran": True, "ok": True, "hooks_ok": True}
            if code.get("specialists"):
                start["specialists"] = code["specialists"]
                start["verdicts"].update(code["specialist_verdicts"])
                start["findings"] = code["specialist_findings"]
            code["review_start"] = start
        records = build_records(rows, runs or {}, records=records)
    include_checks(records, rows, list(records.rounds or {}))
    fields = ("review_seq", "review_latest", "review_passed", "review_historical_pass", "panel_result")
    projected = [{**c, **{k: row[k] for k in fields if k in row}} for c, row in zip(cards, rows, strict=True)]
    return projected, records


def failure_order(ids: list[str], order: dict[str, int], *, panel: bool = False) -> int | None:
    """One Panel begins with its first lane. Independent failures survive until all have been retried."""
    if not ids or not all(c in order for c in ids):
        return None
    return (min if panel else max)(order[c] for c in ids)


def _successor(review: dict[str, Any], ids: list[str], order: dict[str, int], builds: list[str]) -> str | None:
    failed = review["review"].get("verify_card_ids")
    start = failure_order(failed or ids, order, panel=not failed)
    return max((b for b in builds if start is not None and order[b] > start), key=order.__getitem__, default=None)


def projected(facts: Any) -> Any:
    """Pair a pure board fixture with the matching ledger snapshot, then use the real overlay and item builders."""
    from factonio import ledger
    from factonio.ledger.questions import Question
    from factonio.metrics.workstream_summary.units import _failing_set, unit_change
    from factonio.projections import ledger as projection, workstream_actions as acts, workstreams as ws

    stream = facts.workstream
    _, units, panels = ws.workstream_projection(stream, facts.cards, facts.meta, facts.meta.get("governing_trail"), arenas=facts.arenas)
    retired = acts.retirements(units, facts)
    order = {c["id"]: i for i, c in enumerate(sorted(facts.cards, key=ws.chrono_key))}
    cached = {stream: ws.project_view(facts)}
    found = []
    for unit in units:
        key, cards = unit["key"], unit["cards"]
        target = unit_change(key, cards)
        if not target:
            continue
        repo, change = target
        slug = acts.unit_policy({"repo": repo}, facts)[2]
        if not slug:
            continue
        current = [c for c in cards if c["phase"] != "build" or c["status"] == "done"]
        # Reconstruct the question as it stood before the repair withdrew it.
        if len(current) != len(cards) and any("review_seq" in c for c in current):
            from factonio.verification.rounds import unit_rounds
            failed = _failing_set(unit_rounds(current)[-1], panels, single_round=True)
        else:
            failed = _failing_set(current, panels)
        specialist = facts.specialist_reviews.get(key, {}).get("review", {})
        if failed:
            ids = [c["id"] for c in failed[2]]
            scope = "built_in"
        elif specialist.get("countersignable"):
            ids = [r["card_id"] for r in specialist["reviewers"]]
            scope = "specialist"
        else:
            continue
        stamped = retired.units.get(key)
        builds = [at[2] for at, _ in retired.builds.get(stamped, ())] if stamped else []
        if not facts.builds:
            builds = [c["id"] for c in cards if c["phase"] == "build" and c["status"] == "running"]
        card = ids[0] if ids[0] in order else cards[0]["id"]
        head = next((t["head_sha"] for c in cards if (t := c.get("pr") or c.get("local_target"))), "a" * 40)
        data = question(card, repo, slug, change, head, scope=scope, unit=stamped[0] if stamped else None,
                        after="accept_review" if unit.get("countersigned") else "")
        ident = hashlib.sha256(f"{stream} {data['digest']}".encode()).hexdigest()[:12]  # two Workstreams never share a question
        asked = ledger.Event(1, f"e_{ident}", stream, 1, "decision.asked", 1, "2026-09-21T12:00:00.000000Z",
                             "system", None, None, data)
        end = None
        if successor := _successor({"review": {"verify_card_ids": ids if failed else []}}, ids, order, builds):
            end = ledger.Event(2, "e_000000000002", stream, 2, "decision.withdrawn", 1, asked.at, "system", asked.id,
                               None, {"successor": successor, "reason": "A repair started."})
        found.append(Question(asked, end))
    # A synthetic board has no ledger file: nothing here may look for one.
    with patch.object(projection, "read_questions", return_value=found), patch.object(ledger, "delayed", return_value=[]), \
            patch.object(projection, "_forge_replies", return_value=[]):
        projection.overlay_questions(cached, {stream: None}, {"status": "needs_you", "status_label": ws.STATUS_LABELS["needs_you"],
                                                            "tone": "warn", "status_reason": None})
    return cached[stream]


def specialist_round(policy: list[dict[str, Any]], **options: Any) -> dict[str, str]:
    """Admit the pair or panel together with its specialists, once."""
    from tests import test_land_gate_wiring as lg
    from tests._repo_fixtures import _complete
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    stream = options.get("workstream", "t-sp")
    panel = options.get("panel_lanes")
    if panel:
        options.update(rigor="high", vendors=[m["vendor"] for m in panel],
                       panel_lanes=[dict(m, code_model={}, behavior_model={}) for m in panel])
    with connect_closing() as conn:
        for lane in ("code", "behavior"):
            key = f"verify_{lane}_task_id"
            if panel:
                options[key] = panel[0][key]
            elif key not in options:
                options[key] = kb.create_task(conn, title=f"[{lane}]", tenant=stream, assignee="factonio",
                                              skills=[f"factonio:verify-{lane}"])
                _complete(options[key], "pass", head_sha=options.get("head", lg.SHA))
    return lg._round(policy, builtins=None if panel else {"code": "pass", "behavior": "pass"}, **options)


def choice(view: Any, option: str = "accept_review") -> Any:
    from factonio.projections import inbox

    [action] = [a for item in inbox.workstream_items(view) for a in item["actions"] if a["pins"].get("option") == option]
    return action


def pending(stream: str, scope: str = "built_in") -> list[Any]:
    from factonio import ledger
    from factonio.ledger.questions import questions
    from factonio.orchestrator.decisions import finished
    from factonio.orchestrator.review_questions import sync

    sync(stream, finished)
    return [q.asked for q in questions(ledger.read(stream)).values() if not q.end and q.asked.data["kind"] == "review_rejected"
            and q.asked.data["facts"]["scope"] == scope]


def answer(asked: Any, option: str = "accept_review", note: str = "Owner accepts the residual risk.", *, worker: bool = False) -> dict[str, Any]:
    from factonio.orchestrator.decisions import decide
    from factonio.verification.decision_host import Caller

    return decide(asked.stream, asked.id, option, note, asked.data["digest"], Caller("desktop", worker, (), True))
