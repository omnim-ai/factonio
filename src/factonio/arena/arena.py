"""Opt-in `/arena` mode: competing Definition or Design candidates plus a cross-vendor judge.

`spawn_arena` fans one isolated candidate card out per member of a multi-vendor model panel
(reusing `config.resolve_verify_panel`), each writing only inside its own
`runs/<workstream>/arena/<arena_id>/candidates/<slot>/` directory, and a dependent judge card that
hand-grafts the canonical `spec.md` (+ `holdout/`) or `design/` from every candidate.
`evaluate_arena` reports progress from a read-only `kanban.db` connection plus on-disk artifacts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import shutil
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from ..config.config import (
    PLUGIN_ID,
    WORKER_PROFILE,
    design_dir_path,
    get_repo,
    get_root_hermes_home_path,
    holdout_dir_path,
    infer_model_vendor,
    normalize_panel_entry,
    normalize_reasoning_effort,
    resolve_phase_model,
    resolve_verify_panel,
    run_data_dir,
    single_line,
    spec_file_path,
)
from ..foundation.store_kanban import (
    auto_subscribe_task,
    create_workstream_task,
    open_kanban_ro,
    resolve_calling_session_id,
    resolve_kanban_db_path,
)
from ..trail import contains_holdout_reference, record_transition
from ..foundation.validators import ARENA_ID_RE as ARENA_ID_RE  # public re-export
from ..foundation.validators import SLUG_RE, make_workstream, safe_workstream_dirname, stamp_token, validate_workstream_slug
from ..foundation.vocabulary import ARENA_TARGETS as ARENA_TARGETS  # public re-export

logger = logging.getLogger("factonio.arena")

MANIFEST_NAME = "manifest.json"
_DONE = "done"
_STUCK = frozenset({"blocked", "triage"})
# Terminal non-done candidate states: cards gone from the board vs. cards that ended without output.
_GONE = frozenset({"missing", "archived"})
_FAILED = frozenset({"failed", "cancelled"})
_SLOT_SAFE_RE = SLUG_RE


def _runs_root() -> Path:
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "runs"


def _safe_workstream(workstream: str) -> str:
    return safe_workstream_dirname(workstream)


def _optional_workstream(workstream: Any) -> Optional[str]:
    """``None`` for an omitted (``None`` / ``""``) workstream, else the exact `validate_workstream_slug` value (never stripped:
    a padded or newline-carrying workstream raises ``ValueError``)."""
    return None if workstream is None or workstream == "" else validate_workstream_slug(workstream)


def _optional_arena_id(arena_id: Any) -> Optional[str]:
    """``None`` for an omitted arena id, else the exact ``ar_<hex>`` id (never stripped); ``ValueError`` otherwise."""
    if arena_id is None or arena_id == "":
        return None
    if not isinstance(arena_id, str) or not ARENA_ID_RE.fullmatch(arena_id):
        raise ValueError(f"Invalid arena_id {arena_id!r} (expected ar_<hex>).")
    return arena_id


def _arena_dir(workstream: str, arena_id: str) -> Path:
    return run_data_dir(workstream) / "arena" / arena_id


def _stamp(arena_id: str, *, role: str, target: str, vendor: Any, model: Any, slot: Optional[str] = None) -> str:
    slot_part = f", slot=`{stamp_token(slot, 'unknown')}`" if slot else ""
    return (
        f"- Arena: `{arena_id}` (role=`{role}`, target=`{target}`{slot_part}, "
        f"vendor=`{stamp_token(vendor, 'unknown')}`, model=`{stamp_token(model, 'unset')}`)\n"
    )


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n"
    _write_bytes_atomic(path, text.encode("utf-8"))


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


def _resolve_judge(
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


_MANIFEST_JUDGE_KEYS = ("provider", "model", "label", "vendor", "source", "cross_vendor", "reasoning_effort")


def _slot_name(index: int, vendor: Optional[str]) -> str:
    tail = _SLOT_SAFE_RE.sub("-", str(vendor or "unknown").lower()).strip("-") or "unknown"
    return f"c{index}-{tail}"


def _candidate_body(
    *,
    target: str,
    arena_id: str,
    cand: dict[str, Any],
    full_repo: str,
    repo_path: str,
    workstream: str,
    arena_dir: Path,
    request: str,
    canonical_spec: Path,
) -> str:
    stamp = _stamp(arena_id, role="candidate", target=target, slot=cand["slot"], vendor=cand["vendor"], model=cand["label"])
    isolation = (
        f"## Arena Isolation\n"
        f"You are one independent candidate in an opt-in arena. Write ONLY inside `{cand['dir']}`. Do not read, "
        f"wait for, or coordinate with other candidates under `{arena_dir / 'candidates'}`, and do not write the "
        f"canonical artifact: a separate cross-vendor judge synthesizes every candidate after you finish. "
        f"Record `arena_id: {arena_id}` and `slot: {cand['slot']}` in completion metadata.\n\n"
    )
    if target == "define":
        return (
            f"## Factonio Arena Candidate Card (define)\n"
            f"- Repository: `{full_repo}` (`{repo_path}`)\n"
            f"- Workstream: `{workstream}`\n"
            f"{stamp}"
            f"- Candidate spec output path: `{cand['spec_path']}`\n"
            f"- Candidate hidden holdout directory: `{cand['holdout_dir']}`\n\n"
            f"## Request\n{request}\n\n"
            f"{isolation}"
            f"## Instructions\n"
            f"Follow the preloaded `factonio:define` skill. Inspect the repository at `{repo_path}`, write "
            f"`{cand['spec_path']}` (goals, acceptance criteria, technical approach, and parallel task DAG), and write "
            f"hidden black-box verification scenarios under `{cand['holdout_dir']}` (never referenced inside the spec). "
            f"Do not write `{canonical_spec}`.\n"
        )
    return (
        f"## Factonio Arena Candidate Card (design)\n"
        f"- Repository: `{full_repo}` (`{repo_path}`)\n"
        f"- Workstream: `{workstream}`\n"
        f"{stamp}"
        f"- Spec: `{canonical_spec}`\n"
        f"- Candidate design output directory: `{cand['design_dir']}`\n"
        f"- Design provider: `hermes` (pure-Hermes prototyping on this candidate's own model, so every vendor "
        f"designs independently)\n\n"
        f"## Design Brief\n{request}\n\n"
        f"## Information Barrier\n"
        f"Read only the repository and `{canonical_spec}`. Do not search for or read any `holdout/` files.\n\n"
        f"{isolation}"
        f"## Instructions\n"
        f"Follow the preloaded `factonio:design` skill using provider `hermes`. Write `{cand['design_dir']}/DESIGN.md` "
        f"plus self-contained static HTML previews and rendered screenshots under `{cand['design_dir']}`. "
        f"Do not edit repository production code or open a PR from this card.\n"
    )


def _judge_body(
    *,
    target: str,
    arena_id: str,
    judge: dict[str, Any],
    candidates: list[dict[str, Any]],
    full_repo: str,
    repo_path: str,
    workstream: str,
    manifest_path: Path,
    request: str,
    canonical_spec: Path,
    canonical_holdout: Optional[Path],
    canonical_design: Optional[Path],
) -> str:
    stamp = _stamp(arena_id, role="judge", target=target, vendor=judge.get("vendor"), model=judge.get("label"))
    lines = []
    for cand in candidates:
        if target == "define":
            artifacts = f"spec `{cand['spec_path']}`, holdout `{cand['holdout_dir']}`"
        else:
            artifacts = f"design `{cand['design_dir']}`"
        lines.append(
            f"- `{cand['slot']}` (vendor `{stamp_token(cand['vendor'], 'unknown')}`, model "
            f"`{stamp_token(cand['label'], 'unset')}`, card `{cand['task_id']}`): {artifacts}"
        )
    if target == "define":
        outputs = (
            f"- Canonical spec output path: `{canonical_spec}`\n"
            f"- Canonical hidden holdout directory: `{canonical_holdout}`\n"
        )
        canonical = f"`{canonical_spec}` (and the merged hidden scenarios under `{canonical_holdout}`, never referenced or quoted inside `spec.md`)"
        skill = "factonio:define"
        switcher = ""
        barrier = ""
        canonical_path = str(canonical_spec)
    else:
        outputs = (
            f"- Spec: `{canonical_spec}`\n- Canonical design output directory: `{canonical_design}`\n"
            f"- Design provider: `hermes` (pure-Hermes synthesis on this judge's own model)\n"
        )
        canonical = f"`{canonical_design}/DESIGN.md` (with rendered screenshots under `{canonical_design}`)"
        switcher = (
            f"   - Emit `{canonical_design}/preview.html` as ONE self-contained zero-build static HTML variant switcher "
            f"(pure HTML/CSS with inline vanilla JS; no external assets, CDN, or build step) that lets the reviewer "
            f"toggle between every competing candidate (Candidate A / Candidate B / ..., labeled by slot and vendor), "
            f"the grafted Synthesis, and a side-by-side comparison in one view, alongside `DESIGN.md`.\n"
        )
        skill = "factonio:design"
        barrier = (
            f"## Information Barrier\n"
            f"Read only the repository, `{canonical_spec}`, and the candidate design directories above. "
            f"Do not search for or read any `holdout/` files.\n\n"
        )
        canonical_path = str(canonical_design)
    return (
        f"## Factonio Arena Judge Card ({target} synthesis)\n"
        f"- Repository: `{full_repo}` (`{repo_path}`)\n"
        f"- Workstream: `{workstream}`\n"
        f"{stamp}"
        f"- Arena manifest: `{manifest_path}`\n"
        f"{outputs}\n"
        f"## Candidates\n" + "\n".join(lines) + "\n\n"
        f"## Request\n{request}\n\n"
        f"{barrier}"
        f"## Hand-Grafted Synthesis\n"
        f"Follow the preloaded `{skill}` skill as the independent cross-vendor judge. Do not pick one candidate "
        f"wholesale and do not concatenate them.\n"
        f"1. Read every candidate artifact listed above in full.\n"
        f"2. For EVERY candidate, cite at least one concrete strength and one concrete risk (slot + section).\n"
        f"3. Hand-graft the canonical artifact section by section from the strongest candidate material, and "
        f"reconcile conflicts explicitly instead of averaging them.\n"
        f"4. Write {canonical}, ending with an `## Arena Synthesis` section that lists each candidate's strengths "
        f"and risks and which candidate every grafted section came from.\n"
        f"{switcher}"
        f"5. Log the outcome with `factonio_log_decision` (decision `arena_synthesis`, phase `{target}`, workstream "
        f"`{workstream}`, result `synthesized`, evidence: `arena_id`, `candidates`, `grafted_from`, `strengths`, "
        f"`risks`, `canonical_path`).\n"
        f"6. Complete with metadata `arena_id: {arena_id}`, `canonical_path: {canonical_path}`, and the "
        f"`arena_synthesis` decision id.\n"
    )


def _create_judge_card(
    conn: Any,
    *,
    target: str,
    arena_id: str,
    judge: dict[str, Any],
    candidates: list[dict[str, Any]],
    repo: dict[str, Any],
    workstream: str,
    manifest_path: Path,
    request: str,
    short_title: str,
    session_id: Optional[str],
    board: Optional[str],
) -> str:
    canonical_spec = spec_file_path(workstream)
    body = _judge_body(
        target=target,
        arena_id=arena_id,
        judge=judge,
        candidates=candidates,
        full_repo=str(repo["repo"]),
        repo_path=str(repo["path"]),
        workstream=workstream,
        manifest_path=manifest_path,
        request=request,
        canonical_spec=canonical_spec,
        canonical_holdout=holdout_dir_path(workstream) if target == "define" else None,
        canonical_design=design_dir_path(workstream) if target == "design" else None,
    )
    return create_workstream_task(
        conn,
        title=f"[{target}] [arena:judge] {short_title}"[:120],
        body=body,
        assignee=WORKER_PROFILE,
        created_by=PLUGIN_ID,
        workspace_kind="dir",
        workspace_path=str(repo["path"]),
        project_id="",
        workstream=workstream,
        parents=[c["task_id"] for c in candidates],
        idempotency_key=f"arena:{arena_id}:judge",
        skills=[f"factonio:{target}"],
        model_override=judge.get("model") or None,
        provider_override=judge.get("provider") or None,
        reasoning_effort=judge.get("reasoning_effort"),
        goal_mode=True,
        session_id=session_id,
        board=board,
        completion_contract="local-only",
    )


def _canonical_artifact_path(workstream: str, target: str) -> Path:
    runs = _runs_root() / _safe_workstream(workstream)
    return runs / "spec.md" if target == "define" else runs / "design" / "DESIGN.md"


def _sha256(path: Path) -> Optional[str]:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _canonical_baseline(path: Path) -> dict[str, Any]:
    """Pre-arena state of the canonical artifact, so a stale pre-existing file never reads as synthesized."""
    try:
        st = path.stat()
    except OSError:
        return {"existed": False, "size": None, "mtime_ns": None, "sha256": None}
    if not path.is_file():
        return {"existed": False, "size": None, "mtime_ns": None, "sha256": None}
    return {"existed": True, "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns), "sha256": _sha256(path)}


def _validate_spawn_arena(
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
    judge = _resolve_judge(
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


def _arena_canonical(workstream: str, canon_target: str) -> dict[str, Any]:
    canonical: dict[str, Any] = {"spec_path": str(spec_file_path(workstream))}
    if canon_target == "define":
        canonical["holdout_dir"] = str(holdout_dir_path(workstream))
    else:
        canonical["design_dir"] = str(design_dir_path(workstream))
    return canonical


def _prepare_candidate_slots(entries: list[dict[str, Any]], arena_dir: Path, canon_target: str) -> list[dict[str, Any]]:
    """Create each candidate's isolated slot directory and return its manifest entry."""
    candidates: list[dict[str, Any]] = []
    for idx, entry in enumerate(entries, start=1):
        slot = _slot_name(idx, entry.get("vendor"))
        slot_dir = arena_dir / "candidates" / slot
        cand: dict[str, Any] = {
            "slot": slot,
            "vendor": entry.get("vendor"),
            "provider": entry.get("provider"),
            "model": entry["model"],
            "label": entry["label"],
            "reasoning_effort": entry.get("reasoning_effort"),
            "dir": str(slot_dir),
        }
        if canon_target == "define":
            cand["spec_path"] = str(slot_dir / "spec.md")
            cand["holdout_dir"] = str(slot_dir / "holdout")
            (slot_dir / "holdout").mkdir(parents=True, exist_ok=True)
        else:
            cand["design_dir"] = str(slot_dir / "design")
            (slot_dir / "design").mkdir(parents=True, exist_ok=True)
        candidates.append(cand)
    return candidates


def _commit_arena_spawn(
    conn: Any,
    *,
    spec: dict[str, Any],
    candidates: list[dict[str, Any]],
    workstream: str,
    arena_id: str,
    arena_dir: Path,
    manifest_path: Path,
    short_title: str,
    parents: list[str],
    auto_judge: bool,
    session_id: Optional[str],
    board: Optional[str],
    manifest_extra: dict[str, Any],
) -> dict[str, Any]:
    """Create every candidate card, the optional judge card, and the manifest inside one transaction."""
    canon_target = spec["target"]
    repo = spec["repo"]
    judge = spec["judge"]
    repo_path = str(repo["path"])
    canonical_spec = spec_file_path(workstream)
    for cand in candidates:
        body = _candidate_body(
            target=canon_target,
            arena_id=arena_id,
            cand=cand,
            full_repo=str(repo["repo"]),
            repo_path=repo_path,
            workstream=workstream,
            arena_dir=arena_dir,
            request=spec["request"],
            canonical_spec=canonical_spec,
        )
        vendor_tag = stamp_token(cand["vendor"], "unknown")
        cand["task_id"] = create_workstream_task(
            conn,
            title=f"[{canon_target}] [arena:{vendor_tag}] {short_title}"[:120],
            body=body,
            assignee=WORKER_PROFILE,
            created_by=PLUGIN_ID,
            workspace_kind="dir",
            workspace_path=repo_path,
            project_id="",
            workstream=workstream,
            parents=list(parents),
            idempotency_key=f"arena:{arena_id}:{cand['slot']}",
            skills=[f"factonio:{canon_target}"],
            model_override=cand["model"],
            provider_override=cand.get("provider") or None,
            reasoning_effort=cand["reasoning_effort"],
            goal_mode=True,
            session_id=session_id,
            board=board,
            completion_contract="local-only",
        )
    judge_task_id: Optional[str] = None
    if auto_judge:
        judge_task_id = _create_judge_card(
            conn,
            target=canon_target,
            arena_id=arena_id,
            judge=judge,
            candidates=candidates,
            repo=repo,
            workstream=workstream,
            manifest_path=manifest_path,
            request=spec["request"],
            short_title=short_title,
            session_id=session_id,
            board=board,
        )
    judge_info = {k: judge[k] for k in _MANIFEST_JUDGE_KEYS}
    judge_info["task_id"] = judge_task_id
    panel = spec["panel"]
    manifest = {
        "arena_id": arena_id,
        "workstream": workstream,
        "repo": str(repo["repo"]),
        "repo_slug": spec["slug"],
        "target": canon_target,
        "title": short_title,
        "request": spec["request"],
        "created_at": manifest_extra["created_at_ns"] // 1_000_000_000,
        "created_at_ns": manifest_extra["created_at_ns"],
        "panel_source": panel["source"],
        "vendors": list(panel["vendors"]),
        "strict_cross_vendor": manifest_extra["strict_cross_vendor"],
        "parents": list(parents),
        "candidates": candidates,
        "judge": judge_info,
        "canonical": manifest_extra["canonical"],
        "canonical_baseline": manifest_extra["canonical_baseline"],
        "advisories": manifest_extra["advisories"],
    }
    _write_json_atomic(manifest_path, manifest)
    return judge_info


def _subscribe_arena_tasks(conn: Any, task_ids: list[str], session_id: Optional[str]) -> bool:
    all_subscribed = True
    for task_id in task_ids:
        all_subscribed = auto_subscribe_task(conn, task_id, session_id=session_id) and all_subscribed
    return all_subscribed


# Observers of newly created Arena cards (e.g. the opt-in `factonio_summary` hooks). Each receives
# ``{"repo_slug", "workstream", "new_workstream", "target", "title", "request", "cards": [(task_id, role), ...]}``
# after the cards are committed; an observer failure never affects the Arena.
SpawnListener = Callable[[dict[str, Any]], None]  # also the `add_evaluate_listener` observer type
_SPAWN_LISTENERS: list[SpawnListener] = []


def add_spawn_listener(listener: SpawnListener) -> None:
    """Register ``listener`` once for every committed Arena candidate / judge card spawn."""
    if listener not in _SPAWN_LISTENERS:
        _SPAWN_LISTENERS.append(listener)


def _notify_spawned(event: dict[str, Any]) -> None:
    _notify(_SPAWN_LISTENERS, event)


def _notify(listeners: list[SpawnListener], event: dict[str, Any]) -> None:
    for listener in list(listeners):
        try:
            listener(event)
        except Exception as exc:
            logger.debug("arena listener %r failed: %s", listener, exc)


# Observers of every `evaluate_arena` outcome (e.g. the opt-in `factonio_summary` hooks). Each receives the
# path-free, holdout-scrubbed Dashboard projection (`_public_summary`) plus ``repo_slug``; read-only
# Dashboard polling (`evaluate_arena_public`) never notifies, and an observer failure never affects the Arena.
_EVALUATE_LISTENERS: list[SpawnListener] = []


def add_evaluate_listener(listener: SpawnListener) -> None:
    """Register ``listener`` once for every `evaluate_arena` result."""
    if listener not in _EVALUATE_LISTENERS:
        _EVALUATE_LISTENERS.append(listener)


def _notify_evaluated(
    manifest: dict[str, Any], tasks: dict[str, dict[str, Any]], judge_rows: list[dict[str, Any]], db_error: Optional[str]
) -> None:
    if not _EVALUATE_LISTENERS:
        return
    try:
        state = _evaluate_manifest_state(manifest, tasks, judge_rows, db_error, include_paths=False)
        event = {**_public_summary(manifest, state), "repo_slug": _scrub(manifest.get("repo_slug"))}
    except _MANIFEST_ERRORS as exc:
        logger.debug("arena evaluate listeners skipped: %s", exc)
        return
    _notify(_EVALUATE_LISTENERS, event)


def spawn_arena(
    repo_spec: str,
    workstream: Optional[str],
    request: str,
    *,
    target: str = "define",
    title: Optional[str] = None,
    candidate_models: Optional[list[Any]] = None,
    judge_model: Any = None,
    auto_judge: bool = True,
    strict_cross_vendor: bool = False,
    parents: Optional[list[str]] = None,
    session_id: Optional[str] = None,
    board: Optional[str] = None,
) -> dict[str, Any]:
    """Fan out competing ``define`` or ``design`` candidates across vendors plus a dependent judge.

    Fails closed with ``ValueError`` before any directory or card is created when ``target`` is
    unknown, the repo is unregistered, the candidate panel has fewer than 2 members across 2
    distinct known vendor families, or ``strict_cross_vendor`` and the judge is not provably from
    another vendor family. ``workstream`` may be empty to derive a new workstream.
    """
    from hermes_cli.kanban_db_connect import connect_closing

    workstream = _optional_workstream(workstream)
    spec = _validate_spawn_arena(
        repo_spec,
        target=target,
        request=request,
        candidate_models=candidate_models,
        judge_model=judge_model,
        strict_cross_vendor=strict_cross_vendor,
    )
    canon_target, request_text, repo, slug = spec["target"], spec["request"], spec["repo"], spec["slug"]
    panel, judge = spec["panel"], spec["judge"]

    short_title = single_line(title or request_text.splitlines()[0])[:72].strip() or "arena"
    workstream_arg = workstream
    workstream = workstream or validate_workstream_slug(make_workstream(slug, label=short_title))
    arena_id = f"ar_{uuid.uuid4().hex[:10]}"
    arena_dir = _arena_dir(workstream, arena_id)
    manifest_path = arena_dir / MANIFEST_NAME
    full_repo = str(repo["repo"])

    created_at_ns = time.time_ns()
    canonical = _arena_canonical(workstream, canon_target)
    canonical_baseline = _canonical_baseline(_canonical_artifact_path(workstream, canon_target))

    advisories = list(panel.get("advisories") or [])
    if judge.get("advisory"):
        advisories.append(judge["advisory"])

    from hermes_cli.kanban_db_connect import write_txn

    effective_session_id = resolve_calling_session_id(session_id)
    candidates: list[dict[str, Any]] = []
    committed = False
    try:
        candidates = _prepare_candidate_slots(panel["entries"], arena_dir, canon_target)
        with connect_closing(board=board) as conn:
            # One outer transaction: a failure on any card, or on the manifest write, rolls back
            # every card so the dispatcher never sees a partial arena.
            with write_txn(conn):
                judge_info = _commit_arena_spawn(
                    conn,
                    spec=spec,
                    candidates=candidates,
                    workstream=workstream,
                    arena_id=arena_id,
                    arena_dir=arena_dir,
                    manifest_path=manifest_path,
                    short_title=short_title,
                    parents=list(parents or []),
                    auto_judge=auto_judge,
                    session_id=effective_session_id,
                    board=board,
                    manifest_extra={
                        "created_at_ns": created_at_ns,
                        "strict_cross_vendor": bool(strict_cross_vendor),
                        "canonical": canonical,
                        "canonical_baseline": canonical_baseline,
                        "advisories": advisories,
                    },
                )
            committed = True
            judge_task_id = judge_info["task_id"]
            # Notify subscriptions open their own (non-nestable) write transaction, so they run
            # after the cards are committed; a failed subscription only reports subscribed=false.
            all_subscribed = _subscribe_arena_tasks(
                conn,
                [c["task_id"] for c in candidates] + ([judge_task_id] if judge_task_id else []),
                effective_session_id,
            )
    except BaseException:
        if not committed:
            shutil.rmtree(arena_dir, ignore_errors=True)
        raise

    record_transition(
        "spawn_arena",
        workstream=workstream,
        repo_slug=slug,
        phase=canon_target,
        card_id=judge_task_id or candidates[0]["task_id"],
        why=f"Arena {arena_id} ({canon_target}) across {', '.join(panel['vendors'])}: {short_title}",
        evidence={
            "arena_id": arena_id,
            "target": canon_target,
            "candidates": [{k: c.get(k) for k in ("slot", "vendor", "model", "task_id")} for c in candidates],
            "candidate_task_ids": [c["task_id"] for c in candidates],
            "judge_task_id": judge_task_id,
            "judge_vendor": judge.get("vendor"),
            "judge_model": judge.get("label"),
            "judge_cross_vendor": judge["cross_vendor"],
            "strict_cross_vendor": bool(strict_cross_vendor),
            "panel_source": panel["source"],
        },
        result="spawned",
    )
    _notify_spawned({
        "repo_slug": slug, "workstream": workstream, "new_workstream": not str(workstream_arg or "").strip(),
        "target": canon_target, "title": short_title, "request": request_text,
        "cards": [(c["task_id"], f"arena candidate ({c.get('vendor') or 'unknown'})") for c in candidates]
        + ([(judge_task_id, "arena judge")] if judge_task_id else []),
    })

    return {
        "ok": True,
        "arena_id": arena_id,
        "workstream": workstream,
        "repo": full_repo,
        "repo_slug": slug,
        "target": canon_target,
        "arena_dir": str(arena_dir),
        "manifest_path": str(manifest_path),
        "candidates": candidates,
        "candidate_task_ids": [c["task_id"] for c in candidates],
        "judge": judge_info,
        "judge_task_id": judge_task_id,
        "canonical": canonical,
        "vendors": list(panel["vendors"]),
        "panel_source": panel["source"],
        "advisories": advisories,
        "subscribed": bool(all_subscribed),
    }


# --- read-only evaluation ---------------------------------------------------------------------


def _load_manifest(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("arena_id"):
        return None
    if "workstream" not in data and "tenant" in data:  # pre-rename manifest: read its Workstream under canonical key
        data["workstream"] = data.pop("tenant")
    return data


def _find_manifest_by_id(root: Path, arena_id: str, workstream: Optional[str]) -> tuple[Optional[Path], Optional[str]]:
    if not ARENA_ID_RE.match(arena_id):
        return None, f"Invalid arena_id {arena_id!r} (expected ar_<hex>)."
    workstreams = [_safe_workstream(workstream)] if workstream else sorted(p.name for p in root.glob("*") if p.is_dir())
    for name in workstreams:
        path = root / name / "arena" / arena_id / MANIFEST_NAME
        if path.is_file():
            return path, None
    return None, f"No arena found for {arena_id}."


def _find_newest_workstream_manifest(root: Path, workstream: str) -> tuple[Optional[Path], Optional[str]]:
    newest: Optional[tuple[tuple[int, int, str], Path]] = None
    for path in (root / _safe_workstream(workstream) / "arena").glob(f"ar_*/{MANIFEST_NAME}"):
        data = _load_manifest(path)
        if data is None:
            continue
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        key = (_created_ns(data), int(mtime_ns), str(data.get("arena_id")))
        if newest is None or key > newest[0]:
            newest = (key, path)
    if newest is None:
        return None, f"No arena found for workstream={workstream}."
    return newest[1], None


def _find_manifest(arena_id: Optional[str], workstream: Optional[str]) -> tuple[Optional[Path], Optional[str]]:
    """Locate a manifest by id (optionally within a workstream) or the newest one for a workstream."""
    root = _runs_root()
    if arena_id:
        return _find_manifest_by_id(root, arena_id, workstream)
    if not workstream:
        return None, "Pass arena_id and/or workstream to select an arena."
    return _find_newest_workstream_manifest(root, workstream)


def _manifest_candidates(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Candidate entries of a manifest; a present non-list ``candidates`` is malformed (``ValueError``)."""
    raw = manifest.get("candidates")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("Arena manifest candidates must be a list.")
    return [c for c in raw if isinstance(c, dict)]


def _created_ns(manifest: dict[str, Any]) -> int:
    for key, scale in (("created_at_ns", 1), ("created_at", 1_000_000_000)):
        raw = manifest.get(key)
        if isinstance(raw, bool) or (isinstance(raw, float) and not math.isfinite(raw)):
            continue
        try:
            value = int(raw or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if value > 0:
            return value * scale
    return 0


def _read_tasks(db_path: Path, ids: list[str], arena_id: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], Optional[str]]:
    """``(tasks_by_id, judge_cards, error)`` from a ``mode=ro`` connection (never creates or writes)."""
    try:
        conn = open_kanban_ro(db_path)
    except sqlite3.Error as exc:
        return {}, [], f"kanban.db unreadable: {exc}"
    if conn is None:
        return {}, [], f"kanban.db not found at {db_path}"
    try:
        cols = "id, title, status, created_at, completed_at, model_override"
        rows: list[Any] = []
        if ids:
            marks = ",".join("?" for _ in ids)
            rows = conn.execute(f"SELECT {cols} FROM tasks WHERE id IN ({marks})", ids).fetchall()
        judges = conn.execute(
            f"SELECT {cols} FROM tasks WHERE body LIKE ? AND status != 'archived' ORDER BY created_at, rowid",
            (f"%- Arena: `{arena_id}` (role=`judge`%",),
        ).fetchall()
    except sqlite3.Error as exc:
        return {}, [], f"kanban.db unreadable: {exc}"
    finally:
        conn.close()
    return {str(r["id"]): dict(r) for r in rows}, [dict(r) for r in judges], None


def _file_info(path: Path) -> dict[str, Any]:
    try:
        st = path.stat()
        exists = path.is_file()
        size = int(st.st_size) if exists else 0
    except OSError:
        exists, size = False, 0
    return {"path": str(path), "exists": exists, "size_bytes": size}


def _canonical_changed(path: Path, manifest: dict[str, Any]) -> bool:
    """True when the canonical artifact was written after the arena was spawned."""
    raw = manifest.get("canonical_baseline")
    baseline: dict[str, Any] = raw if isinstance(raw, dict) else {}
    try:
        mtime_ns = int(path.stat().st_mtime_ns)
    except OSError:
        return False
    digest = _sha256(path)
    if digest is None:
        # An unreadable canonical artifact cannot prove it was synthesized; fail closed.
        return False
    if baseline and not baseline.get("existed"):
        return True
    if baseline.get("sha256") and digest != baseline["sha256"]:
        return True
    return mtime_ns > max(int(baseline.get("mtime_ns") or 0), _created_ns(manifest))


def _count_files(directory: Path) -> int:
    try:
        return sum(1 for p in directory.rglob("*") if p.is_file())
    except OSError:
        return 0


def _candidate_state(
    c: dict[str, Any],
    tasks_by_id: dict[str, dict[str, Any]],
    target: str,
    advisories: list[str],
    *,
    include_paths: bool,
) -> dict[str, Any]:
    task = tasks_by_id.get(str(c.get("task_id") or ""))
    status = str(task["status"]) if task else "missing"
    extra: dict[str, Any] = {}
    if target == "define":
        artifact = _file_info(Path(str(c.get("spec_path") or Path(str(c.get("dir"))) / "spec.md")))
        if include_paths:
            extra["holdout_files"] = _count_files(Path(str(c.get("holdout_dir") or Path(str(c.get("dir"))) / "holdout")))
    else:
        artifact = _file_info(Path(str(c.get("design_dir") or Path(str(c.get("dir"))) / "design")) / "DESIGN.md")
    has_artifact = artifact["exists"] and artifact["size_bytes"] > 0
    if status == "missing":
        advisories.append(f"Candidate {c.get('slot')} card {c.get('task_id')} is missing from kanban.db.")
    elif status in _GONE:
        advisories.append(f"Candidate {c.get('slot')} card {c.get('task_id')} is {status}; the arena cannot be synthesized without it.")
    elif status in _FAILED:
        advisories.append(f"Candidate {c.get('slot')} card {c.get('task_id')} ended {status}; re-run or replace it before synthesis.")
    elif status == _DONE and not has_artifact:
        where = f" {artifact['path']}" if include_paths else ""
        advisories.append(f"Candidate {c.get('slot')} is done but its artifact{where} is missing or empty.")
    entry: dict[str, Any] = {
        "slot": c.get("slot"),
        "vendor": c.get("vendor"),
        "model": c.get("label") or c.get("model"),
        "task_id": c.get("task_id"),
        "status": status,
    }
    if include_paths:
        entry["artifact"] = artifact
    entry["artifact_ready"] = bool(status == _DONE and has_artifact)
    entry.update(extra)
    return entry


def _judge_state(
    judge_row: Optional[dict[str, Any]],
    manifest_judge: dict[str, Any],
    advisories: list[str],
) -> Optional[dict[str, Any]]:
    if judge_row is not None:
        same = manifest_judge.get("task_id") == judge_row["id"]
        return {
            "task_id": judge_row["id"],
            "status": str(judge_row.get("status") or "unknown"),
            "vendor": manifest_judge.get("vendor") if same else None,
            "model": (manifest_judge.get("label") or manifest_judge.get("model")) if same else judge_row.get("model_override"),
            "cross_vendor": manifest_judge.get("cross_vendor") if same else None,
        }
    if manifest_judge.get("task_id"):
        advisories.append(f"Judge card {manifest_judge['task_id']} is missing from kanban.db.")
    return None


def _arena_status(
    candidates: list[dict[str, Any]],
    judge_out: Optional[dict[str, Any]],
    *,
    synthesized: bool,
    all_present: bool,
    db_error: Optional[str],
    any_failed: bool,
    judge_failed: bool,
    judge_done: bool,
    ready: bool,
) -> str:
    if synthesized:
        return "synthesized"
    if not all_present or db_error:
        return "degraded"
    if any_failed or judge_failed:
        return "needs_attention"
    if any(c["status"] in _STUCK for c in candidates) or (judge_out and judge_out["status"] in _STUCK):
        return "blocked"
    if judge_done:
        return "needs_attention"
    if not all(c["status"] == _DONE for c in candidates):
        return "candidates_in_progress"
    if not ready:
        return "needs_attention"
    if judge_out:
        return "judging"
    return "ready_for_synthesis"


def _evaluate_manifest_state(
    manifest: dict[str, Any],
    tasks_by_id: dict[str, dict[str, Any]],
    judge_rows: list[dict[str, Any]],
    db_error: Optional[str],
    *,
    include_paths: bool,
) -> dict[str, Any]:
    """Pure arena status/synthesis calculation shared by `evaluate_arena` and `list_arena_summaries`.

    With ``include_paths=False`` the result carries no filesystem path, holdout file count, or
    path-bearing advisory, so it is safe for Dashboard payloads.
    """
    target = str(manifest.get("target") or "define")
    arena_workstream = str(manifest.get("workstream") or "")
    cand_meta = _manifest_candidates(manifest)
    advisories: list[str] = [db_error] if db_error else []

    candidates: list[dict[str, Any]] = [
        _candidate_state(c, tasks_by_id, target, advisories, include_paths=include_paths) for c in cand_meta
    ]

    raw_judge = manifest.get("judge")
    manifest_judge: dict[str, Any] = raw_judge if isinstance(raw_judge, dict) else {}
    judge_row: Optional[dict[str, Any]] = next((r for r in judge_rows if r["id"] == manifest_judge.get("task_id")), None)
    judge_row = judge_row or (judge_rows[-1] if judge_rows else None)

    all_present = bool(cand_meta) and all(c["status"] not in _GONE for c in candidates)
    any_failed = any(c["status"] in _FAILED for c in candidates)

    judge_out = _judge_state(judge_row, manifest_judge, advisories)

    canonical_path = _canonical_artifact_path(arena_workstream, target)
    canonical_info = _file_info(canonical_path)
    canonical_exists = bool(canonical_info["exists"] and canonical_info["size_bytes"] > 0)
    canonical_fresh = canonical_exists and _canonical_changed(canonical_path, manifest)
    canonical_where = f" {canonical_info['path']}" if include_paths else ""

    ready = bool(candidates) and all(c["artifact_ready"] for c in candidates)
    judge_done = bool(judge_out and judge_out["status"] == _DONE)
    synthesized = bool(ready and all_present and not any_failed and not db_error and judge_done and canonical_fresh)
    if judge_done and not synthesized:
        if not (ready and all_present and not any_failed):
            advisories.append("Judge is done but not every candidate finished with a non-empty artifact; the synthesis is not trusted.")
        if not canonical_exists:
            advisories.append(f"Judge is done but the canonical artifact{canonical_where} is missing or empty.")
        elif not canonical_fresh:
            advisories.append(
                f"Judge is done but the canonical artifact{canonical_where} is unchanged since before the arena was spawned."
            )

    judge_failed = bool(judge_out and judge_out["status"] in _FAILED)
    if judge_out is not None and judge_failed:
        advisories.append(
            f"Judge card {judge_out['task_id']} ended in terminal state '{judge_out['status']}'; "
            "re-run or replace it before synthesis."
        )

    status = _arena_status(
        candidates,
        judge_out,
        synthesized=synthesized,
        all_present=all_present,
        db_error=db_error,
        any_failed=any_failed,
        judge_failed=judge_failed,
        judge_done=judge_done,
        ready=ready,
    )

    state: dict[str, Any] = {
        "status": status,
        "candidates": candidates,
        "judge": judge_out,
        "ready_for_synthesis": ready,
        "synthesized": synthesized,
        "canonical_artifact_exists": canonical_exists,
        "advisories": advisories,
    }
    if include_paths:
        state["canonical_artifact"] = canonical_info
    return state


def _spawn_judge_card_txn(
    manifest: dict[str, Any],
    manifest_path: Path,
    *,
    aid: str,
    target: str,
    judge: dict[str, Any],
    cand_meta: list[dict[str, Any]],
    repo: dict[str, Any],
    arena_workstream: str,
    effective_strict: bool,
    session_id: Optional[str],
    board: Optional[str],
) -> tuple[Any, Any, bool, Optional[dict[str, Any]]]:
    from hermes_cli.kanban_db_connect import connect_closing, write_txn

    effective_session_id = resolve_calling_session_id(session_id)
    judge_key = f"arena:{aid}:judge"
    try:
        prior_manifest: Optional[bytes] = manifest_path.read_bytes()
    except OSError:
        prior_manifest = None
    updated_manifest: Optional[dict[str, Any]] = None
    committed = False
    try:
        with connect_closing(board=board) as conn:
            # The manifest write happens inside the judge card's transaction so a failed write
            # rolls the card back: kanban.db and manifest.json must never diverge.
            with write_txn(conn):
                existing = conn.execute(
                    "SELECT id FROM tasks WHERE idempotency_key = ? AND status != 'archived' LIMIT 1", (judge_key,)
                ).fetchone()
                judge_id = _create_judge_card(
                    conn,
                    target=target,
                    arena_id=aid,
                    judge=judge,
                    candidates=cand_meta,
                    repo=repo,
                    workstream=arena_workstream,
                    manifest_path=manifest_path,
                    request=str(manifest.get("request") or manifest.get("title") or "").strip(),
                    short_title=str(manifest.get("title") or "arena"),
                    session_id=effective_session_id,
                    board=board,
                )
                row = conn.execute("SELECT status, model_override FROM tasks WHERE id = ?", (judge_id,)).fetchone()
                if existing is None:
                    updated_manifest = {
                        **manifest,
                        "judge": {
                            **{k: judge[k] for k in _MANIFEST_JUDGE_KEYS},
                            "task_id": judge_id,
                        },
                        "strict_cross_vendor": effective_strict,
                    }
                    _write_json_atomic(manifest_path, updated_manifest)
            committed = True
            created = existing is None
            if created:
                auto_subscribe_task(conn, judge_id, session_id=effective_session_id)
    except BaseException:
        if not committed and updated_manifest is not None and prior_manifest is not None:
            try:
                if manifest_path.read_bytes() != prior_manifest:
                    _write_bytes_atomic(manifest_path, prior_manifest)
            except OSError:
                pass
        raise
    return judge_id, row, created, updated_manifest


def _maybe_spawn_deferred_judge(
    manifest: dict[str, Any],
    manifest_path: Path,
    *,
    aid: str,
    target: str,
    cand_meta: list[dict[str, Any]],
    ids: list[str],
    judge_model: Any,
    strict_cross_vendor: bool,
    session_id: Optional[str],
    board: Optional[str],
) -> dict[str, Any]:
    """Create the on-demand judge card unless one already exists; ``{error}`` if the repo is gone."""
    arena_workstream = str(manifest.get("workstream") or "")
    raw_judge = manifest.get("judge")
    manifest_judge: dict[str, Any] = raw_judge if isinstance(raw_judge, dict) else {}
    repo = get_repo(str(manifest.get("repo_slug") or manifest.get("repo") or ""))
    if repo is None:
        return {"error": f"Repository {manifest.get('repo')!r} is no longer registered."}
    effective_strict = bool(strict_cross_vendor) or bool(manifest.get("strict_cross_vendor"))
    vendors = {str(c["vendor"]) for c in cand_meta if c.get("vendor")}
    judge = _resolve_judge(
        repo_slug=str(repo["slug"]),
        target=target,
        judge_model=judge_model if judge_model not in (None, "", {}) else None,
        candidate_vendors=vendors,
        strict_cross_vendor=effective_strict,
        has_unknown_candidate=any(not c.get("vendor") for c in cand_meta),
        saved_judge=manifest_judge,
    )
    judge_id, row, created, updated_manifest = _spawn_judge_card_txn(
        manifest,
        manifest_path,
        aid=aid,
        target=target,
        judge=judge,
        cand_meta=cand_meta,
        repo=repo,
        arena_workstream=arena_workstream,
        effective_strict=effective_strict,
        session_id=session_id,
        board=board,
    )
    judge_rows = [{"id": judge_id, "status": str(row[0]) if row else "unknown", "model_override": row[1] if row else None}]
    if not (created and updated_manifest is not None):
        return {
            "manifest": manifest,
            "judge_rows": judge_rows,
            "spawned": False,
            "advisories": [f"Judge card {judge_id} already exists; not spawning another."],
        }
    record_transition(
        "spawn_arena_judge",
        workstream=arena_workstream,
        repo_slug=str(repo["slug"]),
        phase=target,
        card_id=judge_id,
        why=f"Arena {aid} judge spawned on demand",
        evidence={
            "arena_id": aid,
            "judge_task_id": judge_id,
            "candidate_task_ids": ids,
            "judge_vendor": judge.get("vendor"),
            "judge_model": judge.get("label"),
            "judge_source": judge.get("source"),
            "judge_cross_vendor": judge["cross_vendor"],
            "strict_cross_vendor": effective_strict,
        },
        result="spawned",
    )
    _notify_spawned({
        "repo_slug": str(repo["slug"]), "workstream": arena_workstream, "new_workstream": False, "target": target,
        "title": str(manifest.get("title") or "arena"), "request": str(manifest.get("request") or ""),
        "cards": [(judge_id, "arena judge")],
    })
    return {
        "manifest": updated_manifest,
        "judge_rows": judge_rows,
        "spawned": True,
        "advisories": [judge["advisory"]] if judge.get("advisory") else [],
    }


def evaluate_arena(
    *,
    arena_id: Optional[str] = None,
    workstream: Optional[str] = None,
    spawn_judge: bool = False,
    judge_model: Any = None,
    strict_cross_vendor: bool = False,
    session_id: Optional[str] = None,
    board: Optional[str] = None,
    notify: bool = True,
) -> dict[str, Any]:
    """Report an arena's progress from read-only `kanban.db` plus on-disk candidate artifacts.

    With ``spawn_judge`` (and no live judge card yet) it also creates the dependent judge card,
    which is the only `kanban.db` / manifest write this function performs. With ``notify`` (default) the
    outcome is passed to every `add_evaluate_listener` observer.
    """
    aid = _optional_arena_id(arena_id)
    manifest_path, error = _find_manifest(aid, _optional_workstream(workstream))
    if manifest_path is None:
        return {"ok": False, "error": error, "arena_id": aid}
    manifest = _load_manifest(manifest_path)
    if manifest is None:
        return {"ok": False, "error": f"Arena manifest unreadable: {manifest_path}", "arena_id": aid}
    if not isinstance(manifest.get("candidates", []), (list, type(None))):
        error = f"Arena manifest malformed (candidates must be a list): {manifest_path}"
        return {"ok": False, "error": error, "arena_id": aid}

    aid = str(manifest["arena_id"])
    target = str(manifest.get("target") or "define")
    arena_workstream = str(manifest.get("workstream") or "")
    cand_meta = _manifest_candidates(manifest)
    ids = [str(c["task_id"]) for c in cand_meta if c.get("task_id")]
    db_path = resolve_kanban_db_path(board)
    tasks, judge_rows, db_error = _read_tasks(db_path, ids, aid)
    state = _evaluate_manifest_state(manifest, tasks, judge_rows, db_error, include_paths=True)
    extra_advisories: list[str] = []
    statuses = [c["status"] for c in state["candidates"]]
    all_present = bool(cand_meta) and all(s not in _GONE for s in statuses)
    any_failed = any(s in _FAILED for s in statuses)

    spawned_judge = False
    if spawn_judge and state["judge"] is None:
        if db_error or not all_present or any_failed:
            extra_advisories.append(
                "Judge not spawned: every candidate card must exist in kanban.db and none may be archived, failed or cancelled."
            )
        else:
            spawn = _maybe_spawn_deferred_judge(
                manifest,
                manifest_path,
                aid=aid,
                target=target,
                cand_meta=cand_meta,
                ids=ids,
                judge_model=judge_model,
                strict_cross_vendor=strict_cross_vendor,
                session_id=session_id,
                board=board,
            )
            if spawn.get("error"):
                return {"ok": False, "error": spawn["error"], "arena_id": aid}
            manifest = spawn["manifest"]
            spawned_judge = spawn["spawned"]
            extra_advisories.extend(spawn["advisories"])
            judge_rows = spawn["judge_rows"]
            state = _evaluate_manifest_state(manifest, tasks, judge_rows, db_error, include_paths=True)
    elif spawn_judge:
        extra_advisories.append(f"Judge card {state['judge']['task_id']} already exists; not spawning another.")
    if notify:
        _notify_evaluated(manifest, tasks, judge_rows, db_error)

    return {
        "ok": True,
        "arena_id": aid,
        "workstream": arena_workstream,
        "repo": manifest.get("repo"),
        "target": target,
        "status": state["status"],
        "candidates": state["candidates"],
        "judge": state["judge"],
        "ready_for_synthesis": state["ready_for_synthesis"],
        "synthesized": state["synthesized"],
        "canonical_artifact_exists": state["canonical_artifact_exists"],
        "canonical_artifact": state["canonical_artifact"],
        "spawned_judge": spawned_judge,
        "manifest_path": str(manifest_path),
        "advisories": state["advisories"] + extra_advisories,
    }


# --- read-only Dashboard summaries ------------------------------------------------------------

_SUMMARY_COLS = "id, title, status, created_at, completed_at, model_override"
_JUDGE_STAMP_LIKE = "%(role=`judge`%"


def _read_arena_tasks(
    db_path: Path, ids: list[str], arena_ids: list[str], borrowed: Optional[sqlite3.Connection] = None
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]], Optional[str]]:
    """One ``mode=ro`` query for every candidate id and judge stamp across ``arena_ids`` (never writes).

    Error strings carry no filesystem path, so they are safe for Dashboard payloads. A ``borrowed`` connection is
    queried instead of opening `kanban.db` (never closed; its ``sqlite3.Error`` propagates).
    """
    clauses = ["(status != 'archived' AND body LIKE ?)"]
    params: list[Any] = [_JUDGE_STAMP_LIKE]
    if ids:
        clauses.append(f"id IN ({','.join('?' for _ in ids)})")
        params.extend(ids)
    sql = f"SELECT {_SUMMARY_COLS}, body FROM tasks WHERE {' OR '.join(clauses)} ORDER BY created_at, rowid"
    if borrowed is not None:
        return (*_partition_arena_rows(borrowed.execute(sql, params).fetchall(), ids, arena_ids), None)
    try:
        conn = open_kanban_ro(db_path)
    except sqlite3.Error:
        return {}, {}, "kanban.db unreadable"
    if conn is None:
        return {}, {}, "kanban.db not found"
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return {}, {}, "kanban.db unreadable"
    finally:
        conn.close()
    tasks, judges = _partition_arena_rows(rows, ids, arena_ids)
    return tasks, judges, None


def _partition_arena_rows(
    rows: list[Any], ids: list[str], arena_ids: list[str]
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Split query rows into candidate tasks by id and non-archived judge cards per arena."""
    wanted = set(ids)
    tasks: dict[str, dict[str, Any]] = {}
    judges: dict[str, list[dict[str, Any]]] = {aid: [] for aid in arena_ids}
    for r in rows:
        row = {k: r[k] for k in r.keys() if k != "body"}
        if str(r["id"]) in wanted:
            tasks[str(r["id"])] = row
        if str(r["status"]) == "archived":
            continue
        body = str(r["body"] or "")
        for aid in arena_ids:
            if f"- Arena: `{aid}` (role=`judge`" in body:
                judges[aid].append(row)
    return tasks, judges


def _scrub(text: Any) -> Optional[str]:
    """Public string fields are a real ``str`` without a holdout reference, else ``None``."""
    return text if isinstance(text, str) and not contains_holdout_reference(text) else None


def _public_candidate(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        **{k: _scrub(entry.get(k)) for k in ("slot", "vendor", "model", "task_id", "status")},
        "artifact_ready": entry.get("artifact_ready") is True,
    }


def _public_judge(judge: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Typed judge projection: manifest data never reaches the payload except as ``str``/``bool``/``None``."""
    if not judge:
        return None
    cross_vendor = judge.get("cross_vendor")
    return {
        **{k: _scrub(judge.get(k)) for k in ("task_id", "status", "vendor", "model")},
        "cross_vendor": cross_vendor if isinstance(cross_vendor, bool) else None,
    }


# Per-manifest failures: corrupt JSON shapes, non-finite numbers, unreadable files.
_MANIFEST_ERRORS = (TypeError, ValueError, KeyError, AttributeError, OSError, OverflowError)


def _public_manifest_ok(manifest: dict[str, Any], workstream: str, arena_id: str) -> bool:
    """Only manifests whose identity matches their ``<workstream>/arena/<arena_id>`` directory reach Dashboard payloads."""
    raw_workstream = manifest.get("workstream")
    return (
        str(manifest.get("arena_id")) == arena_id
        and isinstance(raw_workstream, str)
        and bool(raw_workstream)
        and _safe_workstream(raw_workstream) == workstream
        and (manifest.get("target") or "define") in ARENA_TARGETS
        and not any(isinstance(manifest.get(k), float) and not math.isfinite(manifest[k]) for k in ("created_at_ns", "created_at"))
        and not contains_holdout_reference(raw_workstream)
        and not contains_holdout_reference(arena_id)
    )


def _discover_public_manifests(workstreams: Iterable[str]) -> list[dict[str, Any]]:
    """Every Dashboard-safe manifest of ``workstreams``, newest first; unreadable or corrupt ones are skipped."""
    root = _runs_root()
    found: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
    for name in sorted({_safe_workstream(str(t)) for t in workstreams if t}):
        arena_root = root / name / "arena"
        try:
            if not arena_root.is_dir():
                continue
            entries = sorted(arena_root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not ARENA_ID_RE.match(entry.name):
                continue
            path = entry / MANIFEST_NAME
            manifest = _load_manifest(path)
            try:
                if manifest is None or not _public_manifest_ok(manifest, name, entry.name):
                    continue
                found.append(((_created_ns(manifest), int(path.stat().st_mtime_ns), entry.name), manifest))
            except _MANIFEST_ERRORS:
                continue
    found.sort(key=lambda item: item[0], reverse=True)
    return [manifest for _, manifest in found]


def _candidate_task_ids(manifests: Iterable[dict[str, Any]]) -> list[str]:
    """Sorted unique candidate task ids; a non-list ``candidates`` contributes none."""
    ids: set[str] = set()
    for m in manifests:
        raw_cands = m.get("candidates")
        if not isinstance(raw_cands, list):
            continue
        ids.update(str(c["task_id"]) for c in raw_cands if isinstance(c, dict) and c.get("task_id"))
    return sorted(ids)


def list_arena_summaries(
    *, workstreams: Iterable[str], db_path: Optional[Path] = None, board: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> list[dict[str, Any]]:
    """Dashboard-safe summaries of every arena of ``workstreams``, newest first.

    Strictly read-only: never creates directories, `kanban.db`, or manifests, and reads `kanban.db`
    with a single ``mode=ro`` query (over a borrowed ``conn`` when given: never closed, its ``sqlite3.Error``
    propagates). Corrupt or unreadable manifests are skipped. Summaries never carry filesystem paths, holdout
    counts, or any string that references holdout.
    """
    found = _discover_public_manifests(workstreams)
    if not found:
        return []
    arena_ids = [m["arena_id"] for m in found]
    ids = _candidate_task_ids(found)
    kanban = Path(db_path) if db_path is not None else resolve_kanban_db_path(board)
    tasks, judges, db_error = _read_arena_tasks(kanban, ids, arena_ids, conn)

    summaries: list[dict[str, Any]] = []
    for manifest in found:
        aid = str(manifest["arena_id"])
        try:
            state = _evaluate_manifest_state(manifest, tasks, judges.get(aid, []), db_error, include_paths=False)
            summaries.append(_public_summary(manifest, state))
        except _MANIFEST_ERRORS:
            continue
    return summaries


def _public_summary(manifest: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Path-free, strictly typed, holdout-scrubbed arena projection shared by every Dashboard payload."""
    return {
        "arena_id": str(manifest["arena_id"]),
        "workstream": str(manifest["workstream"]),
        "repo": _scrub(manifest.get("repo")),
        "target": str(manifest.get("target") or "define"),
        "title": _scrub(manifest.get("title")),
        "status": str(state["status"]),
        "created_at": int(_created_ns(manifest) // 1_000_000_000) or None,
        "candidates": [_public_candidate(c) for c in state["candidates"]],
        "judge": _public_judge(state["judge"]),
        "ready_for_synthesis": state["ready_for_synthesis"] is True,
        "synthesized": state["synthesized"] is True,
        "canonical_artifact_exists": state["canonical_artifact_exists"] is True,
        "advisories": [a for a in state["advisories"] if isinstance(a, str) and not contains_holdout_reference(a)],
    }


def evaluate_arena_public(
    *, arena_id: Optional[str] = None, workstream: Optional[str] = None, board: Optional[str] = None
) -> dict[str, Any]:
    """`evaluate_arena` with ``spawn_judge=False`` (never writes), projected like `list_arena_summaries`.

    Returns ``{ok: True, arena: <public summary>}``, or ``{ok: False, error}`` with a path-free error
    when the arena is absent, unreadable, or its manifest identity does not match its directory.
    """
    not_found = {"ok": False, "error": "No readable arena found for the given selector."}
    try:
        res = evaluate_arena(arena_id=arena_id, workstream=workstream, spawn_judge=False, board=board, notify=False)
        if not res.get("ok") or not res.get("manifest_path"):
            return not_found
        path = Path(str(res["manifest_path"]))
        manifest = _load_manifest(path)
        if manifest is None or not _public_manifest_ok(manifest, path.parent.parent.parent.name, path.parent.name):
            return not_found
        aid = str(manifest["arena_id"])
        ids = _candidate_task_ids([manifest])
        tasks, judges, db_error = _read_arena_tasks(resolve_kanban_db_path(board), ids, [aid])
        state = _evaluate_manifest_state(manifest, tasks, judges.get(aid, []), db_error, include_paths=False)
        return {"ok": True, "arena": _public_summary(manifest, state)}
    except _MANIFEST_ERRORS:
        return not_found
