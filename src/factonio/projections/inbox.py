"""`GET /v2/inbox` and the `GET /status` ``attention`` summary: the single-source attention read model.

Pure core (zero I/O): `workstream_items` turns one memoized `workstreams.project_view` pair into its reply / design /
publish / land / review items (exactly what `workstreams.project_view` counts, so a workstream's ``needs_you_count``
equals its needs-you items), `reply_items` also serves the workstream-less needs-input cards
(`workstreams.loose_replies`), `harness_items` reads the `repos.load_repos` harness snapshot, and `build_inbox`
scopes, orders and summarizes them; open audit findings (`ledger.flagged_on`) are only counted (``audit_count``),
never items: they live in Ledger → Flagged. The `/v2/inbox` and `/status` adapters gather those read-only
inputs (`workstreams.load_scope`, `repos.load_repos`) and call `build_inbox`; nothing here does I/O.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Optional

from . import taxonomy
from .served import TITLE_MAX_CHARS, served_text

KINDS: tuple[str, ...] = tuple(code for code, _ in taxonomy.INBOX_KINDS)
KIND_LABELS: dict[str, str] = dict(taxonomy.INBOX_KINDS)
QUERY_PARAMS: tuple[str, ...] = ("scope", "session_id")
PREVIEW_MAX = 5
NEEDS_MAX = 3  # `GET /v2/workstreams` ``needs``: a bounded preview; ``needs_you_count`` is the total
LOOSE_LINK = "/cards"  # shortcut: a workstream-less card has no /v2 detail; link a /v2 card view once one exists
SENTENCES: dict[str, str] = {
    "reply_blocked": "A worker is blocked and waits for your reply.",
    "approve_design": "A design waits for your approval before Build starts.",
    "publish_change": "A verified local branch waits for you to publish it as a Change.",
    "land_change": "A verified Change with a green Merge Gate waits for you to land it.",
    "review_rejection": "Verification did not pass this unit; countersign the round to accept it.",
    "approve_harness": "The live .factonio/ harness is not approved; Mechanical Verification waits for you.",
    "audit_finding": "The trail audit flagged this decision; add evidence to close it.",
}

Item = dict[str, Any]
WorkstreamView = tuple[Mapping[str, Any], Mapping[str, Any]]  # `workstreams.project_view`: (detail, attention facts)


# --- item builders (pure) ----------------------------------------------------------------------------------------


def item_id(kind: str, ident: Sequence[Any]) -> str:
    """A stable, path-free id: the kind plus a digest of what identifies the item (never a raw host string)."""
    digest = hashlib.sha256(json.dumps([kind, *ident], default=str).encode("utf-8")).hexdigest()[:16]
    return f"{kind}-{digest}"


def make_item(kind: str, ident: Sequence[Any], *, needs_you: bool, title: Any, deep_link: str,
              roots: Sequence[str] = (), context: Any = None, actions_: Iterable[Mapping[str, Any]] = (),
              **refs: Any) -> Item:
    """One inbox item; served text is clipped and host-path / barrier-checked (`served.served_text`), and
    ``refs`` sets ``workstream``, ``unit_key``, ``repo``, ``card_id`` and ``created_ms`` (``None`` when absent)."""
    out = {"id": item_id(kind, ident), "kind": kind, "needs_you": needs_you,
           "title": served_text(title, TITLE_MAX_CHARS, roots) or KIND_LABELS[kind],
           "sentence": SENTENCES[kind], "context": served_text(context, roots=roots)}
    out.update({key: refs.get(key) for key in ("workstream", "unit_key", "repo", "card_id", "created_ms")})
    return {**out, "deep_link": deep_link, "actions": [dict(a) for a in actions_]}


def _of_kind(unit: Mapping[str, Any], kind: str) -> list[Mapping[str, Any]]:
    return [a for a in unit["actions"] if a["kind"] == kind]


def _unit_ms(unit: Mapping[str, Any]) -> Optional[int]:
    """The latest round's end (else its start): when the unit last moved."""
    last = unit["rounds"][-1] if unit["rounds"] else {}
    return last.get("ended_ms") or last.get("started_ms")


def unit_items(unit: Mapping[str, Any], detail: Mapping[str, Any], base: Mapping[str, Any],
               roots: Sequence[str] = ()) -> list[Item]:
    """``publish_change`` (a publishable unit), ``land_change`` (an enabled land action: verified, Merge Gate green at
    head, policy ``ask``) and ``review_rejection`` (a countersign action: needs the owner only while it is enabled,
    i.e. no Build retry runs; while one runs, its disabled reason is the retry context and sentence)."""
    ident = (detail["workstream"], unit["key"])
    common: dict[str, Any] = {**base, "unit_key": unit["key"], "created_ms": _unit_ms(unit), "title": unit["title"], "roots": roots}
    out = []
    if unit["state"] == "human":
        out.append(make_item("publish_change", ident, needs_you=True, context=detail["title"],
                             actions_=_of_kind(unit, "publish_change"), **common))
    land = [a for a in _of_kind(unit, "land_change") if a["enabled"]]
    if land:
        out.append(make_item("land_change", ident, needs_you=True, context=detail["title"], actions_=land, **common))
    sign = _of_kind(unit, "countersign")
    if sign:
        reason = sign[0]["disabled_reason"]
        item = make_item("review_rejection", ident, needs_you=sign[0]["enabled"], context=reason or unit["badge"],
                         actions_=[*sign, *_of_kind(unit, "revoke_countersign")], **common)
        out.append({**item, "sentence": f"{reason.rstrip('.')}."} if reason else item)
    return out


def reply_items(replies: Iterable[Mapping[str, Any]], roots: Sequence[str] = (), **base: Any) -> list[Item]:
    """One ``reply_blocked`` item per `attention_facts` ``reply`` fact: ``actions: []``, the block reason as context;
    ``base`` sets ``workstream``, ``repo`` and ``deep_link``."""
    return [make_item("reply_blocked", (base.get("workstream"), card["card_id"]), needs_you=True,
                      title=card["title"] or card["card_id"], context=card["reason"], unit_key=card["unit_key"],
                      card_id=card["card_id"], created_ms=card["created_ms"], roots=roots, **base) for card in replies]


def workstream_items(view: WorkstreamView, roots: Sequence[str] = ()) -> list[Item]:
    """Every inbox item of one workstream: replies to needs-input cards (``actions: []``, the block reason as
    context), designs awaiting approval (with their approve / revision actions) and the unit items."""
    detail, facts = view
    name = detail["workstream"]
    base: dict[str, Any] = {"workstream": name, "repo": detail["repo"], "deep_link": f"/v2/workstreams/{name}"}
    out = reply_items(facts["reply"], roots, **base)
    for card in facts["designs"]:
        acts = [a for a in detail["actions"] if a["pins"].get("card_id") == card["card_id"]]
        out.append(make_item("approve_design", (name, card["card_id"]), needs_you=True,
                             title=card["title"] or card["card_id"], context=detail["title"], actions_=acts,
                             unit_key=card["unit_key"], card_id=card["card_id"], created_ms=card["created_ms"],
                             roots=roots, **base))
    for unit in detail["units"]:
        out += unit_items(unit, detail, base, roots)
    return out


def workstream_needs(view: WorkstreamView, roots: Sequence[str] = ()) -> list[dict[str, Any]]:
    """The first `NEEDS_MAX` needs-you items of one workstream in `order_items` order as ``{item_id, kind, title,
    unit_key}``: ``item_id`` is the ``id`` of the very same `GET /v2/inbox` item."""
    needs = [i for i in order_items(workstream_items(view, roots)) if i["needs_you"]]
    return [{"item_id": i["id"], "kind": i["kind"], "title": i["title"], "unit_key": i["unit_key"]}
            for i in needs[:NEEDS_MAX]]


def harness_items(payload: Mapping[str, Any], keep: Callable[[Mapping[str, Any]], bool],
                  roots: Sequence[str] = ()) -> list[Item]:
    """One ``approve_harness`` item per kept repository whose live harness digest is not approved (its
    ``approve_harness`` action pins that digest and is disabled with a reason in a worker context)."""
    out = []
    for repo in payload.get("repos") or ():
        approve = _of_kind(repo["harness"], "approve_harness")
        if approve and keep(repo):
            slug = repo["slug"]
            out.append(make_item("approve_harness", (slug, repo["harness"]["live_digest"]), needs_you=True,
                                 title=f"Approve the harness of {slug}", context=repo["harness"]["reason"],
                                 repo=slug, deep_link=f"/v2/repos/{slug}/harness", actions_=approve, roots=roots))
    return out


# --- scope, order, summary (pure) --------------------------------------------------------------------------------


def order_items(items: Iterable[Item]) -> list[Item]:
    """Needs-you items first, then newest first (undated last), then by id: a total, deterministic order."""
    return sorted(items, key=lambda i: (not i["needs_you"], i["created_ms"] is None, -(i["created_ms"] or 0), i["id"]))


def summarize(items: Sequence[Item], running_count: int, audit_count: int) -> dict[str, Any]:
    """``{need_you_count, running_count, audit_count, preview}``: the needs-you count, the open audit findings in
    scope and the first `PREVIEW_MAX` needs-you items as ``{kind, title}`` (``items`` already in `order_items`
    order)."""
    needs = [i for i in items if i["needs_you"]]
    return {"need_you_count": len(needs), "running_count": running_count, "audit_count": audit_count,
            "preview": [{"kind": i["kind"], "title": i["title"]} for i in needs[:PREVIEW_MAX]]}


def _lower(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def build_inbox(scope: str, views: Sequence[WorkstreamView], repos_payload: Mapping[str, Any],
                flagged: Iterable[Mapping[str, Any]], running_count: int, roots: Sequence[str] = (),
                loose: Iterable[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """The `GET /v2/inbox` body over in-scope ``views`` and the in-scope workstream-less reply facts ``loose``
    (`workstreams.loose_replies`); in ``session`` scope harness items are kept only for the session's repositories.
    ``summary.audit_count`` counts the open audit findings in scope: the views' own in ``session`` scope, every
    ``flagged`` row in ``global`` scope. ``running_count`` is the scope's live running card count
    (`metrics.scope_running_count`), and ``version`` digests the whole body."""
    repo_names = {_lower(d["repo"]) for d, _ in views} - {""}
    session = scope == "session"
    items = [i for view in views for i in workstream_items(view, roots)]
    items += reply_items(loose, roots, workstream=None, repo=None, deep_link=LOOSE_LINK)
    items += harness_items(repos_payload, lambda r: not session or bool({_lower(r.get("slug")), _lower(r.get("repo"))}
                                                                       & repo_names), roots)
    audits = sum(len(f["audit"]) for _, f in views) if session else sum(1 for _ in flagged)
    ordered = order_items(items)
    summary = summarize(ordered, running_count, audits)
    digest = hashlib.sha256(json.dumps([summary, ordered], sort_keys=True).encode("utf-8")).hexdigest()[:16]
    return {"scope": scope, "summary": summary, "items": ordered, "version": f"i{digest}"}

