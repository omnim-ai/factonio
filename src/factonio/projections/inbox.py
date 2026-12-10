"""`GET /v2/inbox` and the `GET /status` ``attention`` summary: the single-source attention read model.

Pure core (zero I/O): `workstream_items` turns one memoized `workstreams.project_view` pair into its reply / design /
publish / land / review items (exactly what `workstreams.project_view` counts, so a workstream's ``needs_you_count``
equals its needs-you items), `reply_items` also serves the workstream-less needs-input cards
(`workstreams.loose_replies`), `harness_items` reads the `repos.load_repos` harness snapshot, and `build_inbox`
scopes, orders and summarizes them; open audit findings (`ledger.flagged_on`) are only counted (``audit_count``),
never items: they live in Ledger → Flagged. Thin shell:
`load_inbox` composes those read-only loaders; nothing is written, spawned or kicked.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Optional

from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import normalize_trail_phase
from . import actions, ledger, repos, taxonomy, workstreams
from .workstreams import WorkstreamView, served_text

KINDS: tuple[str, ...] = tuple(code for code, _ in taxonomy.INBOX_KINDS)
KIND_LABELS: dict[str, str] = dict(taxonomy.INBOX_KINDS)
QUERY_PARAMS: tuple[str, ...] = ("scope", "session_id")
PREVIEW_MAX = 5
AUDIT_LINK = f"/v2/trail?preset={ledger.FLAGGED_PRESET}"
LOOSE_LINK = "/cards"  # shortcut: a workstream-less card has no /v2 detail; link a /v2 card view once one exists
AUDIT_FALLBACK_PHASE = "retro"  # a flagged row without a recordable phase is corrected as a retrospective
_PIN_MAX_CHARS = 200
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


# --- item builders (pure) ----------------------------------------------------------------------------------------


def item_id(kind: str, ident: Sequence[Any]) -> str:
    """A stable, path-free id: the kind plus a digest of what identifies the item (never a raw host string)."""
    digest = hashlib.sha256(json.dumps([kind, *ident], default=str).encode("utf-8")).hexdigest()[:16]
    return f"{kind}-{digest}"


def make_item(kind: str, ident: Sequence[Any], *, needs_you: bool, title: Any, deep_link: str,
              roots: Sequence[str] = (), context: Any = None, actions_: Iterable[Mapping[str, Any]] = (),
              **refs: Any) -> Item:
    """One inbox item; served text is clipped and host-path / barrier-checked (`workstreams.served_text`), and
    ``refs`` sets ``workstream``, ``unit_key``, ``repo``, ``card_id`` and ``created_ms`` (``None`` when absent)."""
    out = {"id": item_id(kind, ident), "kind": kind, "needs_you": needs_you,
           "title": served_text(title, workstreams.TITLE_MAX_CHARS, roots) or KIND_LABELS[kind],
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


def _pin(value: Any) -> Optional[str]:
    """A ledger field usable as a `POST /v2/trail/decisions` text pin, else ``None`` (the pin is omitted)."""
    ok = isinstance(value, str) and value.strip() and len(value) <= _PIN_MAX_CHARS and value.isprintable()
    return value if ok else None


def _slug(value: Any) -> Optional[str]:
    try:
        return validate_workstream_slug(value)
    except ValueError:
        return None


def _phase(value: Any) -> str:
    try:
        return normalize_trail_phase(value)
    except ValueError:
        return AUDIT_FALLBACK_PHASE


def add_evidence(row: Mapping[str, Any]) -> dict[str, Any]:
    """The ``add_evidence`` correction of one flagged row (disabled for an override or a reserved system row)."""
    return actions.add_evidence_action(
        supersedes_id=row["id"], phase=_phase(row.get("phase")), workstream=_slug(row.get("workstream")),
        repo=_pin(row.get("repo")), card_id=_pin(row.get("card_id")), target_is_override=row["is_override"] is True,
        target_is_reserved=row.get("is_reserved") is True)


def audit_items(flagged: Iterable[Mapping[str, Any]], keep: Callable[[Mapping[str, Any]], bool],
                roots: Sequence[str] = ()) -> list[Item]:
    """One ``audit_finding`` item per kept open `trail --audit` finding row (non-enacting ``note`` / ``correction``
    rows never have one); its ``add_evidence`` action posts a correction superseding the row.

    shortcut: `build_inbox` no longer serves these items (findings are only ``audit_count``); deleting this and
    `add_evidence` drops this module to 3 imports and inverts SDP onto `workstreams` / `repos` (the zero-entry
    `SDP_RATCHET` of `tests/test_architecture_invariants.py`); delete them once a new consumer or a split restores
    the instability order."""
    out = []
    for row in flagged:
        if keep(row):
            kinds = ", ".join(str(k).replace("_", " ") for k in row["flag_kinds"])
            why = str(row.get("why") or "").strip().splitlines()
            out.append(make_item("audit_finding", (row["id"],), needs_you=True, title=f"{row['label']} ({kinds})",
                                 context=why[0] if why else None, workstream=_slug(row.get("workstream")),
                                 repo=_pin(row.get("repo")), card_id=_pin(row.get("card_id")),
                                 created_ms=row.get("ts_ms"), deep_link=AUDIT_LINK, actions_=[add_evidence(row)],
                                 roots=roots))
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


# --- thin read-only shell ----------------------------------------------------------------------------------------


def load_inbox(session_id: Optional[str] = None) -> dict[str, Any]:
    """The global (``session_id`` ``None``) or chat-session inbox from one `workstreams.load_scope` read (memoized
    views, running count, workstream-less replies and every audit finding, all from one
    `trail.db` snapshot) and the harness snapshot. `watermark.StoreUnavailableError` (never an empty body) when
    `kanban.db`, `trail.db`, `config.yaml` or `repos.json` is unreadable or corrupt."""
    read = workstreams.load_scope(session_id)
    registry = repos.read_registry()
    payload = repos.load_repos()
    return build_inbox("global" if session_id is None else "session", read.views, payload, read.flagged,
                       read.running_count, workstreams.host_roots(registry), read.loose_replies)
