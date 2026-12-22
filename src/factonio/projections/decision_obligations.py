"""The obligations behind the inbox: which served items are owner questions, from the records that prove it.

Pure core (`obligations`): each item of the projected Workstreams, registered Harnesses and structured interventions
becomes a `decision_requests.Governing` with its proven subject, its opening generation and the facts it asks with.
The lane comes from the one inbox rule (`inbox.workstream_items` / `harness_items`); the subject, provenance and
generation come from the block event and bound Trail row, the review round and roster, the action pins and the owner
events behind it, never from display text. A legacy message, an operational blocker and an unregistered Repository
prove no question.

A generation holds the untruncated governing facts plus their non-repeating source revisions (block event, run and
round ids, completion times, the newest owner event that could reopen the same facts, the Harness files' change
times and the Repository's approval revision), so facts that change and return are a new generation even when no reconciliation ran in between.
shortcut: a Change closed and reopened on the forge between two snapshots leaves no ordered record, so only an
observed closure ends its question; use a forge event cursor once one is stored.

`decision_records` reads the records.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional

from ..config.config import WORKER_PROFILE
from ..verification import decision_requests as core
from . import inbox, specialists

_KIND_OF_ITEM: Mapping[str, str] = {
    "reply_blocked": "blocker_answer", "approve_design": "design_review", "retry_limit_decision": "retry_limit",
    "review_rejection": "countersign", "specialist_rejection": "countersign", core.HARNESS_ITEM: "harness_grant",
    "publish_change": "publish", "land_change": "land"}
_OPTIONS: Mapping[str, list[str]] = {
    "blocker_answer": ["answer"], "design_review": ["approve"], "countersign": ["countersign"],
    "harness_grant": ["approve"], "publish": ["publish"], "land": ["land"],
    "retry_limit": ["complete_fix", "different_approach", "spec_conflict", "verification_problem"]}
_QUESTIONS: Mapping[str, str] = {
    "approve_design": "Approve this Design?", "review_rejection": "Accept this rejected review round?",
    "specialist_rejection": "Accept these failing specialist reviews?", core.HARNESS_ITEM: "Grant this Harness?",
    "publish_change": "Publish this verified branch?", "land_change": "Land this Change?",
    "retry_limit_decision": "How should this Unit continue after its Retry limit?"}


@dataclass(frozen=True)
class Sources:
    """The ordered or non-repeating revisions beside the projected records."""

    board: str
    events: Mapping[tuple[str, str, str], int]  # (decision, lower-case Repository, Change or "") -> newest Trail rowid
    harness: Mapping[str, str]  # slug -> the change identity of its Harness files and its approval revision


NO_SOURCES = Sources("default", {}, {})


def _digest(*parts: Any) -> str:
    return "g_" + hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]


def _clip(value: Any) -> str:
    text = "".join(ch if ch >= " " or ch in "\n\t" else " " for ch in str(value or "").strip())
    return text if len(text) <= core.MAX_TEXT else text[:core.MAX_TEXT - 1] + "…"


def _canonical(payload: Mapping[str, Any]) -> dict[str, str]:
    """Every registered spelling (lower case) -> the one canonical name of its Repository."""
    return {name: (inbox.lower(r.get("repo")) or inbox.lower(r.get("slug")))
            for r in payload.get("repos") or () for name in inbox.repo_names(r)}


def _evidence(*pairs: tuple[str, Any]) -> list[dict[str, str]]:
    return [{"label": label, "text": text} for label, raw in pairs if (text := _clip(raw))]


@dataclass(frozen=True)
class _Ask:
    """What one item's records prove: its subject, governing facts (untruncated) and what to show."""

    subject: dict[str, Any]
    facts: Any
    why: str
    evidence: list[dict[str, str]]
    question: str = ""
    recommendation: Optional[tuple[str, str]] = None


def _block_ask(item: inbox.Item, reply: Mapping[str, Any]) -> Optional[_Ask]:
    """A structured question bound by run id to the Card's current block event; anything else stays a message."""
    brief, event = item["intervention"], (reply.get("block") or {}).get("event") or {}
    if (brief["type"], brief["provenance"]) != ("decision", "structured") or item["card_id"] != reply["card_id"]:
        return None
    options = [(f"option {o['id']}", f"{o['label']}: {o['consequence']}") for o in brief["options"]]
    advice = brief["recommendation"] or {}
    return _Ask({"card": item["card_id"]}, [brief["request_key"], event.get("id"), event.get("run_id"), brief["headline"],
                                            brief["why"], options, advice], brief["why"],
                _evidence(("block", brief["why"]), *options,
                          ("worker suggestion", advice and f"{advice['option_id']}: {advice['why']}")), brief["headline"])


Newest = Callable[[str, Any], int]  # (decision, Change id or None) -> the newest such owner event of this Repository


def _countersign_ask(item: inbox.Item, unit: Mapping[str, Any], newest: Newest) -> _Ask:
    """The current rejected built-in round: its Change, head, Cards, Panel, verdicts and completion."""
    rnd, change = unit["rounds"][-1] if unit["rounds"] else {}, unit.get("change") or {}
    cards = [[c["id"], c["status"], c["verdict"]] for c in rnd.get("cards", ())]
    verdicts = "; ".join(f"{phase}: {verdict}" for phase, verdict in sorted((rnd.get("verdicts") or {}).items()))
    pins = [a["pins"] for a in item["actions"] if a["kind"] == "countersign"]
    signed = newest("countersign_rejection", pins[0].get("change_id"))
    return _Ask({}, [pins, cards, rnd.get("index"), rnd.get("started_ms"), rnd.get("ended_ms"), rnd.get("verdicts"),
                     unit.get("panel") and [unit["panel"]["id"], unit["panel"]["consensus"]],
                     change.get("state") if change.get("state") in ("merged", "closed") else "open", signed],
                item["reason"] or item["sentence"], _evidence(("findings", verdicts or item["context"])))


def _specialist_ask(item: inbox.Item, review: Mapping[str, Any], unit: Mapping[str, Any], newest: Newest) -> _Ask:
    """The gate's governing specialist review: the reviewing Workstream's round, roster, verdicts and findings."""
    failing, change = set(review["failing_reviewer_ids"]), unit.get("change") or {}
    lines = [f"{r['name']}: {r['label']}. " + "; ".join(map(str, r.get("findings") or ()))
             for r in review["reviewers"] if r["id"] in failing]
    pins = [a["pins"] for a in item["actions"]]
    return _Ask({"question": "specialists"},
                [specialists.governing_facts(review),
                 pins, change.get("state") if change.get("state") in ("merged", "closed") else "open",
                 newest("countersign_specialist", pins[0].get("change_id")), newest("update_specialist_policy", None)],
                review["reason"], _evidence(("findings", "\n".join(lines) or review["reason"])))


def _retry_ask(item: inbox.Item, facts: Mapping[str, Any]) -> _Ask:
    pins = [a["pins"] for a in item["actions"]]
    advice = (facts["outcome"], _clip(facts["recommendation"])) if facts["outcome"] and facts["recommendation"] else None
    return _Ask({}, [facts, pins], item["intervention"]["why"] or item["sentence"],
                _evidence(("assessment", facts["recommendation"])), recommendation=advice)


def _change_ask(item: inbox.Item) -> _Ask:
    """A publish or land gate: exactly its served action's pins and consequence."""
    act = item["actions"][0] if item["actions"] else {}
    gates = [("gates", "Verification passed and the Merge Gate is ready at this head.")] if item["kind"] == "land_change" else []
    return _Ask({}, [act.get("pins"), item["created_ms"]], item["reason"] or item["sentence"],
                _evidence(("change", act.get("consequence_label")), *gates))


def _view_asks(view: inbox.WorkstreamView, items: Sequence[inbox.Item], newest: Newest
               ) -> dict[str, Optional[_Ask]]:
    """Item id -> what the Workstream's records prove about it."""
    detail, facts = view
    replies = {r["card_id"]: r for r in facts["reply"]}
    designs = {c["card_id"]: c for c in facts["designs"]}
    units = {u["key"]: u for u in detail["units"]}
    out: dict[str, Optional[_Ask]] = {}
    for item in items:
        kind, unit = item["kind"], units.get(item["unit_key"])
        if kind == "reply_blocked":
            out[item["id"]] = _block_ask(item, replies[item["card_id"]])
        elif kind == "approve_design":
            card = designs[item["card_id"]]
            out[item["id"]] = _Ask({"stage": "design", "card": item["card_id"]}, card, item["reason"] or item["sentence"],
                                   _evidence(("design", card["title"] or item["card_id"])))
        elif unit is None:
            out[item["id"]] = None
        elif kind == "review_rejection":
            out[item["id"]] = _countersign_ask(item, unit, newest)
        elif kind == "specialist_rejection":
            out[item["id"]] = _specialist_ask(item, unit["specialist_review"], unit, newest)
        elif kind == "retry_limit_decision":
            entry = (facts.get("retry") or {}).get(unit["key"])
            out[item["id"]] = _retry_ask(item, entry) if entry and entry["state"] == "owner_decision" else None
        else:
            out[item["id"]] = _change_ask(item)
    return out


def _governing(item: inbox.Item, ask: Optional[_Ask], repo: str, board: str, closed: bool = False) -> core.Governing:
    """The item's `Governing`; without a proven ``ask`` and Repository it carries no slot, so it is no question."""
    if ask is None or not repo:
        return core.Governing(None, item["lane"], item["kind"])
    kind = _KIND_OF_ITEM[item["kind"]]
    outer = {level: value for level, value in (("workstream", item["workstream"]), ("unit", item["unit_key"])) if value}
    subject = {**({} if kind == "harness_grant" else outer), **ask.subject}
    slot = {"board": board, "profile": WORKER_PROFILE, "repo": repo, "kind": kind, "subject": subject}
    generation = _digest(slot, item["kind"], ask.facts, closed)
    label = {"unit": item["title"]} if "unit" in subject and item["title"] else {}
    proposal: dict[str, Any] = {"question": (ask.question or _QUESTIONS[item["kind"]])[:core.MAX_LABEL * 2],
                                "options": _OPTIONS[kind]}
    if ask.recommendation is not None:
        proposal.update(recommendation=ask.recommendation[0], rationale=ask.recommendation[1])
    return core.Governing(generation, item["lane"], item["kind"], slot, {
        "item_id": item["id"], "generation": generation, "why": _clip(ask.why), "evidence": ask.evidence,
        "scope_labels": {k: v[:core.MAX_LABEL] for k, v in label.items()}}, proposal)


def _harness_ask(repo: Mapping[str, Any], item: inbox.Item, sources: Sources) -> _Ask:
    """One digest is a notice while nothing waits on it and a grant from the first affected Workstream on; a further
    link to a waiting grant changes nothing."""
    view, opening = repo["harness"], "notice" if item["lane"] == "maintenance" else "grant"
    return _Ask({"repository": inbox.lower(repo["slug"])},
                [view["live_digest"], opening, sources.harness.get(repo["slug"])], view["reason"] or item["sentence"],
                _evidence(("grant", f"Command digest {view['live_digest']}. {view['reason'] or ''}")))


def obligations(views: Iterable[inbox.WorkstreamView], repos_payload: Mapping[str, Any], sources: Sources = NO_SOURCES,
                roots: Sequence[str] = (), loose: Iterable[Mapping[str, Any]] = ()) -> dict[str, core.Governing]:
    """Inbox item id -> its `Governing`, for every item of the global read. Two items that would claim one slot prove
    neither is its only subject, so neither asks."""
    views, names = list(views), _canonical(repos_payload)
    out: dict[str, core.Governing] = {}
    for view in views:
        raw = inbox.lower(view[0]["repo"])
        repo = names.get(raw, "")
        spellings = [n for n, canonical in names.items() if canonical == repo]

        def newest(decision: str, change: Any, spellings: list[str] = spellings) -> int:
            key = "" if change is None else str(change)
            return max((sources.events.get((decision, s, key), 0) for s in spellings), default=0)

        items = inbox.workstream_items(view, roots)
        asks = _view_asks(view, items, newest)
        for item in items:
            out[item["id"]] = _governing(item, asks[item["id"]], repo, sources.board, view[1].get("closed") is True)
    for item in inbox.reply_items(loose, roots, workstream=None, repo=None, deep_link=inbox.LOOSE_LINK):
        out[item["id"]] = core.Governing(None, item["lane"], item["kind"])
    by_slug = {r["slug"]: r for r in repos_payload.get("repos") or ()}
    for item in inbox.harness_items(repos_payload, lambda _r: True, roots, inbox.active_repos(views)):
        out[item["id"]] = _governing(item, _harness_ask(by_slug[item["repo"]], item, sources),
                                     names.get(inbox.lower(item["repo"]), ""), sources.board)
    claimed = Counter(core.request_id(g.slot) for g in out.values() if g.slot is not None)
    return {i: g if g.slot is None or claimed[core.request_id(g.slot)] == 1
            else core.Governing(None, g.lane, g.kind) for i, g in out.items()}


def unestablished(repos_payload: Mapping[str, Any]) -> frozenset[tuple[str, str]]:
    """The (kind, Repository) pairs this read cannot decide: a Harness whose files could not be read has no digest."""
    names = _canonical(repos_payload)
    return frozenset(("harness_grant", names[inbox.lower(r["slug"])]) for r in repos_payload.get("repos") or ()
                     if r["harness"]["live_digest"] is None)
