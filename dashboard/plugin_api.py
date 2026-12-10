"""Factonio dashboard API routes mounted at `/api/plugins/factonio/`."""

from __future__ import annotations

import codecs
import contextlib
import hashlib
import importlib
import importlib.util
import json
import os
import re
import sqlite3
import stat
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
_SRC_PKG_ROOT = _PLUGIN_ROOT / "src" / "factonio"
_CANONICAL_PKG = "factonio"


def _is_plugin_root_package(mod: Any) -> bool:
    """True when ``mod`` is a package whose ``__path__`` (or ``__file__``) is this checkout's `src/factonio/`."""
    paths = list(getattr(mod, "__path__", None) or [])
    if not paths and getattr(mod, "__file__", None):
        paths = [str(Path(mod.__file__).parent)]
    for entry in paths:
        try:
            if Path(entry).resolve() == _SRC_PKG_ROOT:
                return True
        except (OSError, RuntimeError, TypeError, ValueError):
            continue
    return False


def _bind_package(name: str) -> None:
    """Import ``_SRC_PKG_ROOT`` as package ``name`` (``register()`` is never called)."""
    spec = importlib.util.spec_from_file_location(
        name, _SRC_PKG_ROOT / "__init__.py", submodule_search_locations=[str(_SRC_PKG_ROOT)]
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load Factonio package {name!r} from {_SRC_PKG_ROOT / '__init__.py'}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
            sys.modules.pop(key, None)
        raise


def _resolve_package_name() -> str:
    """One package identity per checkout, so `config` / `trail` locks are never split across copies.

    Reuse ``factonio`` when it is this checkout, else any already-loaded package of this checkout
    (Hermes loads it as ``hermes_plugins.<slug>.src.factonio``); bind ``factonio`` when it is free; only when a
    *different* checkout owns ``factonio`` fall back to a deterministic path-keyed name.
    """
    canonical = sys.modules.get(_CANONICAL_PKG)
    if canonical is not None and _is_plugin_root_package(canonical):
        return _CANONICAL_PKG
    loaded = [k for k, m in list(sys.modules.items()) if m is not None and getattr(m, "__path__", None)]
    for name in sorted(loaded, key=lambda k: (k.startswith("_"), k)):
        if _is_plugin_root_package(sys.modules[name]):
            return name
    if canonical is None:
        _bind_package(_CANONICAL_PKG)
        return _CANONICAL_PKG
    name = "factonio_checkout_" + hashlib.sha256(str(_PLUGIN_ROOT).encode("utf-8")).hexdigest()[:16]
    if name not in sys.modules:
        _bind_package(name)
    return name


_SCHEMAS_PATH = Path(__file__).with_name("schemas.py").resolve()


def _same_file(file: Any, target: Path) -> bool:
    try:
        return isinstance(file, str) and Path(file).name == target.name and Path(file).resolve() == target
    except (OSError, RuntimeError, ValueError):
        return False


def _load_schemas() -> Any:
    """`dashboard/schemas.py` by file path: reuse a module already loaded from it, else load it once.

    Path-based so it works however this API module was imported (`dashboard.plugin_api`, a file spec, or Hermes).
    """
    for mod in list(sys.modules.values()):
        if mod is not None and _same_file(getattr(mod, "__file__", None), _SCHEMAS_PATH):
            return mod
    name = "factonio_dashboard_schemas_" + hashlib.sha256(str(_SCHEMAS_PATH).encode("utf-8")).hexdigest()[:16]
    spec = importlib.util.spec_from_file_location(name, _SCHEMAS_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load dashboard schemas from {_SCHEMAS_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


_PKG_NAME = _resolve_package_name()
_schemas = _load_schemas()
_arena = importlib.import_module(f"{_PKG_NAME}.arena.arena")
_config = importlib.import_module(f"{_PKG_NAME}.config.config")
_harness = importlib.import_module(f"{_PKG_NAME}.harness")
_metrics = importlib.import_module(f"{_PKG_NAME}.metrics")
_orchestrator = importlib.import_module(f"{_PKG_NAME}.orchestrator")
_profile_setup = importlib.import_module(f"{_PKG_NAME}.setup.profile_setup")
_projection_events = importlib.import_module(f"{_PKG_NAME}.projections.events")
_projection_inbox = importlib.import_module(f"{_PKG_NAME}.projections.inbox")
_projection_ledger = importlib.import_module(f"{_PKG_NAME}.projections.ledger")
_projection_repos = importlib.import_module(f"{_PKG_NAME}.projections.repos")
_projection_insights = importlib.import_module(f"{_PKG_NAME}.projections.insights")
_projection_taxonomy = importlib.import_module(f"{_PKG_NAME}.projections.taxonomy")
_projection_watermark = importlib.import_module(f"{_PKG_NAME}.projections.watermark")
_projection_workstreams = importlib.import_module(f"{_PKG_NAME}.projections.workstreams")
_registries = importlib.import_module(f"{_PKG_NAME}.foundation.registries")
_repos = importlib.import_module(f"{_PKG_NAME}.repos")
_repos_forge = importlib.import_module(f"{_PKG_NAME}.repos.forge")
_store_kanban = importlib.import_module(f"{_PKG_NAME}.foundation.store_kanban")
_summaries = importlib.import_module(f"{_PKG_NAME}.summaries")
_trail = importlib.import_module(f"{_PKG_NAME}.trail")
_validators = importlib.import_module(f"{_PKG_NAME}.foundation.validators")
_vocabulary = importlib.import_module(f"{_PKG_NAME}.foundation.vocabulary")

router = APIRouter()
Range = Literal["1d", "3d", "7d", "30d", "90d", "all"]


def _kanban_db() -> Path:
    return _store_kanban.resolve_kanban_db_path()


# --- small fail-closed request validators (never coerce bools/ints/nulls/objects to strings) -----

_MULTILINE_OK = frozenset("\n\r\t")


def _unprocessable(detail: Any) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def _forbidden(detail: Any) -> HTTPException:
    return HTTPException(status_code=403, detail=detail)


def _require_json_object(payload: Any, *, optional: bool = False) -> dict[str, Any]:
    """The request body must be a JSON object (an omitted body is ``{}`` only when ``optional``)."""
    if payload is None and optional:
        return {}
    if not isinstance(payload, dict):
        raise _unprocessable("Request body must be a JSON object.")
    return payload


def _reject_retired_tenant(tenant: Optional[str]) -> None:
    """Fail closed (422) on the retired ``?tenant=`` query parameter instead of silently ignoring it."""
    if tenant is not None:
        raise _unprocessable("Query parameter 'tenant' is no longer accepted: pass 'workstream'.")


def _reject_unknown_keys(payload: dict[str, Any], allowed: tuple[str, ...]) -> None:
    unknown = sorted(str(k) for k in payload if k not in allowed)
    if unknown:
        raise _unprocessable(f"Unknown field(s): {', '.join(unknown)}. Allowed fields: {', '.join(allowed)}")


def _optional_confirmed(payload: dict[str, Any]) -> None:
    """A ``confirmed`` key (what the generic `ActionV2` executor always sends) may only be the JSON boolean true."""
    if "confirmed" in payload and payload["confirmed"] is not True:
        raise _unprocessable("confirmed, when sent, must be the JSON boolean true.")


def _require_clean_str(
    payload: dict[str, Any],
    key: str,
    *,
    required: bool = False,
    max_len: int = 200,
    multiline: bool = False,
) -> Optional[str]:
    """A present field must be a real ``str``: UTF-8 encodable, no NUL/control characters, non-blank.

    ``multiline`` fields may also carry newlines and tabs. Absent optional fields are ``None``; an
    explicit JSON ``null`` is rejected like any other non-string.
    """
    if key not in payload:
        if required:
            raise _unprocessable(f"{key} is required.")
        return None
    value = payload[key]
    if not isinstance(value, str):
        raise _unprocessable(f"{key} must be a string; got {type(value).__name__}.")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise _unprocessable(f"{key} is not valid UTF-8.") from None
    if any((ord(ch) < 32 or 0x7F <= ord(ch) < 0xA0) and not (multiline and ch in _MULTILINE_OK) for ch in value):
        raise _unprocessable(f"{key} must not contain NUL or control characters.")
    if not value.strip():
        raise _unprocessable(f"{key} must be a non-empty string.")
    if len(value) > max_len:
        raise _unprocessable(f"{key} must be at most {max_len} characters.")
    return value


def _require_strict_bool(payload: dict[str, Any], key: str, *, default: Optional[bool] = None) -> Optional[bool]:
    if key not in payload:
        return default
    value = payload[key]
    if not isinstance(value, bool):
        raise _unprocessable(f"{key} must be a JSON boolean; got {type(value).__name__}.")
    return value


def _require_strict_pos_int(payload: dict[str, Any], key: str) -> Optional[int]:
    if key not in payload:
        return None
    value = payload[key]
    if type(value) is not int or value <= 0:
        raise _unprocessable(f"{key} must be a positive JSON integer; got {value!r}.")
    return value


def _validate_workstream_slug(value: Any, field: str = "workstream") -> str:
    """A workstream usable as one path component: no separators, ``..``, controls or holdout."""
    try:
        return _validators.validate_workstream_slug(value, field)
    except ValueError as exc:
        raise _unprocessable(str(exc)) from None


def _require_confirmed(payload: dict[str, Any]) -> None:
    if payload.get("confirmed") is not True:
        raise _unprocessable("confirmed must be the JSON boolean true for this action.")


_REGISTRY_UNAVAILABLE = "repository registry (repos.json) is unreadable or corrupt"


def _registered_repos() -> dict[str, dict[str, Any]]:
    """`config.list_repos`, or HTTP 503 when ``repos.json`` is corrupt (never shown as an empty registry)."""
    try:
        return _config.list_repos()
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=_REGISTRY_UNAVAILABLE) from exc


def _registered_repo(slug: str) -> Optional[dict[str, Any]]:
    """`config.get_repo`, or HTTP 503 when ``repos.json`` is corrupt (never a 500 or a false 404)."""
    try:
        return _config.get_repo(slug)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=_REGISTRY_UNAVAILABLE) from exc


# Capability manifest advertised by `GET /status`: capability -> (METHOD, route path). Clients gate features on these
# identifiers (an open enum) instead of probing routes; append new ones, never rename one a client may use.
_CAPABILITY_ROUTES: dict[str, tuple[str, str]] = {
    "arena_evaluate": ("POST", "/arenas/evaluate"),
    "countersign": ("POST", "/countersign"),
    "harness_approve": ("POST", "/repos/{slug}/harness/approve"),
    "harness_audit": ("POST", "/repos/{slug}/harness/audit"),
    "land_change": ("POST", "/land-change"),
    "metrics_history": ("GET", "/metrics/history"),
    "panel_evaluate": ("POST", "/panels/evaluate"),
    "publish_change": ("POST", "/publish-change"),
    "record_decision": ("POST", "/trail/decisions"),
    "refresh_gate": ("POST", "/changes/{slug}/{change_id}/refresh-gate"),
    "repo_settings": ("PATCH", "/repos/{slug}"),
    "trail_audit": ("GET", "/trail/audit"),
    "workstream_archive": ("POST", "/workstreams/{workstream}/archive"),
    "workstream_report": ("GET", "/workstreams/{workstream}/report"),
    "v2_events": ("GET", "/v2/events"),
    "v2_inbox": ("GET", "/v2/inbox"),
    "v2_insights": ("GET", "/v2/insights"),
    "v2_meta_taxonomy": ("GET", "/v2/meta/taxonomy"),
    "v2_policy": ("GET", "/v2/policy"),
    "v2_refresh": ("POST", "/v2/refresh"),
    "v2_repos": ("GET", "/v2/repos"),
    "v2_trail": ("GET", "/v2/trail"),
    "v2_trail_decisions": ("POST", "/v2/trail/decisions"),
    "v2_workstreams": ("GET", "/v2/workstreams"),
}


@router.get("/status")
def status(profile: Optional[str] = Query(None)):
    """High-level status pill and readiness summary, validated through `schemas.StatusResponse`."""
    repos = _registered_repos()
    counts = _metrics.status_counts(_kanban_db(), repos=repos)
    models = _config.resolve_all_phase_models()
    warning = _config.check_cross_model_warning()
    payload = {
        "ok": True,
        "repos_count": len(repos),
        "counts": counts,
        "models": models,
        "cross_model_warning": warning,
        "api_version": _schemas.API_VERSION,
        "capabilities": sorted(_CAPABILITY_ROUTES),
        "attention": _status_attention(),
    }
    return _schemas.StatusResponse.model_validate(payload).model_dump(mode="json")


def _status_attention() -> Optional[dict[str, Any]]:
    """The `GET /v2/inbox?scope=global` ``summary`` (same memoized snapshot, validated and scrubbed the same way), or
    ``None`` while a store it reads is unreadable: ``/status`` itself stays up, and never reports a false zero."""
    try:
        summary = _load_inbox(None)["summary"]
    except _projection_watermark.StoreUnavailableError:
        return None
    return _v2_public(_schemas.AttentionSummaryV2, summary)


def _safe_effective(
    resolve_default: Callable[[], str], resolve: Callable[..., str], info: Optional[dict[str, Any]],
) -> Optional[str]:
    """Effective value via a strict resolver pair, or None when a stored value or config.yaml is invalid."""
    try:
        return resolve_default() if info is None else resolve(repo=info)
    except ValueError:
        return None


def _safe_publish_policy(info: Optional[dict[str, Any]] = None) -> Optional[str]:
    """Effective publish policy, or None when a stored value is invalid.

    Never falls back to ``"auto"`` on bad config: ``None`` tells the UI the value is unknown
    instead of implying Factonio may publish on its own.
    """
    return _safe_effective(_config.resolve_default_publish_policy, _config.resolve_publish_policy, info)


def _safe_overlap_rebase_policy(info: Optional[dict[str, Any]] = None) -> Optional[str]:
    """Effective Merge Gate ``overlap_rebase_policy``, or None when a stored value or config.yaml is invalid.

    Never falls back to ``"conflicts_only"`` (or any value) on bad config: ``None`` marks it unknown.
    """
    return _safe_effective(_config.resolve_default_overlap_rebase_policy, _config.resolve_overlap_rebase_policy, info)


def _safe_gate_verify_on_ci(info: Optional[dict[str, Any]] = None) -> Optional[str]:
    """Effective CI pre-gate policy, or None when a stored value is invalid (fail closed, never ``auto``)."""
    return _safe_effective(_config.resolve_default_gate_verify_on_ci, _config.resolve_gate_verify_on_ci, info)


def _safe_merge_method(info: Optional[dict[str, Any]] = None) -> Optional[str]:
    """Effective Merge Gate ``merge_method``, or None when a stored value or config.yaml is invalid (never guessed)."""
    return _safe_effective(_config.resolve_default_merge_method, _config.resolve_merge_method, info)


def _explicit_merge_method(info: dict[str, Any]) -> Optional[str]:
    value = info.get("merge_method")
    return value if isinstance(value, str) and value in _vocabulary.MERGE_METHODS else None


def _explicit_overlap_rebase_policy(info: dict[str, Any]) -> Optional[str]:
    value = info.get("overlap_rebase_policy")
    return value if isinstance(value, str) and value else None


def _safe_generated_rebuild_command(info: dict[str, Any]) -> Optional[list[str]]:
    """The repo's operator rebuild argv, or None when unset or invalid (never runnable when invalid)."""
    try:
        return _config.resolve_generated_rebuild_command(info)
    except ValueError:
        return None


def _explicit_gate_verify_on_ci(info: dict[str, Any]) -> Optional[str]:
    value = info.get("gate_verify_on_ci")
    return value if isinstance(value, str) and value in _vocabulary.GATE_VERIFY_ON_CI_POLICIES else None


def _repo_defaults(settings: dict[str, Any]) -> dict[str, Any]:
    return {
        "merge_policy": settings.get("default_merge_policy") or "ask",
        "merge_method": _safe_merge_method(),
        "publish_policy": _safe_publish_policy(),
        "max_retries": _config.resolve_default_max_retries(),
        "design_provider": settings.get("design_provider") or "hermes",
        "design_approval": settings.get("design_approval") or "ask",
        "default_rigor": settings.get("default_rigor") or "standard",
        "overlap_rebase_policy": _safe_overlap_rebase_policy(),
        "gate_verify_on_ci": _safe_gate_verify_on_ci(),
    }


def _safe_rigor(repo_slug: Optional[str] = None) -> Optional[str]:
    """Effective rigor, or None when a stored value is invalid (surfaced instead of raising a 500)."""
    try:
        return _config.resolve_rigor(repo_slug=repo_slug)
    except ValueError:
        return None


def _safe_forge(info: dict[str, Any]) -> Optional[str]:
    """The entry's forge id (legacy entries resolve to ``local`` / ``github``); ``None`` when the stored one is invalid."""
    try:
        return str(_registries.resolve_repo_forge_id(info))
    except ValueError:
        return None


def _serialize_repo(slug: str, info: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """Serialize one registered repository with explicit and effective settings."""
    defaults = _repo_defaults(settings)
    explicit_provider = info.get("design_provider") or None
    explicit_approval = info.get("design_approval") or None
    try:
        design = _config.resolve_design_provider(repo_slug=slug)
        effective_provider = design.get("configured")
        effective_approval = design.get("approval")
        resolved_provider = design.get("effective")
    except ValueError:
        effective_provider = explicit_provider or defaults["design_provider"]
        effective_approval = explicit_approval or defaults["design_approval"]
        resolved_provider = None
    return {
        "slug": slug,
        "repo": info.get("repo"),
        "forge": _safe_forge(info),
        "host": info.get("host") if isinstance(info.get("host"), str) else None,
        "url": info.get("url"),
        "path": info.get("path"),
        "default_branch": info.get("default_branch", "main"),
        "merge_policy": info.get("merge_policy", defaults["merge_policy"]),
        "merge_method": _explicit_merge_method(info),
        "effective_merge_method": _safe_merge_method({**info, "slug": slug}),
        "publish_policy": _safe_publish_policy(info),
        "max_retries": _config.resolve_repo_max_retries(info, default_max=defaults["max_retries"]),
        "design_provider": explicit_provider,
        "design_approval": explicit_approval,
        "effective_design_provider": effective_provider,
        "effective_design_approval": effective_approval,
        "resolved_design_provider": resolved_provider,
        "default_rigor": info.get("default_rigor") or None,
        "effective_default_rigor": _safe_rigor(slug),
        "overlap_rebase_policy": _explicit_overlap_rebase_policy(info),
        "effective_overlap_rebase_policy": _safe_overlap_rebase_policy({**info, "slug": slug}),
        "gate_verify_on_ci": _explicit_gate_verify_on_ci(info),
        "effective_gate_verify_on_ci": _safe_gate_verify_on_ci(info),
        "generated_rebuild_command": _safe_generated_rebuild_command(info),
        **_validators.effective_opt_ins(info),
        "has_required_checks": bool(info.get("has_required_checks")),
        "models": _config.resolve_all_phase_models(repo_slug=slug),
        "harness": _harness.summarize_harness_readonly(info.get("path")),
    }


@router.get("/repos")
def repos(profile: Optional[str] = Query(None)):
    """Registered repositories with explicit/effective settings plus global defaults."""
    settings = _config.load_settings(use_root=True)
    items = []
    for slug, info in sorted(_registered_repos().items()):
        if not isinstance(info, dict):
            continue
        items.append(_serialize_repo(slug, info, settings))
    return {"repos": items, "defaults": _repo_defaults(settings)}


@router.get("/repos/{slug}")
def repo_detail(slug: str, profile: Optional[str] = Query(None)):
    """One registered repository with explicit/effective settings (same shape as a `GET /repos` item)."""
    entry = _registered_repo(slug)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Repository not registered: {slug}")
    settings = _config.load_settings(use_root=True)
    return {"ok": True, "repo": _serialize_repo(str(entry["slug"]), entry, settings)}


@router.patch("/repos/{slug}")
def patch_repo(
    slug: str,
    payload: Any = Body(...),
    profile: Optional[str] = Query(None),
):
    """Update editable parameters of a registered repository (explicit human confirmation, actor human)."""
    body = _require_json_object(payload)
    unknown = sorted(str(k) for k in body if k != "confirmed" and k not in _repos.EDITABLE_REPO_FIELDS)
    if unknown:
        raise _unprocessable(
            f"Unknown or immutable field(s): {', '.join(unknown)}. "
            f"Editable fields: {', '.join(_repos.EDITABLE_REPO_FIELDS)}"
        )
    _require_confirmed(body)
    fields = {k: v for k, v in body.items() if k != "confirmed"}
    if not fields:
        raise _unprocessable("At least one editable field must be provided: " + ", ".join(_repos.EDITABLE_REPO_FIELDS))
    try:
        res = _repos.update_repo(slug, actor="human", **fields)
    except _repos.RepoNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    entry = res["repo"]
    settings = _config.load_settings(use_root=True)
    return {"ok": True, "repo": _serialize_repo(str(entry["slug"]), entry, settings)}


@router.get("/models")
def models(repo: Optional[str] = Query(None), profile: Optional[str] = Query(None)):
    """Resolved per-phase provider and model matrix (HTTP 503 when ``repo`` is given and repos.json is corrupt)."""
    if repo is not None:
        _registered_repo(repo)
    return {
        "models": _config.resolve_all_phase_models(repo_slug=repo),
        "cross_model_warning": _config.check_cross_model_warning(repo_slug=repo),
        "verify_panel": _config.resolve_verify_panel(repo_slug=repo),
        "default_rigor": _safe_rigor(repo),
    }


@router.get("/metrics")
def metrics(
    range: Range = Query("30d"),
    workstream: Optional[str] = Query(None),
    profile: Optional[str] = Query(None),
    tenant: Optional[str] = Query(None, include_in_schema=False),
):
    """Phase durations, Code Check vs Behavior Check pass rates, rework, and escape rate."""
    _reject_retired_tenant(tenant)
    try:
        return _metrics.compute_metrics(_kanban_db(), range_key=range, workstream=workstream)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/metrics/history")
def metrics_history(
    repo: Optional[str] = Query(None),
    workstream: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    since: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=1000),
    profile: Optional[str] = Query(None),
    tenant: Optional[str] = Query(None, include_in_schema=False),
):
    """Long-term `trail.db` metric snapshots, oldest -> newest: `{snapshots, summary, filters}`."""
    _reject_retired_tenant(tenant)
    try:
        return _trail.metrics_history_payload(workstream=workstream, repo=repo, source=source, since=since, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="trail.db metric history unavailable") from exc


@router.get("/cards")
def cards(
    session_id: Optional[str] = Query(None),
    workstream: Optional[str] = Query(None),
    limit: Optional[int] = Query(None, ge=1, le=2000),
    ungrouped: bool = Query(False),
    profile: Optional[str] = Query(None),
    tenant: Optional[str] = Query(None, include_in_schema=False),
):
    """Kanban cards for the focused chat session or workstream.

    A ``workstream`` (and / or ``session_id``) scope returns every live card of its workstreams unless ``limit`` is
    given; ``ungrouped=true`` with a ``session_id`` returns that session's workstream-less cards. Only the unscoped
    view keeps the newest 100 by default.

    ``workstreams[workstream].mechanical_verifications`` (read-only Mechanical Verification summaries: completed receipts with
    timings, merged with active live Mechanical Verification progress), ``workstreams[workstream].governing_trail``
    (unwindowed panel / design / merged-PR `trail.db` rows, projected to an allowlisted public shape; ``null`` when
    unreadable) and ``workstreams[workstream].change_gates`` (stored remote Merge Gate snapshots) are re-scrubbed here, and the opt-in `summaries.db` fields
    are re-checked against the barrier (tainted values are dropped); the whole payload then goes through the public
    serializer. Due `pending` summaries kick the background drainer without blocking; nothing is ever enqueued here.
    An explicit ``workstream`` fetch (an expanded workstream) also kicks the bounded background Merge Gate refresher for
    its open, unmerged remote Changes whose snapshot is missing or stale; the response never waits on the forge.
    """
    _reject_retired_tenant(tenant)
    gate_targets: dict[str, list[dict[str, Any]]] = {}
    result = _metrics.thread_cards(
        _kanban_db(), session_id=session_id, workstream=workstream, limit=limit, ungrouped=ungrouped,
        gate_targets=gate_targets,
    )
    for entry in (result.get("workstreams") or {}).values():
        for key in ("mechanical_verifications", "governing_trail", "change_gates"):
            if isinstance(entry, dict) and key in entry:
                entry[key] = _scrub_public(entry[key])
        if isinstance(entry, dict):
            _recheck_workstream_summaries(entry)
    entries: dict[str, Any] = {}
    for card in result.get("cards") or []:
        _recheck_card_summaries(card)
        _apply_forge_change(card, entries)
    if isinstance(workstream, str) and workstream.strip():
        _kick_gate_refresh(result, workstream, gate_targets.get(workstream) or [])
    _kick_summary_drainer()
    return _scrub_public(result)


def _kick_gate_refresh(result: dict[str, Any], workstream: str, targets: list[dict[str, Any]]) -> None:
    """Non-blocking TTL refresh of the expanded ``workstream``'s open, unmerged remote Changes (only from an explicit
    `GET /cards?workstream=` fetch, never from `GET /workstreams`); ``targets`` span the complete workstream (the
    `change_gates` scope), never just the card page. Never raises."""
    entry = (result.get("workstreams") or {}).get(workstream)
    if isinstance(entry, dict):
        _repos.kick_gate_refresh_if_due(_metrics.open_gate_targets(entry, targets))


def _apply_forge_change(card: dict[str, Any], entries: dict[str, Any]) -> None:
    """Forge-neutral ``change`` (``{forge, change_id, url}``) of a card's numbered target, its ``url`` from the
    registered forge (`ForgeAdapter.change_url`; ``None`` on the local forge) so no client hardcodes github.com."""
    pr = card.get("pr")
    if not isinstance(pr, dict) or not isinstance(pr.get("repo"), str):
        card["change"] = None
        return
    key = pr["repo"].strip().lower()
    if key not in entries:
        try:
            entries[key] = _repos.get_repo(pr["repo"])
        except ValueError:  # an unreadable repos.json is reported by the cards projection itself
            entries[key] = None
    entry = entries[key]
    try:
        forge = _repos_forge.repo_forge_id(entry)
    except ValueError:
        forge = None
    url = pr.get("url") if entry is None else _repos_forge.change_url(entry, pr.get("number"))
    pr["url"] = url
    card["change"] = {"forge": forge, "change_id": pr.get("number"), "url": url}


@router.get("/workstreams")
def workstreams(
    session_id: Optional[str] = Query(None),
    profile: Optional[str] = Query(None),
    tenant: Optional[str] = Query(None, include_in_schema=False),
):
    """Workstream-first collapsed summaries of every workstream of the focused chat session (no card payloads).

    ``{session_id, workstreams: [...], counts}``; a missing or blank ``session_id`` fails closed to the empty
    payload. Opt-in names, ``fallback_name`` topics and attention subtitles are re-checked against the barrier
    (tainted: ``null``), path keys never leave, and the whole payload goes through the public serializer. The
    retired ``tenant`` query parameter fails closed (422).
    """
    _reject_retired_tenant(tenant)
    result = _metrics.session_workstreams(_kanban_db(), session_id=session_id)
    for entry in result.get("workstreams") or []:
        for field in _SUMMARY_TEXT_FIELDS:
            if not _barrier_clean(entry.get(field)):
                entry[field] = None
        for key in _SUMMARY_FORBIDDEN_KEYS:
            entry.pop(key, None)
    _kick_summary_drainer()
    return _scrub_public(result)


_SUMMARY_TEXT_FIELDS = ("display_name", "fallback_name", "attention_subtitle")
_SUMMARY_FORBIDDEN_KEYS = ("cards", "mechanical_verifications", "report_path", "governing_trail", "change_gates")
_CARD_SUMMARY_FIELDS = ("display_title", "attention_summary", "watchdog_alert")
_WORKSTREAM_SUMMARY_MAPS = ("unit_names", "panel_summaries", "gate_summaries")


def _barrier_clean(value: Any) -> bool:
    """True when the public serializer would leave ``value`` unchanged (no holdout text, no non-finite floats)."""
    return bool(_scrub_public(value) == value)


def _recheck_workstream_summaries(entry: dict[str, Any]) -> None:
    if "display_name" in entry and not _barrier_clean(entry["display_name"]):
        entry["display_name"] = None
    for field in _WORKSTREAM_SUMMARY_MAPS:
        value = entry.get(field)
        if isinstance(value, dict):
            entry[field] = {k: v for k, v in value.items() if _barrier_clean({k: v})}


def _recheck_card_summaries(card: Any) -> None:
    if not isinstance(card, dict):
        return
    for field in _CARD_SUMMARY_FIELDS:
        if field in card and not _barrier_clean(card[field]):
            card[field] = None


def _kick_summary_drainer() -> bool:
    """Start the summary drainer only when due `pending` rows exist (read-only probe; never creates the DB); whether
    a drainer thread was started."""
    try:
        return _summaries.kick_drainer_if_pending() is not None
    except (OSError, sqlite3.Error, RuntimeError):  # RuntimeError: thread start refused; reads still succeed
        return False


def _workstream_names() -> dict[str, str]:
    """``{workstream: human name}`` of every ready, barrier-clean `workstream_name` row (``{}`` on any failure)."""
    names = _summaries.read_ready("workstream_name")
    return {k: v for k, v in names.items() if isinstance(k, str) and isinstance(v, str) and _barrier_clean({k: v})}


def _scrub_public(value: Any) -> Any:
    """Public serializer (`trail.scrub_public`): drop holdout-named keys, redact holdout strings, and null
    non-finite floats so every payload stays JSON-safe. Other strings pass through byte-for-byte.
    """
    return _trail.scrub_public(value)


def _scrub_host_paths(row: Any) -> Any:
    """A trail row with every host filesystem path omitted from its ``evidence`` (`vocabulary.scrub_host_paths`)."""
    if not isinstance(row, dict) or "evidence" not in row:
        return row
    return {**row, "evidence": _vocabulary.scrub_host_paths(row["evidence"])}


@router.get("/trail")
def trail(
    workstream: Optional[str] = Query(None),
    repo: Optional[str] = Query(None),
    phase: Optional[str] = Query(None),
    card_id: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=1000),
    actor: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    signal: Optional[str] = Query(None),
    include_superseded: Optional[bool] = Query(None),
    profile: Optional[str] = Query(None),
    tenant: Optional[str] = Query(None, include_in_schema=False),
):
    """Append-only decision trail from `trail.db` (read-only): `{decisions, summary, filters, workstream_names}`.

    ``q`` also matches a workstream's human name from `summaries.db` (``workstream_names``, keyed by workstream).
    """
    _reject_retired_tenant(tenant)
    names = _workstream_names()
    try:
        payload = _trail.trail_payload(
            workstream=workstream, repo=repo, phase=phase, card_id=card_id, limit=limit,
            actor=actor, q=q, signal=signal, include_superseded=include_superseded, extra_workstream_names=names,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="trail.db unreadable") from exc
    _kick_summary_drainer()
    decisions = [_scrub_host_paths(d) for d in payload.get("decisions") or []]
    return _scrub_public({**payload, "decisions": decisions, "workstream_names": names})


@router.get("/trail/audit")
def trail_audit(
    workstream: Optional[str] = Query(None),
    repo: Optional[str] = Query(None),
    phase: Optional[str] = Query(None),
    card_id: Optional[str] = Query(None),
    profile: Optional[str] = Query(None),
    tenant: Optional[str] = Query(None, include_in_schema=False),
):
    """Read-only `trail --audit` findings (`mode=ro`); `503` when `trail.db` is unreadable."""
    _reject_retired_tenant(tenant)
    audit = _trail.audit_trail_evidence(workstream=workstream, repo=repo, phase=phase, card_id=card_id)
    if not audit.get("ok"):
        raise HTTPException(status_code=503, detail="trail.db unreadable: the decision trail cannot be audited.")
    return _scrub_public(audit)


@router.get("/trail/{decision_id}")
def trail_decision(decision_id: str, profile: Optional[str] = Query(None)):
    """One decision by id, `{decision}`, so lineage links can reach rows outside a `/trail` window."""
    try:
        row = _trail.get_decision(decision_id)
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="trail.db unreadable") from exc
    if row is None:
        raise HTTPException(status_code=404, detail=_scrub_public(f"Decision {decision_id!r} not found."))
    return {"decision": _scrub_public(_scrub_host_paths(row))}


_HUMAN_DECISION_PHASES = _vocabulary.TRAIL_PHASES
_HUMAN_DECISION_FIELDS = (
    "decision", "phase", "why", "confirmed", "workstream", "repo", "card_id", "result", "supersedes_id", "evidence",
    "idempotency_key",
)
_EVIDENCE_MAX_BYTES = 16 * 1024


def _human_decision_idempotency_key(request: Request, body: dict[str, Any]) -> Optional[str]:
    """The request's optional idempotency key (``Idempotency-Key`` header and/or body ``idempotency_key``)."""
    headers = request.headers.getlist("idempotency-key")
    if len(headers) > 1:
        raise _unprocessable("Idempotency-Key must be sent at most once.")
    try:
        header = _validators.validate_idempotency_key(headers[0], "Idempotency-Key") if headers else None
        field = _validators.validate_idempotency_key(body["idempotency_key"]) if "idempotency_key" in body else None
    except ValueError as exc:
        raise _unprocessable(_scrub_public(str(exc))) from None
    if header is not None and field is not None and header != field:
        raise _unprocessable("Idempotency-Key header and body idempotency_key must match.")
    return header if header is not None else field


def _human_decision_evidence(body: dict[str, Any]) -> dict[str, Any]:
    evidence = body.get("evidence", {})
    if not isinstance(evidence, dict):
        raise _unprocessable("evidence must be a JSON object.")
    try:
        encoded = json.dumps(evidence, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError):
        raise _unprocessable("evidence must be finite, JSON-serializable data.") from None
    if len(encoded.encode("utf-8")) > _EVIDENCE_MAX_BYTES:
        raise _unprocessable(f"evidence must be at most {_EVIDENCE_MAX_BYTES} bytes of JSON.")
    return evidence


@router.post("/trail/decisions", status_code=201)
def log_human_decision(
    request: Request, response: Response, payload: Any = Body(None), profile: Optional[str] = Query(None)
):
    """Append one human decision/note (`actor` is always `human`); corrections supersede, never mutate.

    An optional idempotency key makes retries safe: the same key and request replay the stored row (`200`,
    ``replayed: true``); the same key with a different request is a `409`.
    """
    body = _require_json_object(payload)
    if "actor" in body:
        raise _unprocessable("actor is set by the server (always 'human') and must not be supplied.")
    _reject_unknown_keys(body, _HUMAN_DECISION_FIELDS)
    _require_confirmed(body)
    decision = _require_clean_str(body, "decision", required=True)
    why = _require_clean_str(body, "why", required=True, max_len=4000, multiline=True)
    phase = _require_clean_str(body, "phase", required=True)
    # Exact canonical spellings only (no case folding, no historical ``implement`` alias).
    if phase not in _HUMAN_DECISION_PHASES:
        raise _unprocessable(f"phase must be one of {', '.join(_HUMAN_DECISION_PHASES)}.")
    workstream = _validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    fields = {name: _require_clean_str(body, name) for name in ("repo", "card_id", "result", "supersedes_id")}
    evidence = _human_decision_evidence(body)
    idempotency_key = _human_decision_idempotency_key(request, body)
    try:
        _trail.validate_user_decision(str(decision))
        row, replayed = _trail.log_decision_idempotent(
            decision, workstream=workstream, repo_slug=fields["repo"], phase=phase, card_id=fields["card_id"],
            actor="human", why=why, evidence=evidence, result=fields["result"], supersedes_id=fields["supersedes_id"],
            reject_reserved=True, idempotency_key=idempotency_key,
        )
    except _trail.IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=_scrub_public(str(exc))) from exc
    except _trail.DecisionNotFoundError as exc:
        raise HTTPException(status_code=404, detail="supersedes_id does not reference an existing decision.") from exc
    except ValueError as exc:
        raise _unprocessable(_scrub_public(str(exc))) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="trail.db unavailable: the decision was not recorded.") from exc
    if not replayed:
        return {"ok": True, "decision": _scrub_public(row)}
    response.status_code = 200
    return {"ok": True, "decision": _scrub_public(row), "replayed": True}


# --- read-only investigation report viewer ------------------------------------------------------

_REPORT_NAME = "investigation.md"
_REPORT_MAX_BYTES = 256 * 1024
# Fail-closed line policy (decision d_fc009afdf6ad): prose is never parsed for paths. A line is
# withheld whole when it names holdout, carries a raw terminal control character (which could
# disguise anything), or echoes this Hermes home / the Factonio runs root.
_RUNS_MARKER = "plugin-data/factonio/runs"


def _has_terminal_ctrl(line: str) -> bool:
    return any((ord(c) < 0x20 and c not in ("\t", "\r")) or 0x7F <= ord(c) <= 0x9F for c in line)


def _hermes_path_markers() -> tuple[str, ...]:
    home = _config.get_root_hermes_home_path()
    markers = {str(home), str(home.resolve()), _RUNS_MARKER}
    return tuple(m.replace("\\", "/").casefold() for m in markers if m.strip(" /\\."))


def _contains_hermes_path(line: str, markers: tuple[str, ...]) -> bool:
    folded = line.replace("\\", "/").casefold()
    return any(marker in folded for marker in markers)


_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def _trim_utf8_bytes(value: str | bytes, max_bytes: int = _REPORT_MAX_BYTES) -> tuple[str, bool]:
    """Cut to at most ``max_bytes`` of UTF-8 on a character boundary; returns ``(text, trimmed)``.

    A multi-byte sequence split by the cut is dropped, never turned into U+FFFD.
    """
    raw = value.encode("utf-8") if isinstance(value, str) else value
    trimmed = len(raw) > max_bytes
    text = codecs.getincrementaldecoder("utf-8")("replace").decode(raw[:max_bytes], final=not trimmed)
    return text, trimmed


def _redact_report(text: str) -> tuple[str, bool]:
    """Withhold every line naming holdout, a terminal control char, or the Hermes home / runs root.

    The whole report is withheld if a holdout reference survives across line joins.
    """
    markers = _hermes_path_markers()
    lines = text.split("\n")
    kept = [
        "[redacted]"
        if _trail.contains_holdout_reference(line) or _has_terminal_ctrl(line) or _contains_hermes_path(line, markers)
        else line
        for line in lines
    ]
    out = "\n".join(kept)
    if _trail.contains_holdout_reference(out):
        return "[redacted]", True
    return out, kept != lines


def _read_confined_report(workstream_dir: str) -> Optional[tuple[bytes, os.stat_result]]:
    """Read ``<hermes_home>/plugin-data/factonio/runs/<workstream>/investigation.md`` through pinned dir fds.

    No component below the Hermes home may be a symlink or change identity mid-walk (``403``); a
    missing component returns ``None``. Every descriptor is closed before returning.
    """
    forbidden = HTTPException(status_code=403, detail="The investigation report is not a regular file.")
    parts = ("plugin-data", _config.PLUGIN_ID, "runs", workstream_dir)
    fds: list[int] = []
    try:
        try:
            fds.append(os.open(_config.get_root_hermes_home_path(), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)))
            for name in parts:
                fds.append(os.open(name, _DIR_FLAGS, dir_fd=fds[-1]))
            fds.append(os.open(_REPORT_NAME, _FILE_FLAGS, dir_fd=fds[-1]))
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise forbidden from exc
        st = os.fstat(fds[-1])
        if not stat.S_ISREG(st.st_mode):
            raise forbidden
        # Re-check every pinned component still names the opened inode (no swap during the walk).
        for parent, name, fd in zip(fds, (*parts, _REPORT_NAME), fds[1:], strict=False):
            try:
                now = os.stat(name, dir_fd=parent, follow_symlinks=False)
            except OSError as exc:
                raise forbidden from exc
            pinned = os.fstat(fd)
            if (now.st_dev, now.st_ino) != (pinned.st_dev, pinned.st_ino):
                raise forbidden
        with os.fdopen(fds.pop(), "rb") as fh:
            return fh.read(_REPORT_MAX_BYTES + 1), st
    finally:
        for fd in fds:
            os.close(fd)


@router.get("/workstreams/{workstream}/report")
def workstream_report(workstream: str, profile: Optional[str] = Query(None)):
    """`<runs>/<workstream>/investigation.md` as bounded, holdout-scrubbed text; never a path, never a write."""
    safe = _validators.safe_workstream_dirname(_validate_workstream_slug(workstream))
    result: dict[str, Any] = {
        "ok": True, "exists": False, "workstream": workstream, "filename": _REPORT_NAME, "content": None,
        "updated_at": None, "size_bytes": 0, "truncated": False, "redacted": False,
    }
    read = _read_confined_report(safe)
    if read is None:
        return result
    data, st = read
    if b"\x00" in data:
        raise _unprocessable("The investigation report contains binary (NUL) data.")
    text, truncated = _trim_utf8_bytes(data)
    content, redacted = _redact_report(text)
    content, trimmed = _trim_utf8_bytes(content)
    if trimmed and _trail.contains_holdout_reference(content):
        content = "[redacted]"
    result.update(
        exists=True,
        content=content,
        updated_at=datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat().replace("+00:00", "Z"),
        size_bytes=int(st.st_size),
        truncated=truncated or trimmed,
        redacted=redacted,
    )
    return result


# --- on-demand control-plane actions ------------------------------------------------------------


def _archive_status(res: dict[str, Any]) -> int:
    if res.get("db_error"):
        return 503
    if res.get("not_found"):
        return 404
    if res.get("refused"):
        return 409
    return 200 if res.get("ok") else 422


@router.post("/workstreams/{workstream}/archive")
def archive_workstream_route(workstream: str, payload: Any = Body(None), profile: Optional[str] = Query(None)):
    """Archive every Factonio card of ``workstream`` (explicit human confirmation; refuses while any card runs)."""
    workstream = _validate_workstream_slug(workstream)
    body = _require_json_object(payload)
    _reject_unknown_keys(body, ("confirmed", "why", "repo"))
    _require_confirmed(body)
    why = _require_clean_str(body, "why", max_len=500)
    repo = _require_clean_str(body, "repo")
    res = _repos.archive_workstream(workstream, why=why, repo_spec=repo, actor="human", db_path=_kanban_db())
    code = _archive_status(res)
    if code == 200:
        return _scrub_public(res)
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
    raise HTTPException(status_code=code, detail=_scrub_public(detail))


def _registered_checkout(slug: str) -> tuple[str, str]:
    """``(registered slug, checkout path)`` of ``slug`` (404 unregistered, 409 missing local checkout)."""
    entry = _registered_repo(slug)
    if not isinstance(entry, dict) or not entry.get("slug"):
        raise HTTPException(status_code=404, detail=_scrub_public(f"Repository {slug!r} is not registered."))
    repo_slug = str(entry["slug"])
    path = entry.get("path")
    if not (isinstance(path, str) and path.strip() and Path(path).expanduser().is_dir()):
        raise HTTPException(status_code=409, detail=f"Local checkout for {repo_slug} is missing.")
    return repo_slug, path


@router.post("/repos/{slug}/harness/audit")
def audit_repo_harness(slug: str, payload: Any = Body(None), profile: Optional[str] = Query(None)):
    """Read-only `.factonio/` drift audit of a registered checkout, logged as `harness_audit` (actor human)."""
    body = _require_json_object(payload, optional=True)
    _reject_unknown_keys(body, ("base_ref",))
    base_ref = _require_clean_str(body, "base_ref")
    if base_ref is not None and (base_ref.startswith("-") or any(ch.isspace() for ch in base_ref)):
        raise _unprocessable("base_ref must not start with '-' or contain whitespace.")
    repo_slug, path = _registered_checkout(slug)
    try:
        audit = _harness.audit_harness(repo_slug, base_ref=base_ref, actor="human")
    except ValueError as exc:
        message = str(exc)
        aliases = {path, str(Path(path).expanduser()), str(Path(path).expanduser().resolve())}
        for alias in sorted(aliases, key=len, reverse=True):
            message = message.replace(alias, "<checkout>")
        raise _unprocessable(_scrub_public(message)) from exc
    out = {k: v for k, v in audit.items() if k != "repo_path"}
    return _scrub_public({**out, "ok": bool(out.get("ok", True)), "slug": repo_slug})


def _approval_public(res: dict[str, Any], repo_slug: str) -> dict[str, Any]:
    return _scrub_public({**{k: v for k, v in res.items() if k != "repo_path"}, "slug": repo_slug})


@router.get("/repos/{slug}/harness/approval")
def get_repo_harness_approval(slug: str, profile: Optional[str] = Query(None)):
    """Read-only: the live `.factonio/` command digest and command list vs the owner-approved digest."""
    repo_slug, _ = _registered_checkout(slug)
    try:
        res = _harness.get_harness_approval_status(repo_slug)
    except ValueError as exc:
        raise _unprocessable(_scrub_public(str(exc))) from exc
    return _approval_public(res, repo_slug)


@router.post("/repos/{slug}/harness/approve")
def approve_repo_harness(slug: str, payload: Any = Body(None), profile: Optional[str] = Query(None)):
    """Approve the exact live command digest (``expected_digest`` must match it) or ``revoke`` the approval;
    explicit human confirmation, recorded with actor ``human``. Owner-only: refused (403) from a worker origin."""
    if _config.is_worker_profile():
        raise _forbidden(_harness.approval.OWNER_ONLY_ERROR)
    body = _require_json_object(payload)
    _reject_unknown_keys(body, ("confirmed", "expected_digest", "revoke"))
    _require_confirmed(body)
    revoke = _require_strict_bool(body, "revoke", default=False)
    digest = _require_clean_str(body, "expected_digest")
    if revoke == (digest is not None):
        raise _unprocessable("Send exactly one of expected_digest (the live digest you reviewed) or revoke: true.")
    repo_slug, _ = _registered_checkout(slug)
    try:
        res = _harness.approve_harness(repo_slug, revoke=bool(revoke), expected_digest=digest, actor="human")
    except _harness.approval.HarnessOwnerOnlyError as exc:
        raise _forbidden(_scrub_public(str(exc))) from exc
    except ValueError as exc:
        raise _unprocessable(_scrub_public(str(exc))) from exc
    if res.get("refused"):
        raise HTTPException(status_code=409, detail=_approval_public(res, repo_slug))
    return _approval_public(res, repo_slug)


_PUBLISH_FIELDS = (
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


@router.post("/publish-change")
def publish_change_route(payload: Any = Body(None), profile: Optional[str] = Query(None)):
    """Publish a locally verified branch at its exact verified SHA (explicit human confirmation)."""
    body = _require_json_object(payload)
    _reject_unknown_keys(body, _PUBLISH_FIELDS)
    _require_confirmed(body)
    repo = _require_clean_str(body, "repo", required=True)
    branch = _require_clean_str(body, "branch", required=True)
    sha_raw = _require_clean_str(body, "expected_head_sha", required=True)
    if not _validators.is_full_sha(sha_raw or ""):
        raise _unprocessable("expected_head_sha must be a full 40- or 64-character hex commit SHA.")
    sha = str(sha_raw).lower()
    title = _require_clean_str(body, "title", required=True, max_len=256)
    pr_body = _require_clean_str(body, "body", max_len=65536, multiline=True)
    base_branch = _require_clean_str(body, "base_branch")
    draft = _require_strict_bool(body, "draft", default=False)
    workstream = _validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    card_id = _require_clean_str(body, "card_id")

    entry = _registered_repo(str(repo))
    if not isinstance(entry, dict) or not entry.get("repo"):
        raise HTTPException(status_code=404, detail=_scrub_public(f"Repository {repo!r} is not registered."))
    full_repo, repo_slug = str(entry["repo"]), str(entry.get("slug") or "")
    status = _metrics.local_branch_verification_status(
        _kanban_db(), repo=full_repo, branch=str(branch), head_sha=sha, workstream=workstream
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
            detail=_scrub_public({
                "ok": False, "published": False, "pushed": False, "created": False, "refused": True,
                "error": refusal, "verification": verification,
            }),
        )
    res = _repos.publish_pr(
        full_repo, str(branch), expected_head_sha=sha, title=str(title), body=pr_body,
        base_branch=base_branch or status.get("base_branch"), draft=bool(draft), remote="origin",
        workstream=workstream, card_id=card_id, actor="human",
    )
    public = _scrub_public({**res, "verification": verification})
    if res.get("ok") and res.get("published"):
        _kick_published_gate(entry, full_repo, repo_slug, res)
        return public
    raise HTTPException(status_code=409 if res.get("refused") else 502, detail=public)


_LAND_FIELDS = (
    "repo", "change_id", "expected_head_sha", "method", "delete_branch", "allow_patch_continuity",
    "allow_stacked_merge", "fetch", "workstream", "card_id", "confirmed",
)


def _require_change_id(body: dict[str, Any], entry: dict[str, Any]) -> Any:
    """A strict positive change number on a numbered forge, or a branch-name string on the local forge (the domain
    validates the branch); any other type is a ``422``."""
    try:
        local = _repos_forge.repo_forge_id(entry) == "local"
    except ValueError as exc:
        raise _unprocessable(str(exc)) from None
    if local:
        return _require_clean_str(body, "change_id", required=True)
    change_id = _require_strict_pos_int(body, "change_id")
    if change_id is None:
        raise _unprocessable("change_id is required.")
    return change_id


_REFRESH_GATE_FIELDS = ("expected_head_sha", "workstream", "confirmed")
_CHANGE_NUMBER_RE = re.compile(r"[1-9][0-9]{0,9}")


@router.post("/changes/{slug}/{change_id}/refresh-gate")
def refresh_change_gate_route(slug: str, change_id: str, payload: Any = Body(None),
                              profile: Optional[str] = Query(None)):
    """Bounded, deduplicated live Merge Gate refresh of one numbered remote Change (GitHub PR / GitLab MR).

    Optional JSON body ``{expected_head_sha?, workstream?, confirmed?: true}``. ``200`` ``{ok: true, snapshot,
    head_sha_matches}`` on success; ``502`` ``{ok: false, error, snapshot, head_sha_matches}`` (the error snapshot,
    or the last stored one) when the forge query fails or times out; ``422`` for an invalid ``change_id`` / body or a
    local-forge / local-only repository; ``404`` for an unregistered ``slug``; ``503`` when ``repos.json`` is
    unreadable. Barrier-scrubbed and never echoes raw forge output.
    """
    body = _require_json_object(payload, optional=True)
    _reject_unknown_keys(body, _REFRESH_GATE_FIELDS)
    _optional_confirmed(body)
    if not _CHANGE_NUMBER_RE.fullmatch(change_id):
        raise _unprocessable("change_id must be a positive integer change number.")
    expected = _require_clean_str(body, "expected_head_sha")
    if expected is not None and not _validators.is_full_sha(expected):
        raise _unprocessable("expected_head_sha must be a full 40- or 64-character hex commit SHA.")
    if "workstream" in body:
        _validate_workstream_slug(body["workstream"])
    entry = _registered_repo(slug)
    if not isinstance(entry, dict) or not entry.get("slug"):
        raise HTTPException(status_code=404, detail=_scrub_public(f"Repository not registered: {slug}"))
    _require_remote_forge(entry)
    ok, snapshot, error = _repos.refresh_change_gate(str(entry["slug"]), int(change_id), source="manual_refresh")
    head = (snapshot or {}).get("head_sha")
    matches = None if expected is None or head is None else head == expected.lower()
    if ok and snapshot is not None:
        return _scrub_public({"ok": True, "snapshot": snapshot, "head_sha_matches": matches})
    raise HTTPException(status_code=502, detail=_scrub_public({
        "ok": False, "error": error or "Merge Gate refresh failed", "snapshot": snapshot, "head_sha_matches": matches,
    }))


def _require_remote_forge(entry: dict[str, Any]) -> None:
    """``422`` unless ``entry`` is a GitHub / GitLab repository with a remote (local forge and local-only refused)."""
    try:
        forge = _repos_forge.repo_forge_id(entry)
    except ValueError as exc:
        raise _unprocessable(_scrub_public(str(exc))) from None
    if forge == "local" or _validators.is_local_only_entry(entry):
        raise _unprocessable("Merge Gate refresh needs a GitHub or GitLab repository; local Changes have no remote CI.")


@router.post("/land-change")
def land_change_route(payload: Any = Body(None), profile: Optional[str] = Query(None)):
    """Land a verified Change (PR / MR number, or a local branch) at its exact HEAD SHA through the Merge Gate
    (explicit human confirmation, actor human)."""
    body = _require_json_object(payload)
    _reject_unknown_keys(body, _LAND_FIELDS)
    _require_confirmed(body)
    repo = _require_clean_str(body, "repo", required=True)
    entry = _registered_repo(str(repo))
    if not isinstance(entry, dict) or not entry.get("slug"):
        raise HTTPException(status_code=404, detail=_scrub_public(f"Repository {repo!r} is not registered."))
    change_id = _require_change_id(body, entry)
    sha_raw = _require_clean_str(body, "expected_head_sha", required=True)
    if not _validators.is_full_sha(sha_raw or ""):
        raise _unprocessable("expected_head_sha must be a full 40- or 64-character hex commit SHA.")
    method = _require_clean_str(body, "method")
    if method is not None and method not in _vocabulary.LAND_METHODS:
        raise _unprocessable(f"method must be one of {', '.join(_vocabulary.LAND_METHODS)}.")
    flags = {k: bool(_require_strict_bool(body, k, default=d)) for k, d in (
        ("delete_branch", True), ("allow_patch_continuity", False), ("allow_stacked_merge", False), ("fetch", False))}
    workstream = _validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    card_id = _require_clean_str(body, "card_id")
    try:
        res = _repos.land_change(
            str(entry["slug"]), change_id, expected_head_sha=str(sha_raw).lower(), method=method,
            workstream=workstream, card_id=card_id, actor="human", **flags,
        )
    except ValueError as exc:
        raise _unprocessable(str(exc)) from None
    public = _scrub_public(res)
    if res.get("merged") or res.get("queued"):
        return public
    refused = res.get("refused") or res.get("local_only")
    raise HTTPException(status_code=409 if refused else 502, detail=public)


_COUNTERSIGN_FIELDS = (
    "repo", "change_id", "expected_head_sha", "verify_card_ids", "panel_id", "why", "confirmed", "workstream", "revoke",
    "idempotency_key",
)


def _countersign_call(body: dict[str, Any], entry: dict[str, Any], key: Optional[str]) -> dict[str, Any]:
    """The domain call for a validated body (``revoke`` excludes the failing-set and head fields)."""
    change_id = _require_change_id(body, entry)
    why = _require_clean_str(body, "why", required=True, max_len=4000, multiline=True)
    if "revoke" in body:
        if any(k in body for k in ("verify_card_ids", "panel_id", "expected_head_sha")):
            raise _unprocessable("revoke excludes verify_card_ids, panel_id and expected_head_sha.")
        revoke = _require_clean_str(body, "revoke", required=True)
        return _repos.revoke_countersign(str(entry["slug"]), change_id, revoke, why=why, actor="human",
                                                     idempotency_key=key)
    sha = _require_clean_str(body, "expected_head_sha", required=True)
    if "panel_id" in body and body["panel_id"] is not None:
        _require_clean_str(body, "panel_id")
    workstream = _validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    return _repos.countersign_change(
        str(entry["slug"]), change_id, expected_head_sha=sha, verify_card_ids=body.get("verify_card_ids", []),
        panel_id=body.get("panel_id"), why=why, actor="human", workstream=workstream, idempotency_key=key,
    )


@router.post("/countersign", status_code=201)
def countersign_route(
    request: Request, response: Response, payload: Any = Body(None), profile: Optional[str] = Query(None)
):
    """Owner countersign of a rejected / inconclusive verification round (``actor`` is always ``human``), or a
    ``revoke`` of one. ``201`` ``{ok, countersign, reconciled}`` / ``{ok, revoked}``; ``200`` with ``replayed`` or
    ``already_countersigned``; ``403`` from a worker origin (checked first); ``422`` invalid input; ``404``
    unregistered repo; ``409`` ``{ok: false, error, code: "conflict", message, expected: {verify_card_ids, panel_id}}``
    state conflict; ``502``
    forge read failure; ``503`` `trail.db` / `repos.json` unavailable. Nothing is written on any error."""
    if _config.is_worker_profile():
        raise _forbidden(_repos.COUNTERSIGN_OWNER_ONLY_ERROR)
    body = _require_json_object(payload)
    if "actor" in body:
        raise _unprocessable("actor is set by the server (always 'human') and must not be supplied.")
    _reject_unknown_keys(body, _COUNTERSIGN_FIELDS)
    _require_confirmed(body)
    key = _human_decision_idempotency_key(request, body)
    repo = _require_clean_str(body, "repo", required=True)
    entry = _registered_repo(str(repo))
    if not isinstance(entry, dict) or not entry.get("slug"):
        raise HTTPException(status_code=404, detail=_scrub_public(f"Repository {repo!r} is not registered."))
    try:
        res = _countersign_call(body, entry, key)
    except _repos.CountersignOwnerOnlyError as exc:
        raise _forbidden(_scrub_public(str(exc))) from exc
    except _repos.CountersignConflictError as exc:
        message = str(exc) if str(exc).strip() else "The countersign conflicts with the Change's live state."
        raise HTTPException(status_code=409, detail=_scrub_public(
            {"ok": False, "error": str(exc), "code": "conflict", "message": message, "expected": exc.expected})) from exc
    except _repos.CountersignForgeError as exc:
        raise HTTPException(status_code=502, detail=_scrub_public(str(exc))) from exc
    except _repos.CountersignUnavailableError as exc:
        raise HTTPException(status_code=503, detail=_scrub_public(str(exc))) from exc
    except ValueError as exc:
        raise _unprocessable(_scrub_public(str(exc))) from exc
    if res.get("replayed") or res.get("already_countersigned"):
        response.status_code = 200
    return _scrub_public({k: _scrub_host_paths(v) if k in ("countersign", "revoked") else v for k, v in res.items()})


PANEL_ID_RE = _projection_workstreams.actions.PANEL_ID_RE


_PANEL_EVALUATE_FIELDS = ("panel_id", "workstream", "pr_number", "branch", "confirmed")


@router.post("/panels/evaluate")
def evaluate_panel(payload: Any = Body(None), profile: Optional[str] = Query(None)):
    """Re-aggregate a verification panel from read-only `kanban.db`; logs a terminal consensus once."""
    body = _require_json_object(payload)
    _reject_unknown_keys(body, _PANEL_EVALUATE_FIELDS)
    _optional_confirmed(body)
    panel_id = _require_clean_str(body, "panel_id")
    if panel_id is not None and not PANEL_ID_RE.fullmatch(panel_id):
        raise _unprocessable("panel_id must look like vp_<6-32 lowercase hex>.")
    workstream = _validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    pr_number = _require_strict_pos_int(body, "pr_number")
    branch = _require_clean_str(body, "branch")
    if pr_number is not None and branch is not None:
        raise _unprocessable("Pass either pr_number or branch, not both.")
    if panel_id is None and workstream is None and pr_number is None and branch is None:
        raise _unprocessable("Pass panel_id, workstream, pr_number or branch to select a verification panel.")
    try:
        res = _orchestrator.evaluate_verification_panel(
            panel_id=panel_id, workstream=workstream, pr_number=pr_number, branch=branch, record_trail=True
        )
    except ValueError as exc:
        raise _unprocessable(_scrub_public(str(exc))) from exc
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=_scrub_public(str(res.get("error") or "No verification panel found.")))
    return _scrub_public(res)


@router.post("/arenas/evaluate")
def evaluate_arena_route(payload: Any = Body(None), profile: Optional[str] = Query(None)):
    """Read-only arena progress (never spawns a judge), as a path-free public arena summary."""
    body = _require_json_object(payload)
    _reject_unknown_keys(body, ("arena_id", "workstream"))
    arena_id = _require_clean_str(body, "arena_id")
    workstream = _validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    if arena_id is not None and not _arena.ARENA_ID_RE.fullmatch(arena_id):
        raise _unprocessable("arena_id must look like ar_<hex>.")
    if arena_id is None and workstream is None:
        raise _unprocessable("Pass arena_id and/or workstream to select an arena.")
    res = _arena.evaluate_arena_public(arena_id=arena_id, workstream=workstream)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=str(res.get("error") or "No arena found."))
    return _scrub_public({"ok": True, **res["arena"]})


@router.get("/doctor")
def doctor(profile: Optional[str] = Query(None)):
    """Environment and profile readiness report."""
    return _profile_setup.run_doctor(_PLUGIN_ROOT)


# --- /v2 read models ------------------------------------------------------------------------------------------
# Thin routes over `src/factonio/projections/`: parse the query by hand (so FastAPI's list-shaped 422 can never
# leak), call one projection, validate through `schemas`, scrub. GET routes never write, spawn or kick a thread.

_V2_IGNORED_PARAMS = ("profile",)
_EVENTS_WAIT_MAX_S = 25
_EVENTS_POLL_S = 0.5
_WAIT_RE = re.compile(r"0|[1-9][0-9]?")


def _v2_error(status: int, code: str, message: str) -> HTTPException:
    """The `/v2` error envelope ``{"detail": {"code", "message"}}`` (validated through `schemas.V2Error`)."""
    body = _schemas.V2Error.model_validate({"detail": {"code": code, "message": _scrub_public(message)}})
    return HTTPException(status_code=status, detail=body.model_dump(mode="json")["detail"])


def _v2_query(request: Request, allowed: tuple[str, ...]) -> dict[str, str]:
    """The single-valued ``allowed`` query parameters; any other (or repeated) parameter is a ``422``. Raw names and
    values are never echoed back."""
    params = request.query_params
    known = (*allowed, *_V2_IGNORED_PARAMS)
    if any(key not in known for key in params.keys()):
        raise _v2_error(422, "invalid_request", f"Unknown query parameter; allowed: {', '.join(allowed) or 'none'}.")
    if any(len(params.getlist(key)) > 1 for key in params.keys()):
        raise _v2_error(422, "invalid_request", "Each query parameter may be sent at most once.")
    return {key: params[key] for key in params.keys() if key in allowed}


def _v2_public(model: Any, payload: Any) -> dict[str, Any]:
    """``payload`` validated through ``model``, barrier-scrubbed, then re-validated (a redaction never breaks shape)."""
    scrubbed = _scrub_public(model.model_validate(payload).model_dump(mode="json"))
    return dict(model.model_validate(scrubbed).model_dump(mode="json"))


@router.get("/v2/meta/taxonomy")
def v2_meta_taxonomy(request: Request):
    """Canonical decision types (with legacy aliases), results, categories, stages, statuses, inbox kinds and the
    phases `POST /v2/trail/decisions` accepts."""
    _v2_query(request, ())
    return _v2_public(_schemas.TaxonomyResponse, _projection_taxonomy.taxonomy_payload())


def _events_wait(raw: Optional[str]) -> int:
    if raw is None:
        return 0
    if not _WAIT_RE.fullmatch(raw) or int(raw) > _EVENTS_WAIT_MAX_S:
        raise _v2_error(422, "invalid_request", f"wait must be an integer number of seconds 0..{_EVENTS_WAIT_MAX_S}.")
    return int(raw)


# One list member: unquoted text and whole quoted strings, so a comma inside a quoted entity tag never splits it.
_ETAG_MEMBER_RE = re.compile(r'(?:[^,"]|"[^"]*"?)+')


def _if_none_match(request: Request) -> tuple[set[str], bool]:
    """``(entity tags, wildcard)`` of ``If-None-Match``: tags (weak or strong) unquoted; ``wildcard`` iff a member is
    the bare ``*`` (RFC 9110 13.1.2), never a quoted ``"*"``."""
    tags, wildcard = set(), False
    for raw in request.headers.getlist("if-none-match"):
        for part in _ETAG_MEMBER_RE.findall(raw):
            tag = part.strip()
            wildcard |= tag == "*"
            tag = tag.removeprefix("W/")
            tags.add(tag[1:-1] if len(tag) >= 2 and tag[0] == tag[-1] == '"' else tag)
    return tags, wildcard


@router.get("/v2/events")
def v2_events(request: Request):
    """Change feed ``{cursor, reset, events[]}`` after ``since``; ``wait=0..25`` long-polls (watermark re-read every
    0.5 s); ``ETag: "<cursor>"`` and ``If-None-Match`` -> ``304`` when nothing changed."""
    query = _v2_query(request, ("since", "wait"))
    since = None
    if "since" in query:
        try:
            since = _projection_watermark.decode_cursor(query["since"])
        except ValueError:
            raise _v2_error(422, "invalid_request", "since must be a cursor returned by GET /v2/events.") from None
    deadline = time.monotonic() + _events_wait(query.get("wait"))
    tags, wildcard = _if_none_match(request)
    while True:
        try:
            events, cursor, reset = _projection_events.changes_since(since)
        except _projection_watermark.StoreUnavailableError as exc:
            raise _v2_error(503, "store_unavailable", str(exc)) from None
        matched = wildcard or cursor in tags
        changed = (bool(events) or reset) if since is not None else not matched
        remaining = deadline - time.monotonic()
        if changed or remaining <= 0:
            break
        time.sleep(min(_EVENTS_POLL_S, remaining))
    headers = {"ETag": f'"{cursor}"', "Cache-Control": "no-store"}
    if not events and not reset and matched:
        return Response(status_code=304, headers=headers)
    body = _v2_public(_schemas.EventsResponse, {"cursor": cursor, "reset": reset, "events": events})
    return JSONResponse(body, headers=headers)


def _v2_store(load: Callable[[], Any]) -> Any:
    """``load()``, or a ``503 store_unavailable`` (path-free) when a store it reads is unreadable or corrupt."""
    try:
        return load()
    except _projection_watermark.StoreUnavailableError as exc:
        raise _v2_error(503, "store_unavailable", str(exc)) from None


@router.get("/v2/repos")
def v2_repos(request: Request):
    """Registered repositories (policy fields with their inheritance source, phase models, harness trust) plus the
    global defaults; ``503`` when `config.yaml` or `repos.json` is corrupt (never an empty registry)."""
    _v2_query(request, ())
    return _v2_public(_schemas.ReposResponse, _v2_store(_projection_repos.load_repos))


def _v2_repo(request: Request, slug: str) -> dict[str, Any]:
    _v2_query(request, ())
    repo = _projection_repos.find_repo(_v2_store(_projection_repos.load_repos), slug)
    if repo is None:
        raise _v2_error(404, "not_found", "Repository is not registered.")
    return repo


@router.get("/v2/repos/{slug}")
def v2_repo(slug: str, request: Request):
    """One registered repository (same shape as a `GET /v2/repos` item); ``404`` when not registered."""
    return _v2_public(_schemas.RepoV2, _v2_repo(request, slug))


@router.get("/v2/repos/{slug}/harness")
def v2_repo_harness(slug: str, request: Request):
    """Read-only harness trust of one repository: live vs approved digest, command diff, approve / revoke actions."""
    return _v2_public(_schemas.RepoHarnessV2, _v2_repo(request, slug)["harness"])


@router.get("/v2/policy")
def v2_policy(request: Request):
    """Global defaults, phase models, Verification Panel, precedence, watchdog and a spawn-free Doctor summary
    (memoized 60 s); ``503`` when `config.yaml` or `repos.json` is corrupt."""
    _v2_query(request, ())
    return _v2_public(_schemas.PolicyResponse, _v2_store(lambda: _projection_repos.load_policy(_PLUGIN_ROOT)))


def _v2_registry() -> dict[str, dict[str, Any]]:
    """`config.list_repos`, or ``503 store_unavailable`` when ``repos.json`` is corrupt."""
    try:
        return _config.list_repos()
    except ValueError:
        raise _v2_error(503, "store_unavailable", _REGISTRY_UNAVAILABLE) from None


@router.get("/v2/trail")
def v2_trail(request: Request):
    """Keyset decision ledger ``{items, next_cursor, has_more, total_count, facets}``, newest first (``ts DESC, id
    DESC``): ``limit`` 1..200, ``before=<next_cursor>``, ``preset``, ``since`` / ``until``, ``repo``, ``repo_scope``,
    ``workstream``, ``q``, ``unit`` (with ``workstream``: its rows by card or ``evidence.unit``). Page, count and
    facets come from one `trail.db` read snapshot."""
    params = _v2_query(request, _projection_ledger.QUERY_PARAMS)
    try:
        query = _projection_ledger.parse_query(params)
    except ValueError as exc:
        raise _v2_error(422, "invalid_request", str(exc)) from None
    if query.unit is not None and (ws := query.workstream) is not None:
        views = _v2_store(lambda: _projection_workstreams.load_views(only=ws))
        card_ids = _projection_workstreams.unit_card_ids(views[0][0], query.unit) if views else frozenset()
        query = _projection_ledger.with_unit_cards(query, card_ids)
    registered = _v2_registry()
    try:
        body = _projection_ledger.load_ledger(query, registered)
    except _projection_watermark.StoreUnavailableError as exc:
        raise _v2_error(503, "store_unavailable", str(exc)) from None
    return _v2_public(_schemas.LedgerResponse, body)


_V2_ERROR_CODES = {403: "forbidden", 404: "not_found", 409: "conflict", 422: "invalid_request", 503: "store_unavailable"}
_V2_DECISION_FIELDS = (
    "kind", "decision", "phase", "why", "confirmed", "workstream", "repo", "card_id", "result", "supersedes_id",
    "evidence", "idempotency_key",
)
_OVERRIDE_OWNER_ONLY = "Overrides are owner-only: they cannot be recorded from a Factonio worker."


@contextlib.contextmanager
def _as_v2_error() -> Iterator[None]:
    """Re-raise a shared (v1) request validator's `HTTPException` in the `/v2` error envelope."""
    try:
        yield
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            raise
        status = exc.status_code if exc.status_code in _V2_ERROR_CODES else 422
        raise _v2_error(status, _V2_ERROR_CODES[status], str(exc.detail)) from None


def _v2_decision_code(body: dict[str, Any], kind: str) -> str:
    """The stored code of ``kind``: the client's ``override_*`` / ``accept_risk`` for an override, else the kind
    itself. A correction must carry ``supersedes_id``; a note never does."""
    if kind != "override" and "decision" in body:
        raise _unprocessable("decision is set by the server for a note or correction and must not be supplied.")
    if kind == "correction" and "supersedes_id" not in body:
        raise _unprocessable("A correction requires supersedes_id (the decision it corrects).")
    if kind == "note" and "supersedes_id" in body:
        raise _unprocessable("A note supersedes nothing: send kind 'correction' with supersedes_id.")
    if kind != "override":
        return kind
    decision = str(_require_clean_str(body, "decision", required=True))
    if not _projection_ledger.is_override_code(decision) or _trail.contains_holdout_reference(decision):
        raise _unprocessable("An override decision must be 'accept_risk' or 'override_<name>' (lowercase, no barrier "
                             "terms).")
    return decision


def _v2_decision_request(request: Request, body: dict[str, Any]) -> tuple[str, dict[str, Any], Optional[str]]:
    """``(decision code, log_decision fields, idempotency key)`` of a strictly validated `POST /v2/trail/decisions`
    body (``HTTPException`` 422 on anything else; nothing is coerced)."""
    if "actor" in body:
        raise _unprocessable("actor is set by the server (always 'human') and must not be supplied.")
    if any(k not in _V2_DECISION_FIELDS for k in body):
        raise _unprocessable(f"Unknown field; allowed: {', '.join(_V2_DECISION_FIELDS)}.")
    kind = body.get("kind")
    if not isinstance(kind, str) or kind not in _projection_ledger.DECISION_KINDS:
        raise _unprocessable(f"kind must be one of {', '.join(_projection_ledger.DECISION_KINDS)}.")
    _require_confirmed(body)
    why = _require_clean_str(body, "why", required=True, max_len=4000, multiline=True)
    phase = _require_clean_str(body, "phase", required=True)
    if phase not in _HUMAN_DECISION_PHASES:
        raise _unprocessable(f"phase must be one of {', '.join(_HUMAN_DECISION_PHASES)}.")
    decision = _v2_decision_code(body, kind)
    workstream = _validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    fields = {name: _require_clean_str(body, name) for name in ("repo", "card_id", "result", "supersedes_id")}
    evidence = _human_decision_evidence(body)
    if "decision_kind" in evidence:
        raise _unprocessable("evidence.decision_kind is recorded by the server and must not be supplied.")
    if kind == "override" and not _projection_ledger.has_evidence(_scrub_public(evidence)):
        raise _unprocessable("An override requires non-empty evidence (after barrier scrubbing).")
    key = _human_decision_idempotency_key(request, body)
    return decision, {
        "workstream": workstream, "repo_slug": fields["repo"], "phase": phase, "card_id": fields["card_id"],
        "why": why, "evidence": {**evidence, "decision_kind": kind}, "result": fields["result"],
        "supersedes_id": fields["supersedes_id"],
    }, key


def _v2_reject_override_target(supersedes_id: str) -> None:
    """``409 conflict`` when a correction targets an override row; ``404`` when it targets no row; ``503`` when
    `trail.db` exists but is unreadable."""
    try:
        is_override = _projection_ledger.load_override_target(supersedes_id)
    except _projection_watermark.StoreUnavailableError:
        raise _v2_error(503, "store_unavailable", "trail.db is unreadable: the decision was not recorded.") from None
    if is_override is None:
        raise _v2_error(404, "not_found", "supersedes_id does not reference an existing decision.")
    if is_override:
        raise _v2_error(409, "conflict", "A correction may not supersede an override; record a new override instead.")


def _is_json_media_type(content_type: Optional[str]) -> bool:
    """FastAPI's JSON body rule: no ``Content-Type``, ``application/json`` or ``application/*+json``."""
    media = (content_type or "").split(";", 1)[0].strip().lower()
    return not media or media == "application/json" or (media.startswith("application/") and media.endswith("+json"))


async def _v2_json_body(request: Request) -> Any:
    """The request body parsed inside the `/v2` error boundary: ``None`` when empty, the raw bytes when it is not
    declared JSON (then rejected as not an object), else the JSON value; malformed JSON or invalid UTF-8 is a
    ``422 invalid_request`` envelope (never FastAPI's list-shaped 422 or a 400)."""
    raw = await request.body()
    if not raw or not _is_json_media_type(request.headers.get("content-type")):
        return raw or None
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise _v2_error(422, "invalid_request", "Request body must be valid UTF-8 JSON.") from None


@router.post("/v2/trail/decisions", status_code=201)
def v2_trail_decision(request: Request, response: Response, payload: Any = Depends(_v2_json_body)):
    """Append one human ``note`` / ``correction`` (superseding ``supersedes_id``) / owner-only ``override``; the kind is
    stored as ``evidence.decision_kind``. ``Idempotency-Key`` / ``idempotency_key`` replay like `POST /trail/decisions`
    (``200`` + ``replayed: true``; ``409`` for another request). ``201 {ok, decision: LedgerItem, replayed}``."""
    _v2_query(request, ())
    with _as_v2_error():
        body = _require_json_object(payload)
        if body.get("kind") == "override" and _config.is_worker_profile():
            raise _v2_error(403, "forbidden", _OVERRIDE_OWNER_ONLY)
        decision, fields, key = _v2_decision_request(request, body)
    registered = _v2_registry()
    if decision == "correction":
        _v2_reject_override_target(str(fields["supersedes_id"]))
    try:
        row, replayed = _trail.log_decision_idempotent(
            decision, actor="human", reject_reserved=True, idempotency_key=key, **fields,
        )
    except _trail.IdempotencyConflictError:
        raise _v2_error(409, "conflict", "idempotency_key was already used for a different decision.") from None
    except _trail.DecisionNotFoundError:
        raise _v2_error(404, "not_found", "supersedes_id does not reference an existing decision.") from None
    except ValueError as exc:
        raise _v2_error(422, "invalid_request", str(exc)) from None
    except (sqlite3.Error, OSError):
        raise _v2_error(503, "store_unavailable", "trail.db is unavailable: the decision was not recorded.") from None
    try:
        item = _projection_ledger.load_item(str(row["id"]), registered)
    except _projection_watermark.StoreUnavailableError as exc:
        raise _v2_error(503, "store_unavailable", str(exc)) from None
    if item is None:
        raise _v2_error(503, "store_unavailable", "trail.db is unavailable: the recorded decision cannot be read.")
    response.status_code = 200 if replayed else 201
    return _v2_public(_schemas.TrailDecisionResponseV2, {"ok": True, "decision": item, "replayed": replayed})


_V2_REFRESH_FIELDS = ("workstream",)


def _v2_refresh_workstream(payload: Any) -> Optional[str]:
    """The optional ``workstream`` of a strictly validated `POST /v2/refresh` JSON object body (an empty body or
    ``null`` is not one)."""
    with _as_v2_error():
        body = _require_json_object(payload)
        if any(k not in _V2_REFRESH_FIELDS for k in body):
            raise _unprocessable(f"Unknown field; allowed: {', '.join(_V2_REFRESH_FIELDS)}.")
        return _validate_workstream_slug(body["workstream"]) if "workstream" in body else None


@router.post("/v2/refresh", status_code=202)
def v2_refresh(request: Request, payload: Any = Depends(_v2_json_body)):
    """Kick the summary drainer and, with ``workstream``, the TTL-throttled Merge Gate refresher for its open,
    unmerged remote Changes (v1 `GET /cards?workstream=` semantics). Never waits on the forge and never writes a store
    itself; ``404`` when the workstream has no live card, ``503`` when a store is unreadable.
    ``202 {summaries_kicked, gate_refresh_kicked}``."""
    _v2_query(request, ())
    workstream = _v2_refresh_workstream(payload)
    gate_kicked = False
    if workstream is not None:
        found = _v2_store(lambda: _projection_workstreams.load_views(only=workstream))
        if not found:
            raise _v2_error(404, "not_found", "No live workstream with that name.")
        gate_kicked = _repos.kick_gate_refresh_if_due(found[0][1]["gate_targets"]) is not None
    return _v2_public(_schemas.V2RefreshResponse,
                      {"summaries_kicked": _kick_summary_drainer(), "gate_refresh_kicked": gate_kicked})


@router.get("/v2/insights")
def v2_insights(request: Request):
    """Daily bucket series, the KPI tiles folded from it and phase durations for ``range=7d|30d|all`` (default
    ``30d``), optionally only the workstreams of one registered ``repo`` slug."""
    query = _v2_query(request, ("range", "repo"))
    range_key = query.get("range", _projection_insights.DEFAULT_RANGE)
    if range_key not in _projection_insights.RANGES:
        raise _v2_error(422, "invalid_request", f"range must be one of {', '.join(_projection_insights.RANGES)}.")
    try:
        payload = _v2_store(lambda: _projection_insights.insights(range_key, query.get("repo"), int(time.time() * 1000)))
    except _projection_insights.UnknownRepoError:
        raise _v2_error(422, "invalid_request", "repo must be a registered repository slug.") from None
    return _v2_public(_schemas.InsightsResponse, payload)


def _v2_attention_view(view: Any, roots: tuple[str, ...]) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(detail with unit needs and status lines, inbox refs)`` of one `workstreams.project_view` pair."""
    refs = _projection_inbox.workstream_refs(view, roots)
    return _projection_workstreams.with_attention(view[0], refs["units"]), refs


@router.get("/v2/workstreams")
def v2_workstreams(request: Request):
    """Keyset page of workstream summaries (no cards, no rounds): ``scope=global|session`` (+ ``session_id``),
    ``limit`` 1..200, ``before`` cursor, ``status`` (5-state) and ``repo`` (registered slug) filters; with
    ``scope=global``, ``focus_session`` marks each summary ``in_session``."""
    query = _v2_query(request, _projection_workstreams.LIST_PARAMS)
    registry = _v2_registry()
    try:
        parsed = _projection_workstreams.parse_list_query(query, registry)
    except ValueError as exc:
        raise _v2_error(422, "invalid_request", str(exc)) from None
    read = _v2_store(lambda: _projection_workstreams.load_scope(parsed.session_id,
                                                                focus_session=parsed.focus_session))
    roots = _projection_workstreams.host_roots(registry)
    summaries = []
    for view in read.views:
        detail, refs = _v2_attention_view(view, roots)
        member = None if read.focus is None else detail["workstream"] in read.focus.names
        summaries.append(_projection_workstreams.summary_of(detail, refs["needs"], refs["framing_need"], member))
    return _v2_public(_schemas.WorkstreamListResponse, _projection_workstreams.page_summaries(summaries, parsed))


@router.get("/v2/inbox")
def v2_inbox(request: Request):
    """Every attention item in scope (``scope=global|session`` + ``session_id``), needs-you first, with its summary
    (``summary`` equals ``GET /status`` ``attention`` for the global scope); with ``scope=global``,
    ``focus_session`` marks each item ``in_session``; ``503`` when a store is unreadable."""
    query = _v2_query(request, _projection_inbox.QUERY_PARAMS)
    try:
        scope, session_id = _projection_workstreams.parse_scope(query)
        focus = _projection_workstreams.parse_focus(query, scope)
    except ValueError as exc:
        raise _v2_error(422, "invalid_request", str(exc)) from None
    return _v2_public(_schemas.InboxResponse, _v2_store(lambda: _load_inbox(session_id, focus)))


def _load_inbox(session_id: Optional[str], focus_session: Optional[str] = None) -> dict[str, Any]:
    """The global (``session_id`` ``None``, optionally marking ``focus_session``'s items) or chat-session inbox
    from one global `workstreams.load_scope` read (memoized views, running counts, workstream-less replies and every
    audit finding, all from one `trail.db` snapshot; a session is its focus) and the harness snapshot.
    `watermark.StoreUnavailableError` (never an empty body) when `kanban.db`, `trail.db`, `config.yaml` or
    `repos.json` is unreadable or corrupt."""
    read = _projection_workstreams.load_scope(None, focus_session=session_id or focus_session)
    roots = _projection_workstreams.host_roots(_projection_repos.read_registry())
    return _projection_inbox.scope_inbox(read, session_id is not None, _projection_repos.load_repos(), roots)


@router.get("/v2/workstreams/{workstream}")
def v2_workstream_detail(workstream: str, request: Request):
    """One workstream's summary fields plus every unit's stage flow, checks, Merge Gate, rounds, panel, countersign
    and `ActionV2` list, its arenas and design actions; ``404`` when it has no live card."""
    _v2_query(request, ())
    try:
        _validators.validate_workstream_slug(workstream)
    except ValueError as exc:
        raise _v2_error(422, "invalid_request", str(exc)) from None
    found = _v2_store(lambda: _projection_workstreams.load_views(only=workstream))
    if not found:
        raise _v2_error(404, "not_found", "No live workstream with that name.")
    roots = _projection_workstreams.host_roots(_v2_registry())
    return _v2_public(_schemas.WorkstreamDetailResponse, _v2_attention_view(found[0], roots)[0])
