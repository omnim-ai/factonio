"""Arena judge resolution: cross-vendor judge model selection and spawn-time validation."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from ...config.config import (
    get_repo,
    infer_model_vendor,
    normalize_panel_entry,
    normalize_reasoning_effort,
    resolve_phase_model,
    resolve_verify_panel,
)
from ...foundation.vocabulary import ARENA_TARGETS


def _diversity_error(panel: dict[str, Any]) -> str:
    entries = panel.get("entries") or []
    vendors = panel.get("vendors") or []
    labels = ", ".join(f"{e['label']} [{e.get('vendor') or 'unknown'}]" for e in entries) or "none"
    return (
        f"Arena requires >= 2 candidate models spanning >= 2 distinct known vendor families; got "
        f"{len(entries)} candidate(s) across {len(vendors)} known vendor famil{'y' if len(vendors) == 1 else 'ies'} "
        f"({labels}; source: {panel.get('source')}). Pass candidate_models such as "
        f"['anthropic/claude-opus-4-6', 'openai/gpt-5'] or configure a verify_panel. No cards were created."
    )


def _normalize_provider(provider: Any) -> Optional[str]:
    text = str(provider or "").strip()
    return None if not text or text.lower() == "auto" else text


def _resolve_phase_judge(
    *, repo_slug: str, target: str, candidate_vendors: set[str]
) -> tuple[Optional[dict[str, Any]], str]:
    """Pick the ``<target>`` then ``verify`` phase model, preferring a vendor no candidate shares."""
    options: list[tuple[dict[str, Any], str]] = []
    for phase in (target, "verify"):
        resolved = resolve_phase_model(phase, repo_slug=repo_slug)
        if not resolved.get("model"):
            continue
        provider = _normalize_provider(resolved.get("provider"))
        model = str(resolved["model"])
        options.append((
            {
                "provider": provider,
                "model": model,
                "label": f"{provider}/{model}" if provider else model,
                "vendor": infer_model_vendor(provider, model),
                "reasoning_effort": resolved.get("reasoning_effort"),
            },
            str(resolved.get("source") or phase),
        ))
    distinct = [opt for opt in options if opt[0]["vendor"] and opt[0]["vendor"] not in candidate_vendors]
    pool = distinct or options
    if not pool:
        return None, "unset"
    return pool[0]


def _judge_non_independence_reason(
    entry: Optional[dict[str, Any]], vendor: Any, candidate_vendors: set[str]
) -> str:
    if not entry:
        return "no judge model is configured (it would run on the worker profile default)"
    if not vendor:
        return f"the vendor of judge model {entry['label']} could not be inferred"
    if vendor in candidate_vendors:
        return f"judge model {entry['label']} shares vendor family {vendor} with a candidate"
    return "a candidate's vendor family could not be inferred, so judge independence is unprovable"


def _checked_effort(raw: Any, prefix: str, suffix: str) -> Optional[str]:
    try:
        return normalize_reasoning_effort(raw)
    except ValueError as exc:
        raise ValueError(f"{prefix} {exc}{suffix}") from None


def _explicit_judge_entry(judge_model: Any) -> dict[str, Any]:
    """An explicit ``judge_model``; an invalid ``reasoning_effort`` gets its own error, before any Card exists."""
    if isinstance(judge_model, Mapping):
        _checked_effort(judge_model.get("reasoning_effort"), "judge_model", ". No cards were created.")
    entry = normalize_panel_entry(judge_model, source="override", index=0)
    if entry is None:
        raise ValueError(f"judge_model must name a model ('provider/model', 'model', or {{model: ...}}); got {judge_model!r}")
    return entry


def _saved_judge_entry(saved_judge: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The manifest's judge; its ``reasoning_effort`` is re-validated (absent in older manifests = unset)."""
    effort = _checked_effort(saved_judge.get("reasoning_effort"), "Arena manifest judge", "; refusing to spawn the judge.")
    return normalize_panel_entry(
        {"provider": saved_judge.get("provider"), "model": saved_judge.get("model"), "reasoning_effort": effort},
        source="manifest",
        index=0,
    )


def resolve_judge(
    *,
    repo_slug: str,
    target: str,
    judge_model: Any,
    candidate_vendors: set[str],
    strict_cross_vendor: bool,
    has_unknown_candidate: bool = False,
    saved_judge: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Pick the judge model and enforce (``strict``) or advise on cross-vendor independence.

    Precedence: explicit ``judge_model`` > the ``saved_judge`` persisted in the arena manifest >
    the repo/aux ``<target>`` then ``verify`` phase models. Independence is only provable when every
    candidate vendor is known, so an unknown-vendor candidate makes ``cross_vendor`` false.
    """
    entry: Optional[dict[str, Any]]
    if judge_model not in (None, "", {}):
        entry, source = _explicit_judge_entry(judge_model), "override"
    elif saved_judge and str(saved_judge.get("model") or "").strip():
        entry, source = _saved_judge_entry(saved_judge), "manifest"
    else:
        entry, source = _resolve_phase_judge(repo_slug=repo_slug, target=target, candidate_vendors=candidate_vendors)
    if entry is not None:
        provider = _normalize_provider(entry.get("provider"))
        entry = {**entry, "provider": provider, "label": f"{provider}/{entry['model']}" if provider else str(entry["model"])}

    vendor = (entry or {}).get("vendor")
    cross_vendor = bool(vendor) and vendor not in candidate_vendors and not has_unknown_candidate
    advisory: Optional[str] = None
    if not cross_vendor:
        reason = _judge_non_independence_reason(entry, vendor, candidate_vendors)
        if strict_cross_vendor:
            raise ValueError(
                f"strict_cross_vendor: {reason}; candidates span {', '.join(sorted(candidate_vendors))}. "
                "Pass a judge_model from a different vendor family. No cards were created."
            )
        advisory = f"Judge is not provably cross-vendor: {reason}."
    return {
        "provider": (entry or {}).get("provider"),
        "model": (entry or {}).get("model"),
        "label": (entry or {}).get("label"),
        "vendor": vendor,
        "source": source,
        "cross_vendor": cross_vendor,
        "advisory": advisory,
        "reasoning_effort": (entry or {}).get("reasoning_effort"),
    }


def validate_spawn_arena(
    repo_spec: str,
    *,
    target: str,
    request: str,
    candidate_models: Optional[list[Any]],
    judge_model: Any,
    strict_cross_vendor: bool,
) -> dict[str, Any]:
    """Fail closed (``ValueError``) on any invalid input before a directory or card exists."""
    canon_target = str(target or "define").strip().lower()
    if canon_target not in ARENA_TARGETS:
        raise ValueError(f"target must be one of {', '.join(ARENA_TARGETS)}; got {target!r}")
    request_text = str(request or "").strip()
    if not request_text:
        raise ValueError("request must describe the contested spec or design.")
    repo = get_repo(repo_spec)
    if repo is None:
        raise ValueError(
            f"Repository {repo_spec!r} is not registered with Factonio. "
            "Run `hermes factonio add owner/repo` or call `factonio_add_repo` first."
        )
    slug = str(repo["slug"])
    panel = resolve_verify_panel(repo_slug=slug, override=candidate_models)
    if not panel["valid"]:
        raise ValueError(_diversity_error(panel))
    candidate_vendors = {str(e["vendor"]) for e in panel["entries"] if e.get("vendor")}
    judge = resolve_judge(
        repo_slug=slug,
        target=canon_target,
        judge_model=judge_model,
        candidate_vendors=candidate_vendors,
        strict_cross_vendor=bool(strict_cross_vendor),
        has_unknown_candidate=any(not e.get("vendor") for e in panel["entries"]),
    )
    return {
        "target": canon_target,
        "request": request_text,
        "repo": repo,
        "slug": slug,
        "panel": panel,
        "judge": judge,
    }
