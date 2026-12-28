"""Confirmation-gated Change and decision actions: human decisions, publish, Merge Gate refresh, land, countersign."""

from __future__ import annotations

import importlib
import re
import sqlite3
from typing import Any, Optional

from fastapi import HTTPException, Request, Response

from . import bootstrap, delivery_actions, validation

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_gate_refresh = importlib.import_module(f"{bootstrap.PKG_NAME}.repos.gate_refresh")
_design = importlib.import_module(f"{bootstrap.PKG_NAME}.metrics.design_decision")
_design_op = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator.design_decision")
_metrics = importlib.import_module(f"{bootstrap.PKG_NAME}.metrics")
_repos = importlib.import_module(f"{bootstrap.PKG_NAME}.repos")
_repos_forge = importlib.import_module(f"{bootstrap.PKG_NAME}.repos.forge")
_trail = importlib.import_module(f"{bootstrap.PKG_NAME}.trail")
_validators = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.validators")
_vocabulary = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.vocabulary")


HUMAN_DECISION_FIELDS = (
    "decision", "phase", "why", "confirmed", "workstream", "repo", "card_id", "result", "supersedes_id", "evidence",
    "idempotency_key",
)


def _record_human_decision(decision: str, kwargs: dict[str, Any]) -> tuple[dict[str, Any], bool, Optional[bool]]:
    """A Design decision on an actual Design Card of its Workstream (`design_choice`) is recorded once and may wake;
    any other decision is a generic append with ``notified`` ``None``."""
    choice = _design_op.design_choice(decision, phase=kwargs["phase"], workstream=kwargs["workstream"],
                                      card_id=kwargs["card_id"], supersedes_id=kwargs["supersedes_id"])
    if choice is None:
        row, replayed = _trail.log_decision_idempotent(decision, **kwargs)
        return row, replayed, None
    return _design_op.record_owner_design_decision(decision, choice, **kwargs)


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
        row, replayed, notified = _record_human_decision(str(decision), kwargs)
    except (_trail.IdempotencyConflictError, _design.DesignDecisionConflict) as exc:
        raise HTTPException(status_code=409, detail=validation.scrub_public(str(exc))) from exc
    except _design.DesignCardFactsUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except _trail.DecisionNotFoundError as exc:
        raise HTTPException(status_code=404, detail="supersedes_id does not reference an existing decision.") from exc
    except ValueError as exc:
        raise validation.unprocessable(validation.scrub_public(str(exc))) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="trail.db unavailable: the decision was not recorded.") from exc
    out: dict[str, Any] = {"ok": True, "decision": validation.scrub_public(row)}
    if notified is not None:  # a Design decision: whether this request asked the Workstream's session to continue
        out |= {"notified": notified, "message": DESIGN_REPLAYED if replayed else DESIGN_WOKEN if notified
                else DESIGN_NOT_WOKEN}
    if not replayed:
        return out
    response.status_code = 200
    return {**out, "replayed": True}


DESIGN_WOKEN = "Decision recorded. The Workstream's chat was asked to continue with it."
DESIGN_NOT_WOKEN = ("Decision recorded, but Factonio could not reach the Workstream's chat: continue in that "
                    "Workstream's chat so it acts on this decision.")
DESIGN_REPLAYED = ("This Design decision was already recorded; no new wake was sent. If the Workstream has not "
                   "continued, continue in its chat.")


PUBLISH_FIELDS = (
    "repo", "branch", "expected_head_sha", "title", "body", "base_branch", "draft", "workstream", "card_id", "confirmed",
    "target", "target_repo", "binding_revision", "from_integration",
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


def publish_change(payload: Any) -> Any:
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
    if delivery_actions.names_target(body):
        call = {"repo": repo, "branch": branch, "expected_head_sha": sha, "title": title, "draft": bool(draft),
                **({} if pr_body is None else {"body": pr_body})}
        return delivery_actions.deliver(entry, "publish", body, call, card_id)
    full_repo, repo_slug = str(entry["repo"]), str(entry.get("slug") or "")
    status = _metrics.local_branch_verification_status(
        validation.kanban_db(), repo=full_repo, branch=str(branch), head_sha=sha, workstream=workstream
    )
    refusal: Optional[str] = None
    if status.get("verified") is not True:
        refusal = f"Not locally verified at {sha}: {status.get('reason')}"
    elif base_branch is not None and base_branch != status.get("base_branch"):
        refusal = f"base_branch {base_branch!r} differs from the verified base {status.get('base_branch')!r}"
    verification = {k: status.get(k) for k in ("verified", "mode", "consensus", "reason", "panel_id", "base_branch")}
    if refusal is not None:
        _trail.record_transition(
            "publish_change",
            workstream=workstream or "",
            repo_slug=repo_slug,
            phase="publish",
            card_id=card_id or "",
            actor="human",
            why=refusal[:500],
            evidence={
                "repo": full_repo, "branch": branch, "base_branch": base_branch, "head_sha": None,
                "expected_head_sha": sha, "change_id": None, "url": None, "draft": draft,
                "gate": {"check": "local_verification", "pushed": False, "created": False, "published": False},
                "verification": verification,
            },
            result="refused",
        )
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
        workstream=workstream, card_id=card_id, actor="human",
    )
    public = validation.scrub_public({**res, "verification": verification})
    if res.get("ok") and res.get("published"):
        _kick_published_gate(entry, full_repo, repo_slug, res)
        return public
    raise HTTPException(status_code=409 if res.get("refused") else 502, detail=public)


LAND_FIELDS = (
    "repo", "change_id", "expected_head_sha", "method", "delete_branch", "allow_patch_continuity",
    "allow_stacked_merge", "fetch", "workstream", "card_id", "confirmed", *delivery_actions.SCOPE_FIELDS,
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


REFRESH_GATE_FIELDS = ("expected_head_sha", "workstream", "confirmed", *delivery_actions.SCOPE_FIELDS)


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
    scoped = any(name in body for name in delivery_actions.SCOPE_FIELDS)
    fork = delivery_actions.refresh_scope(entry, body, int(change_id)) if scoped else None
    result = _repos.refresh_change_gate(str(entry["slug"]), int(change_id), source="manual_refresh",
                                        **({} if fork is None else {"target_repo": fork}))
    ok, snapshot, error = result
    head = (snapshot or {}).get("head_sha")
    matches = None if expected is None or head is None else head == expected.lower()
    if ok and snapshot is not None:
        return validation.scrub_public({"ok": True, "snapshot": snapshot, "head_sha_matches": matches})
    unsaved = scoped and isinstance(result, _gate_refresh.UnsavedRefresh)  # an unscoped request keeps its one status
    raise HTTPException(status_code=503 if unsaved else 502, detail=validation.scrub_public({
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


def land_change(payload: Any) -> Any:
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
    if any(name in body for name in delivery_actions.SCOPE_FIELDS):
        call = {"repo": repo, "change_id": change_id, "expected_head_sha": str(sha_raw).lower(), "method": method, **flags}
        return delivery_actions.deliver(entry, "land", body, call, card_id)
    try:
        res = _repos.land_change(
            str(entry["slug"]), change_id, expected_head_sha=str(sha_raw).lower(), method=method,
            workstream=workstream, card_id=card_id, actor="human", **flags,
        )
    except ValueError as exc:
        raise validation.unprocessable(str(exc)) from None
    public = validation.scrub_public(res)
    if res.get("merged") or res.get("queued"):
        return public
    refused = res.get("refused") or res.get("local_only")
    raise HTTPException(status_code=409 if refused else 502, detail=public)


COUNTERSIGN_FIELDS = (
    "repo", "change_id", "expected_head_sha", "verify_card_ids", "panel_id", "why", "confirmed", "workstream", "revoke",
    "idempotency_key", "specialist_reviewer_ids", "policy_revision", "base_branch", "specialist_generation",
)
_SPECIALIST_FIELDS = ("specialist_reviewer_ids", "policy_revision", "base_branch", "specialist_generation")


def _specialist_change_id(body: dict[str, Any], entry: dict[str, Any]) -> Any:
    """A specialist countersign or revocation target. On the local forge every Change is a branch, so this is
    `_require_change_id` (a digit-only branch included). On a numbered forge a JSON integer is a Change and a string
    a branch, never digits only, so the two never alias; the domain validates both."""
    if _is_local(entry) or not isinstance(body.get("change_id"), str):
        return _require_change_id(body, entry)
    branch = validation.require_clean_str(body, "change_id", required=True)
    if str(branch).isdigit():
        raise validation.unprocessable("change_id: a Change number must be a JSON integer; a string names a branch.")
    return branch


def _specialist_call(body: dict[str, Any], entry: dict[str, Any], key: Optional[str]) -> dict[str, Any]:
    why = validation.require_clean_str(body, "why", required=True, max_len=4000, multiline=True)
    if any(k in body for k in ("verify_card_ids", "panel_id", "workstream")):
        raise validation.unprocessable("specialist_reviewer_ids excludes verify_card_ids, panel_id and workstream: a "
                                       "specialist countersign never covers a built-in check.")
    sha = validation.require_clean_str(body, "expected_head_sha", required=True)
    base = validation.require_clean_str(body, "base_branch") if "base_branch" in body else None
    return _repos.countersign_specialists(
        str(entry["slug"]), _specialist_change_id(body, entry), expected_head_sha=sha,
        specialist_reviewer_ids=body.get("specialist_reviewer_ids"), policy_revision=body.get("policy_revision"),
        base_branch=base, specialist_generation=body.get("specialist_generation"), why=why, actor="human",
        idempotency_key=key,
    )


def _countersign_call(body: dict[str, Any], entry: dict[str, Any], key: Optional[str]) -> dict[str, Any]:
    """The domain call for a validated body (``revoke`` excludes the failing-set and head fields; the specialist
    fields exclude the built-in ones)."""
    if "revoke" not in body and any(k in body for k in _SPECIALIST_FIELDS):
        return _specialist_call(body, entry, key)
    change_id = _specialist_change_id(body, entry) if "revoke" in body else _require_change_id(body, entry)
    why = validation.require_clean_str(body, "why", required=True, max_len=4000, multiline=True)
    if "revoke" in body:
        if any(k in body for k in ("verify_card_ids", "panel_id", "expected_head_sha", *_SPECIALIST_FIELDS)):
            raise validation.unprocessable("revoke excludes verify_card_ids, panel_id, expected_head_sha and the "
                                           "specialist fields.")
        revoke = validation.require_clean_str(body, "revoke", required=True)
        return _repos.revoke_countersign(str(entry["slug"]), change_id, revoke, why=why, actor="human",
                                                     idempotency_key=key)
    sha = validation.require_clean_str(body, "expected_head_sha", required=True)
    if "panel_id" in body and body["panel_id"] is not None:
        validation.require_clean_str(body, "panel_id")
    workstream = validation.validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    return _repos.countersign_change(
        str(entry["slug"]), change_id, expected_head_sha=sha, verify_card_ids=body.get("verify_card_ids", []),
        panel_id=body.get("panel_id"), why=why, actor="human", workstream=workstream, idempotency_key=key,
    )


def countersign(request: Request, response: Response, payload: Any) -> Any:
    if _config.in_worker_context():
        raise validation.forbidden(_repos.COUNTERSIGN_OWNER_ONLY_ERROR)
    body = validation.require_json_object(payload)
    if "actor" in body:
        raise validation.unprocessable("actor is set by the server (always 'human') and must not be supplied.")
    validation.reject_unknown_keys(body, COUNTERSIGN_FIELDS)
    validation.require_confirmed(body)
    key = validation.human_decision_idempotency_key(request, body)
    repo = validation.require_clean_str(body, "repo", required=True)
    entry = validation.registered_repo(str(repo))
    if not isinstance(entry, dict) or not entry.get("slug"):
        raise HTTPException(status_code=404, detail=validation.scrub_public(f"Repository {repo!r} is not registered."))
    try:
        res = _countersign_call(body, entry, key)
    except _repos.CountersignOwnerOnlyError as exc:
        raise validation.forbidden(validation.scrub_public(str(exc))) from exc
    except _repos.CountersignConflictError as exc:
        message = str(exc) if str(exc).strip() else "The countersign conflicts with the Change's live state."
        raise HTTPException(status_code=409, detail=validation.scrub_public(
            {"ok": False, "error": str(exc), "code": "conflict", "message": message, "expected": exc.expected})) from exc
    except _repos.CountersignForgeError as exc:
        raise HTTPException(status_code=502, detail=validation.scrub_public(str(exc))) from exc
    except _repos.CountersignUnavailableError as exc:
        raise HTTPException(status_code=503, detail=validation.scrub_public(str(exc))) from exc
    except ValueError as exc:
        raise validation.unprocessable(validation.scrub_public(str(exc))) from exc
    if res.get("replayed") or res.get("already_countersigned"):
        response.status_code = 200
    return validation.scrub_public(
        {k: validation.scrub_host_paths(v) if k in ("countersign", "revoked") else v for k, v in res.items()})
