"""Target-pinned publish, land and Merge Gate refresh of a Workstream that delivers through an integration branch.

The server resolves the target itself (`repos.resolve_delivery_route`); every pin of the request is only compared with it, so
none can select a destination. The owner's confirmed request is the approval of exactly those terms, and `repos.deliver_bound`
reads and judges everything again under its lock before each effect."""

from __future__ import annotations

import importlib
import sqlite3
from typing import Any, NoReturn, Optional

from fastapi import HTTPException

from . import bootstrap, validation

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_ledger = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.ledger")
_policy = importlib.import_module(f"{bootstrap.PKG_NAME}.entrypoints.agent_tools_policy")
_repos = importlib.import_module(f"{bootstrap.PKG_NAME}.repos")
_target = importlib.import_module(f"{bootstrap.PKG_NAME}.verification.delivery_target")
_vocabulary = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.vocabulary")
_watermark = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.watermark")

SCOPE_FIELDS = ("target", "target_repo", "base_branch", "binding_revision")
_TERM_FIELDS = ("target", "target_repo", "binding_revision", "from_integration")  # `base_branch` is a direct field too
_EFFECTS = {"publish": ("published", "pushed", "created"), "land": ("merged", "queued", "local_synced"), "inspect": ()}
# Refusals that say a governing store could not be read or written, and those that say the forge did not answer.
_STORE_CHECKS = frozenset({"state_unknown", "unrecorded"})
_FORGE_CHECKS = frozenset({"base_check_failed", "branch_check_failed", "change_check_failed"})
_STORE_LOST = "A store that governs this Workstream is unavailable."


def names_target(body: dict[str, Any]) -> bool:
    """Whether a request carries any term of a bound target; it then never runs as a direct delivery."""
    return any(name in body for name in _TERM_FIELDS)


def _refuse(status: int, operation: str, check: str, message: str) -> NoReturn:
    raise HTTPException(status_code=status, detail=_public({
        "ok": False, "refused": True, **dict.fromkeys(_EFFECTS[operation], False), "check": check, "error": message}))


def _public(value: Any) -> Any:
    """Git and hook output in an error can name the checkout, so every path goes, wherever it sits."""
    try:
        registry = _config.list_repos()
    except ValueError:
        registry = {}
    return validation.scrub_public(_ledger.redact_host_paths(value, _watermark.host_roots(registry)))


def _status(check: Optional[str], refused: bool, kind: Optional[str] = None) -> int:
    """``kind``: why the fork could not be used (`IntegrationRefused`), when that is the refusal."""
    if check in _STORE_CHECKS or kind == "unavailable":
        return 503
    return 502 if check in _FORGE_CHECKS or kind == "forge" or not refused else 409


def _pins(body: dict[str, Any], operation: str) -> dict[str, Any]:
    """The validated scope of a bound request; ``422`` when one of its pins is missing or malformed."""
    pins: dict[str, Any] = {name: validation.require_clean_str(body, name, required=True) for name in SCOPE_FIELDS}
    if pins["target"] not in _vocabulary.DELIVERY_TARGETS:
        raise validation.unprocessable(f"target must be one of {', '.join(_vocabulary.DELIVERY_TARGETS)}.")
    if "workstream" not in body:
        raise validation.unprocessable("workstream is required with target.")
    pins["workstream"] = validation.validate_workstream_slug(body["workstream"])
    if operation == "publish":
        if "from_integration" not in body:
            raise validation.unprocessable("from_integration is required with target.")
        pins["from_integration"] = validation.require_strict_bool(body, "from_integration")
    return pins


def _resolve(entry: dict[str, Any], operation: str, pins: dict[str, Any], call: dict[str, Any]) -> Any:
    """The current route of the request, equal to every pin; ``409`` otherwise."""
    try:
        policy = _config.resolve_publish_policy(repo=entry) if operation == "publish" else _config.resolve_merge_policy(repo=entry)
        named = {"target": pins["target"], **({"from_integration": pins["from_integration"]} if operation == "publish" else {})}
        route = _repos.resolve_delivery_route(entry, operation, {**call, **named}, workstream=pins["workstream"],
                                              upstream_policy=policy)
    except _target.DeliveryRefused as exc:
        here = entry.get("integration_repo" if pins["target"] == "integration" else "repo")
        if exc.check == "publication" and str(here).lower() == pins["target_repo"].lower():
            _published(pins, operation, call["change_id"])
        status = 409 if exc.check == "state_unknown" and _conflicting(pins["workstream"]) else _status(exc.check, True)
        _refuse(status, operation, exc.check, f"Refused before any write: {exc}.")
    except (_vocabulary.StateUnknown, sqlite3.Error, OSError):  # their text can name host paths
        _refuse(503, operation, "state_unknown", _STORE_LOST)
    except ValueError as exc:
        _refuse(409, operation, "policy", f"Refused before any write: {exc}")
    stale = [name for name in (*SCOPE_FIELDS, "workstream") if getattr(route, name) != pins[name]]
    if stale:
        _refuse(409, operation, "stale_terms", f"The delivery target changed since it was shown ({', '.join(stale)}). Nothing was "
                                               "written; review the current terms.")
    return route


def _conflicting(workstream: str) -> bool:
    """Whether an unknown binding was read but no longer fits the registration, which only the owner can resolve."""
    return _repos.workstream_binding(workstream).revision is not None


def _published(pins: dict[str, Any], operation: str, change_id: int) -> dict[str, Any]:
    """The Workstream's newest publication of a Change on exactly the pinned target; ``404`` without one."""
    try:
        known = _repos.recorded_publication(pins["workstream"], pins["target"], pins["target_repo"], change_id)
    except _target.DeliveryRefused as exc:
        _refuse(_status(exc.check, True), operation, exc.check, _STORE_LOST)
    if known is None:
        raise HTTPException(status_code=404, detail="This Workstream published no such Change on that target.")
    return dict(known)


def deliver(entry: dict[str, Any], operation: str, body: dict[str, Any], call: dict[str, Any], card_id: Optional[str]) -> Any:
    """Publish or land the confirmed terms ``call`` on the target that ``body`` pins."""
    if _config.in_worker_context():
        raise validation.forbidden("Delivering through an integration branch is owner-only here: a worker cannot confirm it.")
    pins = _pins(body, operation)
    if operation == "land" and call.get("method") is None:
        raise validation.unprocessable("method is required with target.")
    route = _resolve(entry, operation, pins, call)
    if not route.bound:
        _refuse(409, operation, "stale_terms", "This Workstream has no integration branch now. Nothing was written.")
    if route.policy != "ask":
        _refuse(409, operation, "stale_terms", f"{route.policy_field} is {route.policy} now, so Factonio does this itself. Nothing "
                                               "was written.")
    if operation == "land" and call["method"] != _merge_method(entry):
        _refuse(409, operation, "stale_terms", "The Repository's merge method changed since it was shown. Nothing was written.")
    decision = _policy.delivery_decision(entry, call, route, pins["workstream"])
    if decision is None:
        raise validation.unprocessable("The branch, title, Change or method of this request is not valid.")
    try:
        res = _repos.deliver_bound(decision, card_id=card_id, actor="human")
    except (_vocabulary.StateUnknown, sqlite3.Error, OSError):
        raise HTTPException(status_code=503, detail=_public({
            "ok": False, "check": "state_unknown", "error": f"{_STORE_LOST} What this request did is not confirmed; confirm it "
                                                            "again to continue from the live state."})) from None
    return _answer(res, operation)


def _merge_method(entry: dict[str, Any]) -> Optional[str]:
    try:
        return str(_config.resolve_merge_method(repo=entry))
    except ValueError:
        return None


def _answer(res: dict[str, Any], operation: str) -> Any:
    """``200`` only for a confirmed and recorded effect; an error still names every effect that did happen."""
    public = _public(res)
    if res.get("ok") and res.get("published" if operation == "publish" else "merged"):
        return public
    unread = (res.get("gate") or {}).get("ok") is False
    raise HTTPException(status_code=502 if unread else _status(res.get("check"), bool(res.get("refused")), res.get("kind")),
                        detail=public)


def refresh_scope(entry: dict[str, Any], body: dict[str, Any], change_id: int) -> Optional[str]:
    """The fork whose Change ``change_id`` a pinned refresh reads (``None``: the upstream Repository has it), once it is a
    Change that the Workstream published on exactly that target. Reading a gate is never consent."""
    pins = _pins(body, "inspect")
    route = _resolve(entry, "inspect", pins, {"change_id": change_id})
    if _published(pins, "inspect", change_id).get("binding_revision") != route.binding_revision:
        _refuse(409, "inspect", "stale_terms", "The Change was published under an earlier integration branch.")
    return str(route.target_repo) if route.target == "integration" else None

