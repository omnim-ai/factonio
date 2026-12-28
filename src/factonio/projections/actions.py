"""`ActionV2` builders (pure, zero I/O), one ``<kind>_action`` per kind: already-decided facts in, an action dict out.

Clients render an action and POST ``{**pins, **inputs, "confirmed": true}`` to its ``endpoint`` (relative to
``/api/plugins/factonio``), plus an ``idempotency_key`` iff ``accepts_idempotency_key``; they never re-derive
eligibility. ``disabled_reason`` is non-null iff ``enabled`` is false.
"""

from __future__ import annotations

import re
from typing import Any, Optional

CONFIRMATIONS: tuple[str, ...] = ("none", "hold_or_sha", "confirm")
ACTION_KINDS: tuple[str, ...] = (
    "land_change", "publish_change", "countersign", "revoke_countersign", "approve_design", "request_design_revision",
    "approve_harness", "revoke_harness", "add_evidence", "refresh_gate", "recheck_panel", "countersign_specialists",
    "recheck_blocker", "record_retry_decision", "plan_decision", "promise_approval", "merge_only_limit",
    "rerun_specialist",
)
WHY_MAX_LENGTH = 4000
COVERS_UNAVAILABLE = "What failed is not available here; read the review before countersigning."
OVERRIDE_TARGET_REASON = "An override cannot be corrected; record a new override instead."
RESERVED_TARGET_REASON = "A reserved system decision cannot be corrected; record a note instead."
# The only action endpoints whose body accepts ``idempotency_key`` (every other route rejects unknown keys).
IDEMPOTENT_ENDPOINTS: frozenset[str] = frozenset({"/trail/decisions", "/countersign", "/v2/trail/decisions",
                                                  "/specialists/rerun"})
_PATH_SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
PANEL_ID_RE = re.compile(r"\Avp_[0-9a-f]{6,32}\Z")  # what `POST /panels/evaluate` accepts as ``panel_id``
ITEM_ID_RE = re.compile(r"\A[a-z_]+-[0-9a-f]{16}\Z")  # an inbox item id (`inbox.item_id`)
RECHECK_BLOCKER_BODY: tuple[str, ...] = ("confirmed",)  # what `POST /v2/inbox/{item_id}/recheck` accepts

Pin = Any  # str | int | bool | list[str]; None-valued pins are dropped


def text_input(name: str, label: str, *, multiline: bool = False, required: bool = True,
               max_length: int = 200, initial: Optional[str] = None) -> dict[str, Any]:
    return {"name": name, "label": label, "type": "multiline" if multiline else "text", "required": required,
            "max_length": max_length, "initial": initial}


def _owner_action(kind: str, endpoint: str, pins: dict[str, Pin], label: str, consequence: str,
                  inputs: list[dict[str, Any]], disabled_reason: Optional[str] = None) -> dict[str, Any]:
    """An owner decision whose every pin is served, an implicit Unit's ``None`` too, so the client posts it as ``null``."""
    return {**action(kind, label, consequence, endpoint, pins=pins, inputs=inputs, disabled_reason=disabled_reason),
            "pins": pins}


def plan_decision_action(*, pins: dict[str, Pin], label: str, consequence: str, feedback: bool,
                         recorded: Optional[str] = None, disabled_reason: Optional[str] = None) -> dict[str, Any]:
    """The owner's choice on the exact plan ``pins`` name (`POST /v2/plan-decision`); a request for changes asks for its
    ``feedback``, filled in with the ``recorded`` one while that still has to be delivered."""
    asked = text_input("why", "What should change", multiline=True, max_length=WHY_MAX_LENGTH, initial=recorded)
    return _owner_action("plan_decision", "/v2/plan-decision", pins, label, consequence, [asked] if feedback else [],
                         disabled_reason)


def promise_approval_action(*, pins: dict[str, Pin], label: str, consequence: str) -> dict[str, Any]:
    """The owner's one approval of an amendment Card's promise change (`POST /v2/promise-approval`)."""
    return _owner_action("promise_approval", "/v2/promise-approval", pins, label, consequence, [_why()])


def merge_only_limit_action(*, pins: dict[str, Pin], label: str, consequence: str) -> dict[str, Any]:
    """The owner's one answer to a merge-only question past the cap (`POST /v2/merge-only-limit`)."""
    return _owner_action("merge_only_limit", "/v2/merge-only-limit", pins, label, consequence, [_why()])


def rerun_specialist_action(*, pins: dict[str, Pin], name: str, required: bool) -> dict[str, Any]:
    """One fresh attempt of one specialist reviewer (`POST /specialists/rerun`), pinned to the round, attempt and target it
    was offered on. An implicit Unit and an absent required policy revision are served, and posted, as ``null``."""
    effect = "Any prior pass for this reviewer and the current countersign immediately stop counting toward clearance." \
        if required else "This advisory review does not block clearance."
    return _owner_action("rerun_specialist", "/specialists/rerun", pins, "Rerun",
                         f"Rerun {name}? This uses 1 Unit Retry. {effect}", [_why()])


def _why() -> dict[str, Any]:
    return text_input("why", "Why", multiline=True, max_length=WHY_MAX_LENGTH)


def _short(sha: str) -> str:
    return sha[:12]


def action(kind: str, label: str, consequence_label: str, endpoint: str, *, pins: dict[str, Pin],
           inputs: Optional[list[dict[str, Any]]] = None, confirmation: str = "confirm", method: str = "POST",
           disabled_reason: Optional[str] = None) -> dict[str, Any]:
    """One `ActionV2` dict: ``enabled`` is ``disabled_reason is None``; ``None`` pins are omitted so posting the pins
    never sends an explicit ``null``. ``ValueError`` on an unknown confirmation, a blank reason or an input that
    shadows a pin or ``confirmed``."""
    if confirmation not in CONFIRMATIONS:
        raise ValueError(f"confirmation must be one of {', '.join(CONFIRMATIONS)}; got {confirmation!r}")
    if disabled_reason is not None and not disabled_reason.strip():
        raise ValueError("disabled_reason must be a non-blank string or None")
    clean_pins = {k: v for k, v in pins.items() if v is not None}
    fields = list(inputs or [])
    shadowed = sorted({f["name"] for f in fields} & {*clean_pins, "confirmed"})
    if shadowed:
        raise ValueError(f"inputs must not shadow pins or 'confirmed': {', '.join(shadowed)}")
    return {
        "kind": kind, "label": label, "consequence_label": consequence_label, "enabled": disabled_reason is None,
        "disabled_reason": disabled_reason, "endpoint": endpoint, "method": method, "pins": clean_pins,
        "inputs": fields, "confirmation": confirmation, "accepts_idempotency_key": endpoint in IDEMPOTENT_ENDPOINTS,
        "terms": None,
    }


def _path_slug(slug: str) -> str:
    if not isinstance(slug, str) or not _PATH_SLUG_RE.fullmatch(slug) or ".." in slug:
        raise ValueError(f"repository slug {slug!r} cannot be used as one URL path segment")
    return slug


def land_change_action(*, repo: str, change_id: Any, expected_head_sha: str, method: str, workstream: Optional[str] = None,
                disabled_reason: Optional[str] = None) -> dict[str, Any]:
    return action(
        "land_change", f"Land #{change_id}",
        f"Merges change {change_id} of {repo} at {_short(expected_head_sha)} ({method}).", "/land-change",
        pins={"repo": repo, "change_id": change_id, "expected_head_sha": expected_head_sha, "method": method,
              "workstream": workstream},
        confirmation="hold_or_sha", disabled_reason=disabled_reason,
    )


def publish_change_action(*, repo: str, branch: str, expected_head_sha: str, title: str, base_branch: Optional[str] = None,
                   workstream: Optional[str] = None, card_id: Optional[str] = None,
                   disabled_reason: Optional[str] = None) -> dict[str, Any]:
    return action(
        "publish_change", "Publish change",
        f"Pushes {branch} to {repo} and opens a Change at {_short(expected_head_sha)}.", "/publish-change",
        pins={"repo": repo, "branch": branch, "expected_head_sha": expected_head_sha, "title": title,
              "base_branch": base_branch, "workstream": workstream, "card_id": card_id},
        confirmation="hold_or_sha", disabled_reason=disabled_reason,
    )


def _qualified(terms: dict[str, Any]) -> str:
    return (f"from {terms['source_repo']}:{terms['source_branch']} to {terms['target_repo']}:{terms['base_branch']} at "
            f"{terms['head_sha']}")


def publish_target_action(*, pins: dict[str, Pin], terms: dict[str, Any], disabled_reason: Optional[str] = None
                          ) -> dict[str, Any]:
    """Publication of a bound Workstream's Unit on the fork or its release upstream. ``terms`` say both endpoints and
    the full commit; ``pins`` are what the server compares with the target it resolves itself."""
    fork = terms["target"] == "integration"
    pushed = f"Pushes the Unit's branch and opens a Change {_qualified(terms)}." if fork else \
        f"Opens a Change {_qualified(terms)}. Nothing is pushed."
    first = f" First creates the integration branch {terms['base_branch']} on {terms['target_repo']}." if terms["creates_base"] else ""
    return {**action("publish_change", "Publish to fork" if fork else "Publish upstream", pushed + first, "/publish-change",
                     pins=pins, confirmation="hold_or_sha", disabled_reason=disabled_reason), "terms": terms}


def land_target_action(*, pins: dict[str, Pin], terms: dict[str, Any], disabled_reason: Optional[str] = None) -> dict[str, Any]:
    """Landing of the Change that `publish_target_action` opened, named with its Repository."""
    fork = terms["target"] == "integration"
    return {**action("land_change", "Land on fork" if fork else f"Land #{terms['change_id']}",
                     f"Merges change {terms['change_id']} of {terms['target_repo']} {_qualified(terms)} ({terms['method']}).",
                     "/land-change", pins=pins, confirmation="hold_or_sha", disabled_reason=disabled_reason), "terms": terms}


def countersign_action(*, repo: str, change_id: Any, expected_head_sha: str, verify_card_ids: list[str],
                panel_id: Optional[str] = None, workstream: Optional[str] = None, covers: Optional[str] = None,
                disabled_reason: Optional[str] = None) -> dict[str, Any]:
    """The owner countersign of exactly the failing built-in round it pins; ``covers``: that round's plain-text
    failures (`covered_failures.summary`), shown before either confirmation."""
    return action(
        "countersign", "Countersign",
        f"Accepts the failing verification round of change {change_id} at {_short(expected_head_sha)} so it may "
        f"land. {covers or COVERS_UNAVAILABLE}", "/countersign",
        pins={"repo": repo, "change_id": change_id, "expected_head_sha": expected_head_sha,
              "verify_card_ids": list(verify_card_ids), "panel_id": panel_id, "workstream": workstream},
        inputs=[_why()], confirmation="hold_or_sha", disabled_reason=disabled_reason,
    )


def countersign_specialists_action(*, repo: str, change_id: Any, expected_head_sha: str,
                                   specialist_reviewer_ids: list[str], policy_revision: str,
                                   base_branch: Optional[str] = None, specialist_generation: Optional[str] = None,
                                   covers: Optional[str] = None, disabled_reason: Optional[str] = None) -> dict[str, Any]:
    """The owner countersign of exactly the failing required specialist reviewers of ``change_id`` (a Change number
    or a branch) at ``expected_head_sha`` under ``policy_revision`` (`POST /countersign` specialist fields), pinned to
    the attempts it was offered on once a required reviewer was rerun (``specialist_generation``); ``covers`` as in
    `countersign_action`."""
    ids = list(specialist_reviewer_ids)
    target = f"branch {change_id}" if isinstance(change_id, str) else f"change {change_id}"
    return action(
        "countersign_specialists", f"Countersign {len(ids)} specialist review{'s' if len(ids) != 1 else ''}",
        f"Accepts the failing required specialist reviews ({', '.join(ids)}) of {target} at "
        f"{_short(expected_head_sha)} under required revision {policy_revision[:12]}. It covers only this {target}; "
        f"it is not publish approval and never covers a built-in check. {covers or COVERS_UNAVAILABLE}", "/countersign",
        pins={"repo": repo, "change_id": change_id, "expected_head_sha": expected_head_sha,
              "specialist_reviewer_ids": ids, "policy_revision": policy_revision, "base_branch": base_branch,
              **({} if specialist_generation is None else {"specialist_generation": specialist_generation})},
        inputs=[_why()], confirmation="hold_or_sha", disabled_reason=disabled_reason,
    )


def revoke_countersign_action(*, repo: str, change_id: Any, countersign_id: str,
                       disabled_reason: Optional[str] = None) -> dict[str, Any]:
    return action(
        "revoke_countersign", "Revoke countersign",
        f"Withdraws the countersign of change {change_id}; it can no longer land on it.", "/countersign",
        pins={"repo": repo, "change_id": change_id, "revoke": countersign_id}, inputs=[_why()],
        disabled_reason=disabled_reason,
    )


def _design_decision(kind: str, label: str, consequence: str, workstream: str, card_id: Optional[str],
                     disabled_reason: Optional[str]) -> dict[str, Any]:
    return action(
        kind, label, consequence, "/trail/decisions",
        pins={"decision": kind, "phase": "design", "workstream": workstream, "card_id": card_id},
        inputs=[_why()], disabled_reason=disabled_reason,
    )


def approve_design_action(*, workstream: str, card_id: Optional[str] = None,
                   disabled_reason: Optional[str] = None) -> dict[str, Any]:
    return _design_decision("approve_design", "Approve design", "Records the design as approved; Build may start.",
                            workstream, card_id, disabled_reason)


def request_design_revision_action(*, workstream: str, card_id: Optional[str] = None,
                            disabled_reason: Optional[str] = None) -> dict[str, Any]:
    return _design_decision("request_design_revision", "Request revision",
                            "Records a design revision request; the design is reworked before Build.",
                            workstream, card_id, disabled_reason)


def approve_harness_action(*, slug: str, expected_digest: str, disabled_reason: Optional[str] = None) -> dict[str, Any]:
    return action(
        "approve_harness", "Approve harness",
        f"Approves the reviewed .factonio/ command digest {expected_digest[:12]} of {slug} for Mechanical "
        "Verification.", f"/repos/{_path_slug(slug)}/harness/approve",
        pins={"expected_digest": expected_digest}, confirmation="hold_or_sha", disabled_reason=disabled_reason,
    )


def revoke_harness_action(*, slug: str, disabled_reason: Optional[str] = None) -> dict[str, Any]:
    return action(
        "revoke_harness", "Revoke harness approval",
        f"Revokes every harness approval of {slug} (all approved digests, not only the live one); Mechanical "
        "Verification stops until a digest is approved again.",
        f"/repos/{_path_slug(slug)}/harness/approve", pins={"revoke": True}, disabled_reason=disabled_reason,
    )


def refresh_gate_action(*, slug: str, change_id: int, expected_head_sha: Optional[str] = None,
                        workstream: Optional[str] = None, disabled_reason: Optional[str] = None,
                        scope: Optional[dict[str, Pin]] = None) -> dict[str, Any]:
    """A live Merge Gate refresh of remote Change ``change_id`` of registered repository ``slug`` (idempotent); with the
    pins of a bound target (``scope``) of the Change on exactly that target."""
    return action(
        "refresh_gate", "Refresh gate", f"Re-reads the CI and review state of change {change_id}"
        f"{' of ' + scope['target_repo'] if scope else ''} from the forge.",
        f"/changes/{_path_slug(slug)}/{change_id}/refresh-gate",
        pins={"expected_head_sha": expected_head_sha, "workstream": workstream, **(scope or {})}, confirmation="none",
        disabled_reason=disabled_reason,
    )


def recheck_panel_action(*, panel_id: str, workstream: Optional[str] = None, disabled_reason: Optional[str] = None
                         ) -> dict[str, Any]:
    """A re-aggregation of Verification Panel ``panel_id`` from its lanes (idempotent; spawns nothing); ``ValueError``
    unless ``panel_id`` matches `PANEL_ID_RE`."""
    if not isinstance(panel_id, str) or not PANEL_ID_RE.fullmatch(panel_id):
        raise ValueError("panel_id must look like vp_<6-32 lowercase hex>")
    return action(
        "recheck_panel", "Re-evaluate panel",
        "Recomputes consensus from the lanes' current verdicts. Starts no new checks.",
        "/panels/evaluate", pins={"panel_id": panel_id, "workstream": workstream}, confirmation="none",
        disabled_reason=disabled_reason,
    )


def add_evidence_action(*, supersedes_id: str, phase: str, workstream: Optional[str] = None, repo: Optional[str] = None,
                 card_id: Optional[str] = None, target_is_override: bool = False, target_is_reserved: bool = False,
                 disabled_reason: Optional[str] = None) -> dict[str, Any]:
    """A correction of ``supersedes_id``; disabled when the target is an override (`ledger.is_override_row`) or a
    reserved system decision (`trail.RESERVED_SYSTEM_DECISIONS`), which `POST /v2/trail/decisions` refuses to
    supersede."""
    if target_is_override and disabled_reason is None:
        disabled_reason = OVERRIDE_TARGET_REASON
    if target_is_reserved and disabled_reason is None:
        disabled_reason = RESERVED_TARGET_REASON
    return action(
        "add_evidence", "Add evidence",
        "Records a correction that supersedes the flagged decision; the original row is kept.", "/v2/trail/decisions",
        pins={"kind": "correction", "phase": phase, "supersedes_id": supersedes_id, "workstream": workstream,
              "repo": repo, "card_id": card_id},
        inputs=[_why()], disabled_reason=disabled_reason,
    )


def recheck_blocker_action(*, item_id: str) -> dict[str, Any]:
    """A read-only re-check of the condition a guard reported on inbox item ``item_id`` (records one Trail row and
    changes nothing else); ``ValueError`` unless ``item_id`` has the inbox item id shape."""
    if not isinstance(item_id, str) or not ITEM_ID_RE.fullmatch(item_id):
        raise ValueError("item_id must be an inbox item id")
    return action(
        "recheck_blocker", "Check again", "Reads git status in the reported checkout. Changes nothing.",
        f"/v2/inbox/{item_id}/recheck", pins={}, confirmation="none",
    )


def record_retry_decision_action(*, repo: str, workstream: str, unit: Optional[str], assessment_card_id: str,
                                 expected_run_id: int, choice: str, label: str, consequence: str,
                                 disabled_reason: Optional[str] = None, owner_why: bool = False) -> dict[str, Any]:
    """The owner's Retry-limit ``choice`` on run ``expected_run_id`` of assessment Card ``assessment_card_id`` (`POST
    /retry-decision`). ``owner_why`` (the choice directs the next Build: `retry_assessment.owner_reason_required`)
    serves the required ``why`` input; otherwise there is no typed reason and the server records that run's
    recommendation as the why. The ``unit`` pin is served even when ``None`` (the implicit Unit), so the client posts
    it as ``null``."""
    pins = {"repo": repo, "workstream": workstream, "unit": unit, "assessment_card_id": assessment_card_id,
            "expected_run_id": expected_run_id, "choice": choice}
    out = action("record_retry_decision", label, consequence, "/retry-decision", pins=pins,
                 inputs=[_why()] if owner_why else None, disabled_reason=disabled_reason)
    return {**out, "pins": pins}
