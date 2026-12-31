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


def projected(facts: Any) -> Any:
    """Pair a pure board fixture with the matching ledger snapshot, then use the real overlay and item builders."""
    from factonio import ledger
    from factonio.ledger.questions import Question
    from factonio.metrics.workstream_summary.units import _failing_set, unit_change
    from factonio.orchestrator.review_questions import _successor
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
    with patch.object(projection, "read_questions", return_value=found), patch.object(ledger, "delayed", return_value=[]):
        projection.overlay_questions(cached, {stream: None}, {"status": "needs_you", "status_label": ws.STATUS_LABELS["needs_you"],
                                                            "tone": "warn", "status_reason": None})
    return cached[stream]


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
