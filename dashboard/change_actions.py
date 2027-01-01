"""Confirmation-gated Change and decision actions: human decisions, publish, Merge Gate refresh, land."""

from __future__ import annotations

import importlib
import re
import sqlite3
from typing import Any, Optional

from fastapi import HTTPException, Request, Response

from . import bootstrap, validation

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_decisions = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator.decisions")
_verify = importlib.import_module(f"{bootstrap.PKG_NAME}.repos.publish_verify")
_repos = importlib.import_module(f"{bootstrap.PKG_NAME}.repos")
_repos_forge = importlib.import_module(f"{bootstrap.PKG_NAME}.repos.forge")
_ledger = importlib.import_module(f"{bootstrap.PKG_NAME}.ledger")
_trail = importlib.import_module(f"{bootstrap.PKG_NAME}.trail")
_validators = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.validators")
_vocabulary = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.vocabulary")


HUMAN_DECISION_FIELDS = (
    "decision", "phase", "why", "confirmed", "workstream", "repo", "card_id", "result", "supersedes_id", "evidence",
    "idempotency_key",
)


def log_human_decision(request: Request, response: Response, payload: Any) -> Any:
    body = validation.require_json_object(payload)
    if "actor" in body:
        raise validation.unprocessable("actor is set by the server (always 'human') and must not be supplied.")
    validation.reject_unknown_keys(body, HUMAN_DECISION_FIELDS)
    validation.require_confirmed(body)
    decision = validation.require_clean_str(body, "decision", required=True)
    why = validation.require_clean_str(body, "why", required=True, max_len=4000, multiline=True)
    phase = validation.require_clean_str(body, "phase", required=True)
    # Exact canonical spellings only (no case folding, no historical ``implement`` alias).
    if phase not in validation.HUMAN_DECISION_PHASES:
        raise validation.unprocessable(f"phase must be one of {', '.join(validation.HUMAN_DECISION_PHASES)}.")
    workstream = validation.validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    fields = {name: validation.require_clean_str(body, name) for name in ("repo", "card_id", "result", "supersedes_id")}
    evidence = validation.human_decision_evidence(body)
    idempotency_key = validation.human_decision_idempotency_key(request, body)
    kwargs = {"workstream": workstream, "repo_slug": fields["repo"], "phase": phase, "card_id": fields["card_id"],
              "actor": "human", "why": why, "evidence": evidence, "result": fields["result"],
              "supersedes_id": fields["supersedes_id"], "reject_reserved": True, "idempotency_key": idempotency_key}
    try:
        _trail.validate_user_decision(str(decision))
        _decisions.refuse_owner_decision(str(decision))
        row, replayed = _trail.log_decision_idempotent(str(decision), **kwargs)
    except _trail.IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=validation.scrub_public(str(exc))) from exc
    except _trail.DecisionNotFoundError as exc:
        raise HTTPException(status_code=404, detail="supersedes_id does not reference an existing decision.") from exc
    except ValueError as exc:
        raise validation.unprocessable(validation.scrub_public(str(exc))) from exc
    except (_ledger.LedgerUnavailable, sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="The ledger is unavailable. The note was not recorded.") from exc
    out: dict[str, Any] = {"ok": True, "decision": validation.scrub_public(row)}
    if not replayed:
        return out
    response.status_code = 200
    return {**out, "replayed": True}


PUBLISH_FIELDS = (
    "repo", "branch", "expected_head_sha", "title", "body", "base_branch", "draft", "workstream", "card_id", "confirmed",
)


def _kick_published_gate(entry: dict[str, Any], full_repo: str, repo_slug: str, res: dict[str, Any]) -> None:
    """Non-blocking Merge Gate refresh of a just-published GitHub / GitLab Change; never raises."""
    try:
        forge, change_id = _repos_forge.repo_forge_id(entry), res.get("change_id")
        if forge not in ("github", "gitlab") or type(change_id) is not int or change_id < 1:
            return
        _repos.kick_gate_refresh_if_due([{
            "forge": forge, "repo": full_repo, "repo_slug": repo_slug, "change_id": change_id,
            "head_sha": res.get("head_sha"), "merged": False,
        }])
    except Exception:  # the publish already succeeded; a refresh kick never alters its response
        return


def publish_change(caller: Any, payload: Any) -> Any:
    body = validation.require_json_object(payload)
    validation.reject_unknown_keys(body, PUBLISH_FIELDS)
    validation.require_confirmed(body)
    repo = validation.require_clean_str(body, "repo", required=True)
    branch = validation.require_clean_str(body, "branch", required=True)
    sha_raw = validation.require_clean_str(body, "expected_head_sha", required=True)
    if not _validators.is_full_sha(sha_raw or ""):
        raise validation.unprocessable("expected_head_sha must be a full 40- or 64-character hex commit SHA.")
    sha = str(sha_raw).lower()
    title = validation.require_clean_str(body, "title", required=True, max_len=256)
    pr_body = validation.require_clean_str(body, "body", max_len=65536, multiline=True)
    base_branch = validation.require_clean_str(body, "base_branch")
    draft = validation.require_strict_bool(body, "draft", default=False)
    workstream = validation.validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    card_id = validation.require_clean_str(body, "card_id")

    entry = validation.registered_repo(str(repo))
    if not isinstance(entry, dict) or not entry.get("repo"):
        raise HTTPException(status_code=404, detail=validation.scrub_public(f"Repository {repo!r} is not registered."))
    full_repo, repo_slug = str(entry["repo"]), str(entry.get("slug") or "")
    _, status = _verify.local_verification_refusal(full_repo, str(branch), sha, None, workstream)
    refusal: Optional[str] = None
    if base_branch is not None and status.get("base_branch") and base_branch != status["base_branch"]:
        refusal = f"base_branch {base_branch!r} differs from the verified base {status.get('base_branch')!r}"
    elif status.get("verified") is not True:
        refusal = _verify.local_gate_refusal(full_repo, str(branch), sha, status.get("base_branch"), workstream, card_id)
        if refusal:
            refusal = f"Not locally verified at {sha[:12]}: {refusal}"
    verification = {k: status.get(k) for k in ("verified", "mode", "consensus", "reason", "panel_id", "base_branch")}
    if refusal is not None:
        publish = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator.decisions").deliver

        publish(dict(kind="publish", workstream=workstream or "", slug=repo_slug, surface="human", card_id=card_id or "",
                     initial=dict(repo=full_repo, branch=branch, base_branch=base_branch, expected_head_sha=sha,
                                  ok=False, pushed=False, created=False, published=False, draft=draft, head_sha=None,
                                  change_id=None, url=None, refused=True, error=refusal, check="local_verification",
                                  verification=verification)), caller)
        raise HTTPException(
            status_code=409,
            detail=validation.scrub_public({
                "ok": False, "published": False, "pushed": False, "created": False, "refused": True,
                "error": refusal, "verification": verification,
            }),
        )
    res = _repos.publish_pr(
        full_repo, str(branch), expected_head_sha=sha, title=str(title), body=pr_body,
        base_branch=base_branch or status.get("base_branch"), draft=bool(draft), remote="origin",
        workstream=workstream, card_id=card_id, actor="human", caller=caller,
    )
    public = validation.scrub_public({**res, "verification": verification})
    if res.get("ok") and res.get("published"):
        _kick_published_gate(entry, full_repo, repo_slug, res)
        return public
    raise HTTPException(status_code=409 if res.get("refused") else 502, detail=public)


LAND_FIELDS = (
    "repo", "change_id", "expected_head_sha", "method", "delete_branch", "allow_patch_continuity",
    "allow_stacked_merge", "fetch", "workstream", "card_id", "confirmed",
)


def _is_local(entry: dict[str, Any]) -> bool:
    try:
        return _repos_forge.repo_forge_id(entry) == "local"
    except ValueError as exc:
        raise validation.unprocessable(str(exc)) from None


def _require_change_id(body: dict[str, Any], entry: dict[str, Any]) -> Any:
    """A strict positive change number on a numbered forge, or a branch-name string on the local forge (the domain
    validates the branch); any other type is a ``422``."""
    if _is_local(entry):
        return validation.require_clean_str(body, "change_id", required=True)
    change_id = validation.require_strict_pos_int(body, "change_id")
    if change_id is None:
        raise validation.unprocessable("change_id is required.")
    return change_id


REFRESH_GATE_FIELDS = ("expected_head_sha", "workstream", "confirmed")


_CHANGE_NUMBER_RE = re.compile(r"[1-9][0-9]{0,9}")


def refresh_change_gate(slug: str, change_id: str, payload: Any) -> Any:
    body = validation.require_json_object(payload, optional=True)
    validation.reject_unknown_keys(body, REFRESH_GATE_FIELDS)
    validation.optional_confirmed(body)
    if not _CHANGE_NUMBER_RE.fullmatch(change_id):
        raise validation.unprocessable("change_id must be a positive integer change number.")
    expected = validation.require_clean_str(body, "expected_head_sha")
    if expected is not None and not _validators.is_full_sha(expected):
        raise validation.unprocessable("expected_head_sha must be a full 40- or 64-character hex commit SHA.")
    if "workstream" in body:
        validation.validate_workstream_slug(body["workstream"])
    entry = validation.registered_repo(slug)
    if not isinstance(entry, dict) or not entry.get("slug"):
        raise HTTPException(status_code=404, detail=validation.scrub_public(f"Repository not registered: {slug}"))
    _require_remote_forge(entry)
    ok, snapshot, error = _repos.refresh_change_gate(str(entry["slug"]), int(change_id), source="manual_refresh")
    head = (snapshot or {}).get("head_sha")
    matches = None if expected is None or head is None else head == expected.lower()
    if ok and snapshot is not None:
        return validation.scrub_public({"ok": True, "snapshot": snapshot, "head_sha_matches": matches})
    raise HTTPException(status_code=502, detail=validation.scrub_public({
        "ok": False, "error": error or "Merge Gate refresh failed", "snapshot": snapshot, "head_sha_matches": matches,
    }))


def _require_remote_forge(entry: dict[str, Any]) -> None:
    """``422`` unless ``entry`` is a GitHub / GitLab repository with a remote (local forge and local-only refused)."""
    try:
        forge = _repos_forge.repo_forge_id(entry)
    except ValueError as exc:
        raise validation.unprocessable(validation.scrub_public(str(exc))) from None
    if forge == "local" or _validators.is_local_only_entry(entry):
        raise validation.unprocessable(
            "Merge Gate refresh needs a GitHub or GitLab repository; local Changes have no remote CI.")


def land_change(caller: Any, payload: Any) -> Any:
    body = validation.require_json_object(payload)
    validation.reject_unknown_keys(body, LAND_FIELDS)
    validation.require_confirmed(body)
    repo = validation.require_clean_str(body, "repo", required=True)
    entry = validation.registered_repo(str(repo))
    if not isinstance(entry, dict) or not entry.get("slug"):
        raise HTTPException(status_code=404, detail=validation.scrub_public(f"Repository {repo!r} is not registered."))
    change_id = _require_change_id(body, entry)
    sha_raw = validation.require_clean_str(body, "expected_head_sha", required=True)
    if not _validators.is_full_sha(sha_raw or ""):
        raise validation.unprocessable("expected_head_sha must be a full 40- or 64-character hex commit SHA.")
    method = validation.require_clean_str(body, "method")
    if method is not None and method not in _vocabulary.LAND_METHODS:
        raise validation.unprocessable(f"method must be one of {', '.join(_vocabulary.LAND_METHODS)}.")
    flags = {k: bool(validation.require_strict_bool(body, k, default=d)) for k, d in (
        ("delete_branch", True), ("allow_patch_continuity", False), ("allow_stacked_merge", False), ("fetch", False))}
    workstream = validation.validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    card_id = validation.require_clean_str(body, "card_id")
    try:
        res = _repos.land_change(
            str(entry["slug"]), change_id, expected_head_sha=str(sha_raw).lower(), method=method,
            workstream=workstream, card_id=card_id, actor="human", caller=caller, **flags,
        )
    except ValueError as exc:
        raise validation.unprocessable(str(exc)) from None
    public = validation.scrub_public(res)
    if res.get("merged") or res.get("queued"):
        return public
    refused = res.get("refused") or res.get("local_only")
    raise HTTPException(status_code=409 if refused else 502, detail=public)
