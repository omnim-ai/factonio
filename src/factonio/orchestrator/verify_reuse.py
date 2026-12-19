"""Thin shell of Verify round reuse (#583): under the board's creation lock it gathers the request's resolved identity,
the Workstream's ``spawn_verify`` rows and the Cards they name, asks `verification.pause.round_decision`, and renders a
reused round in the fresh round's response shape. The decision itself is pure."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from ..config.config.specialists import brief_sha256, model_selection
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    CardStateUnknown,
    chunked_in_query,
    open_board,
    open_board_ro,
    preflight_card_creation,
)
from ..foundation.vocabulary import StateUnknown
from ..metrics import load_card_parents
from ..repos.worktree_ownership import kanban_workspaces_root
from ..trail import query_decisions_in_append_order
from ..verification.panel import BEHAVIOR_CHECK_MODE_FULL, parse_unit_slug
from ..verification.pause import (
    TERMINAL_STATUSES,
    card_facts,
    card_phase,
    round_decision,
    round_identity,
    pinned_base_sha,
    round_lane_ids,
)
from .common import phase_model_kwargs
from .mechanical_verify import mv_current_base
from .specialists import subscribe_round_cards
from .verify_cards import mode_result, verify_task_ids


def _model(resolved: Mapping[str, Any]) -> dict[str, Any]:
    """A resolved model without its config source labels, which are not review policy."""
    return {k: resolved.get(k) or None for k in ("provider", "model", "reasoning_effort")}


def request_identity(ctx: Mapping[str, Any], *, rigor: str, panel: Optional[Mapping[str, Any]],
                     mode: Optional[Mapping[str, Any]], receipt: Optional[Mapping[str, Any]],
                     plan: Optional[Mapping[str, Any]], base_branch: Optional[str], ci_policy: Any,
                     has_ui: Optional[bool], base_sha: Optional[str] = None) -> Optional[dict[str, Any]]:
    """`round_identity` of this request's resolved target (with its actual base revision ``base_sha``,
    `actual_base_sha`) and effective review plan, including the specialist policy revision and each reviewer's model
    selection (``None`` when unpinned)."""
    if panel is None:
        lanes = ["verify_code"] + (["verify_behavior"] if receipt is None else [])
        models = [_model(phase_model_kwargs("verify", ctx["slug"], subphase=lane)["resolved"]) for lane in lanes]
    else:
        models = [{"vendor": e.get("vendor"), **_model(e)} for e in panel["entries"]]
    reviewers = [{"id": e["reviewer"]["id"], "role": e["reviewer"]["role"],
                  "brief_sha256": brief_sha256(e["reviewer"]["brief"]), "model": _model(e["model"]["resolved"]),
                  "model_selection": model_selection(e["reviewer"])}
                 for e in (plan or {}).get("entries") or ()]
    target = ctx["target_info"]
    return round_identity({
        "repo": ctx["full_repo"], "workstream": ctx["workstream"], "unit": ctx.get("unit"), "pr_number": ctx["pr"],
        "branch": target["branch"], "base_branch": base_branch, "base_sha": base_sha, "head_sha": target["head_sha"],
        "rigor": rigor,
        "ci_policy": ci_policy, "has_ui": has_ui, "verification_mode": mode, "zero_scope": ctx["zero_scope"],
        "panel": panel is not None,
        "behavior": BEHAVIOR_CHECK_MODE_FULL if receipt is None else "mechanical_only", "models": models,
        "specialists": reviewers, "specialist_policy_revision": (plan or {}).get("policy_revision"),
    })


def actual_base_sha(repo: Mapping[str, Any], local: Optional[Mapping[str, Any]], base_branch: Optional[str],
                    receipt: Any) -> Optional[str]:
    """The base revision this request verifies against, read now: a local target's ``refs/heads/<base>``, else the
    forge's live ``<base>`` (`mv_current_base`). ``None`` (the request has no identity) when it cannot be read or
    the governing Mechanical Verification ``receipt`` pins another base (`pinned_base_sha`)."""
    live = mv_current_base({"base_branch": base_branch, "path": str(repo.get("path") or ""), "local": local,
                            "target_mode": "local" if local is not None else "pr"})
    pinned = pinned_base_sha(receipt)
    return live if pinned is None or pinned == live else None


def _cards(conn: sqlite3.Connection, ids: list[str], scratch_root: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    """`card_facts` of every named Card that exists (completed and archived included): its whole ``tasks`` row and
    parents. ``scratch_root`` is the board's scratch workspace root the dispatcher allocates a claimed Card's
    directory under (``None`` as a round is created: none is claimed yet)."""
    if not ids:
        return {}
    links = load_card_parents(conn, ids, strict=True)
    parent_ids = sorted({p for found in links.values() for p in found})
    parents = {str(t["id"]): dict(t) for t in chunked_in_query(
        conn, "SELECT id, idempotency_key, assignee FROM tasks WHERE id IN ({placeholders})", parent_ids)}
    out = {}
    for t in chunked_in_query(conn, "SELECT * FROM tasks WHERE id IN ({placeholders})", ids):
        task, card = dict(t), str(t["id"])
        out[card] = card_facts(task, [parents.get(p, {"id": p}) for p in links.get(card, ())],
                               workstream=task.get(KANBAN_WORKSTREAM_COLUMN),
                               scratch_path=None if scratch_root is None else str(scratch_root / card))
    return out


def card_bindings(conn: sqlite3.Connection, ids: Iterable[str]) -> dict[str, str]:
    """Card id -> `card_binding` of each Card a round names, read on the round's own board connection as it is
    created (the ``spawn_verify`` row records them; reuse recomputes them from the live rows)."""
    return {i: facts["binding"] for i, facts in _cards(conn, list(ids)).items()}


def decide_round(ctx: Mapping[str, Any], identity: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """`round_decision` over the stores as they are now; call it under the board's creation lock, after the
    creation gate. An unreadable Decision Trail or board is `CardStateUnknown`: nothing is created or reused."""
    workstream = ctx["workstream"]
    try:
        rows = query_decisions_in_append_order(("spawn_verify",), workstream=workstream)
    except StateUnknown:
        raise
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise CardStateUnknown(f"the Decision Trail cannot be read to find an active Verify round ({exc})",
                               workstream) from None
    ids = sorted({i for r in rows if isinstance(r.get("evidence"), Mapping) for i in round_lane_ids(r["evidence"])})
    try:
        with open_board_ro(ctx["board"]) as conn:
            cards = _cards(conn, ids, kanban_workspaces_root(ctx["board"]))
            live = [{"id": t["id"], "phase": card_phase(dict(t)), "unit": parse_unit_slug(t["body"]), "body": t["body"]}
                    for t in conn.execute(f"SELECT id, title, skills, body, status FROM tasks WHERE "
                                          f"{KANBAN_WORKSTREAM_COLUMN} = ?", (workstream,))
                    if t["status"] not in TERMINAL_STATUSES]
    except StateUnknown:
        raise
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the board kanban.db cannot be read to find an active Verify round ({exc})",
                               workstream) from None
    target = ctx["target_info"]
    request = {"repo": ctx["full_repo"], "workstream": workstream, "unit": ctx.get("unit"), "pr_number": ctx["pr"],
               "branch": target["branch"], "base_branch": (identity or {}).get("base_branch"),
               "head_sha": target["head_sha"], "build": ctx.get("impl_card_id"), "identity": identity}
    decision = round_decision(request, rows, cards, live)
    if decision["action"] == "refuse":
        raise CardStateUnknown(f"{decision['why']}; no Verify round was created or reused", workstream)
    return decision


def _panel_lane(lane: Mapping[str, Any]) -> dict[str, Any]:
    raw = lane.get("code_model")
    model: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    return {"vendor": lane.get("vendor"), "provider": model.get("provider"), "model": model.get("model"),
            "label": lane.get("label"), **verify_task_ids(lane.get("verify_code_task_id"),
                                                         lane.get("verify_behavior_task_id")),
            "code_model": lane.get("code_model"), "behavior_model": lane.get("behavior_model"),
            "model_resolved": lane.get("code_model")}


def _specialists(evidence: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    roster = evidence.get("specialists")
    if not isinstance(roster, Mapping):
        return None
    reviewers = [{"id": r.get("id"), "role": r.get("role"), "card_id": r.get("card_id"),
                  "status": "pending" if r.get("card_id") else "not_started", "model": r.get("model"),
                  **({"start_error": r["start_error"]} if r.get("start_error") else {})} for r in roster["reviewers"]]
    return {"policy_revision": roster.get("policy_revision"), "reviewers": reviewers}


def reused_round(ctx: Mapping[str, Any], base: dict[str, Any], row: Mapping[str, Any],
                 mode: Optional[dict[str, Any]], panel: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """The reused round's response, shaped like a fresh one (``base``: `verify.base_result`) with the recorded Card
    ids, models, panel and specialist roster, plus ``round_reused: true``. The caller's session is subscribed."""
    evidence = row["evidence"]
    lanes = [_panel_lane(lane) for lane in evidence["panel_lanes"]] if panel is not None else []
    first = lanes[0] if lanes else evidence
    code_id, behavior_id = first.get("verify_code_task_id"), first.get("verify_behavior_task_id")
    builtins = [i for lane in (lanes or [evidence]) for i in (lane.get("verify_code_task_id"),
                                                               lane.get("verify_behavior_task_id")) if i]
    specialists = _specialists(evidence)
    specialist_cards = [r["card_id"] for r in (specialists or {}).get("reviewers", []) if r["card_id"]]
    with open_board(ctx["board"]) as conn:
        subscribed = subscribe_round_cards(ctx, conn, builtins, None if specialists is None else
                                           {"specialist_cards": specialist_cards})
    mechanical_only = evidence.get("blackbox_mode") != BEHAVIOR_CHECK_MODE_FULL and panel is None
    fields = {"blackbox_card_id": None if mechanical_only else behavior_id,
              "blackbox_mode": evidence.get("blackbox_mode") or BEHAVIOR_CHECK_MODE_FULL,
              **({"mechanical_checks_receipt": evidence.get("mechanical_checks_receipt")} if mechanical_only else {})}
    return {
        **base,
        **verify_task_ids(code_id, behavior_id),
        "code_model": first.get("code_model"), "behavior_model": first.get("behavior_model"),
        "subscribed": subscribed,
        "panel": None if panel is None else {
            "panel_id": evidence.get("panel_id"), "vendors": list(evidence.get("vendors") or []),
            "source": evidence.get("panel_source"), "advisories": list(panel.get("advisories") or []),
            "lanes": lanes,
        },
        **fields,
        **mode_result(mode),
        **({} if specialists is None else {"specialists": specialists, "specialist_cards": specialist_cards}),
        "round_reused": True,
    }


def active_round(ctx: Mapping[str, Any], base: dict[str, Any], mode: Optional[dict[str, Any]],
                 panel: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """Under the board's creation lock, after the creation gate rechecks a pause: the reused round when an equivalent
    one is still unfinished (``ctx["round_identity"]``), else ``None`` (create a fresh one). The owner's resume
    (``resume_of``) always creates its fresh round."""
    if ctx.get("resume_of") is not None:
        return None
    preflight_card_creation(ctx["workstream"], ctx["board"])
    decision = decide_round(ctx, ctx["round_identity"])
    return reused_round(ctx, base, decision["row"], mode, panel) if decision["action"] == "reuse" else None
