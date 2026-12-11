"""Confirmation-gated control actions: workstream archive, harness audit / approval, panel and arena evaluation."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from . import bootstrap, validation

_arena = importlib.import_module(f"{bootstrap.PKG_NAME}.arena.arena")
_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_harness = importlib.import_module(f"{bootstrap.PKG_NAME}.harness")
_orchestrator = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator")
_projection_workstreams = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.workstreams")
_repos = importlib.import_module(f"{bootstrap.PKG_NAME}.repos")


def _archive_status(res: dict[str, Any]) -> int:
    if res.get("db_error"):
        return 503
    if res.get("not_found"):
        return 404
    if res.get("refused"):
        return 409
    return 200 if res.get("ok") else 422


def archive_workstream(workstream: str, payload: Any) -> Any:
    workstream = validation.validate_workstream_slug(workstream)
    body = validation.require_json_object(payload)
    validation.reject_unknown_keys(body, ("confirmed", "why", "repo"))
    validation.require_confirmed(body)
    why = validation.require_clean_str(body, "why", max_len=500)
    repo = validation.require_clean_str(body, "repo")
    res = _repos.archive_workstream(workstream, why=why, repo_spec=repo, actor="human", db_path=validation.kanban_db())
    code = _archive_status(res)
    if code == 200:
        return validation.scrub_public(res)
    if code == 409:
        error = res.get("error")
        detail: Any = {
            "ok": False, "archived": False, "refused": True,
            "running_card_ids": res.get("running_card_ids") or [], "error": error, "code": "conflict",
            "message": error if isinstance(error, str) and error.strip() else "The workstream has running cards.",
        }
    elif code == 503:
        # The store error can name host paths (a directory or dangling-symlink kanban.db); never echo it.
        detail = "kanban.db unreadable"
    else:
        detail = res.get("error") or "archive failed"
    raise HTTPException(status_code=code, detail=validation.scrub_public(detail))


def _registered_checkout(slug: str) -> tuple[str, str]:
    """``(registered slug, checkout path)`` of ``slug`` (404 unregistered, 409 missing local checkout)."""
    entry = validation.registered_repo(slug)
    if not isinstance(entry, dict) or not entry.get("slug"):
        raise HTTPException(status_code=404, detail=validation.scrub_public(f"Repository {slug!r} is not registered."))
    repo_slug = str(entry["slug"])
    path = entry.get("path")
    if not (isinstance(path, str) and path.strip() and Path(path).expanduser().is_dir()):
        raise HTTPException(status_code=409, detail=f"Local checkout for {repo_slug} is missing.")
    return repo_slug, path


def audit_repo_harness(slug: str, payload: Any) -> Any:
    body = validation.require_json_object(payload, optional=True)
    validation.reject_unknown_keys(body, ("base_ref",))
    base_ref = validation.require_clean_str(body, "base_ref")
    if base_ref is not None and (base_ref.startswith("-") or any(ch.isspace() for ch in base_ref)):
        raise validation.unprocessable("base_ref must not start with '-' or contain whitespace.")
    repo_slug, path = _registered_checkout(slug)
    try:
        audit = _harness.audit_harness(repo_slug, base_ref=base_ref, actor="human")
    except ValueError as exc:
        message = str(exc)
        aliases = {path, str(Path(path).expanduser()), str(Path(path).expanduser().resolve())}
        for alias in sorted(aliases, key=len, reverse=True):
            message = message.replace(alias, "<checkout>")
        raise validation.unprocessable(validation.scrub_public(message)) from exc
    out = {k: v for k, v in audit.items() if k != "repo_path"}
    return validation.scrub_public({**out, "ok": bool(out.get("ok", True)), "slug": repo_slug})


def _approval_public(res: dict[str, Any], repo_slug: str) -> dict[str, Any]:
    return validation.scrub_public({**{k: v for k, v in res.items() if k != "repo_path"}, "slug": repo_slug})


def get_repo_harness_approval(slug: str) -> Any:
    repo_slug, _ = _registered_checkout(slug)
    try:
        res = _harness.get_harness_approval_status(repo_slug)
    except ValueError as exc:
        raise validation.unprocessable(validation.scrub_public(str(exc))) from exc
    return _approval_public(res, repo_slug)


def approve_repo_harness(slug: str, payload: Any) -> Any:
    if _config.is_worker_profile():
        raise validation.forbidden(_harness.approval.OWNER_ONLY_ERROR)
    body = validation.require_json_object(payload)
    validation.reject_unknown_keys(body, ("confirmed", "expected_digest", "revoke"))
    validation.require_confirmed(body)
    revoke = validation.require_strict_bool(body, "revoke", default=False)
    digest = validation.require_clean_str(body, "expected_digest")
    if revoke == (digest is not None):
        raise validation.unprocessable(
            "Send exactly one of expected_digest (the live digest you reviewed) or revoke: true.")
    repo_slug, _ = _registered_checkout(slug)
    try:
        res = _harness.approve_harness(repo_slug, revoke=bool(revoke), expected_digest=digest, actor="human")
    except _harness.approval.HarnessOwnerOnlyError as exc:
        raise validation.forbidden(validation.scrub_public(str(exc))) from exc
    except ValueError as exc:
        raise validation.unprocessable(validation.scrub_public(str(exc))) from exc
    if res.get("refused"):
        raise HTTPException(status_code=409, detail=_approval_public(res, repo_slug))
    return _approval_public(res, repo_slug)


PANEL_ID_RE = _projection_workstreams.actions.PANEL_ID_RE


PANEL_EVALUATE_FIELDS = ("panel_id", "workstream", "pr_number", "branch", "confirmed")


def evaluate_panel(payload: Any) -> Any:
    body = validation.require_json_object(payload)
    validation.reject_unknown_keys(body, PANEL_EVALUATE_FIELDS)
    validation.optional_confirmed(body)
    panel_id = validation.require_clean_str(body, "panel_id")
    if panel_id is not None and not PANEL_ID_RE.fullmatch(panel_id):
        raise validation.unprocessable("panel_id must look like vp_<6-32 lowercase hex>.")
    workstream = validation.validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    pr_number = validation.require_strict_pos_int(body, "pr_number")
    branch = validation.require_clean_str(body, "branch")
    if pr_number is not None and branch is not None:
        raise validation.unprocessable("Pass either pr_number or branch, not both.")
    if panel_id is None and workstream is None and pr_number is None and branch is None:
        raise validation.unprocessable("Pass panel_id, workstream, pr_number or branch to select a verification panel.")
    try:
        res = _orchestrator.evaluate_verification_panel(
            panel_id=panel_id, workstream=workstream, pr_number=pr_number, branch=branch, record_trail=True
        )
    except ValueError as exc:
        raise validation.unprocessable(validation.scrub_public(str(exc))) from exc
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=validation.scrub_public(str(res.get("error") or "No verification panel found.")))
    return validation.scrub_public(res)


def evaluate_arena(payload: Any) -> Any:
    body = validation.require_json_object(payload)
    validation.reject_unknown_keys(body, ("arena_id", "workstream"))
    arena_id = validation.require_clean_str(body, "arena_id")
    workstream = validation.validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    if arena_id is not None and not _arena.ARENA_ID_RE.fullmatch(arena_id):
        raise validation.unprocessable("arena_id must look like ar_<hex>.")
    if arena_id is None and workstream is None:
        raise validation.unprocessable("Pass arena_id and/or workstream to select an arena.")
    res = _arena.evaluate_arena_public(arena_id=arena_id, workstream=workstream)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=str(res.get("error") or "No arena found."))
    return validation.scrub_public({"ok": True, **res["arena"]})
