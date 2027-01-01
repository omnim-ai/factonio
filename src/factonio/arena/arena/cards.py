"""Arena candidate and judge Kanban card bodies and creation."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from ...config.config import PLUGIN_ID, WORKER_PROFILE, design_dir_path, holdout_dir_path, spec_file_path
from ...foundation.worker_execution import definition_command
from ...foundation.host_bindings import AdmittedDesign
from ...foundation.store_kanban import auto_subscribe_task, create_workstream_task
from ...foundation.validators import SLUG_RE, stamp_token
from ...ledger.observations import assign_design
from ...verification.plan_review import SYNTHESIS


_SLOT_SAFE_RE = SLUG_RE


def _stamp(arena_id: str, *, role: str, target: str, vendor: Any, model: Any, slot: Optional[str] = None) -> str:
    slot_part = f", slot=`{stamp_token(slot, 'unknown')}`" if slot else ""
    return (
        f"- Arena: `{arena_id}` (role=`{role}`, target=`{target}`{slot_part}, "
        f"vendor=`{stamp_token(vendor, 'unknown')}`, model=`{stamp_token(model, 'unset')}`)\n"
    )


MANIFEST_JUDGE_KEYS = ("provider", "model", "label", "vendor", "source", "cross_vendor", "reasoning_effort")


def _slot_name(index: int, vendor: Optional[str]) -> str:
    tail = _SLOT_SAFE_RE.sub("-", str(vendor or "unknown").lower()).strip("-") or "unknown"
    return f"c{index}-{tail}"


def candidate_body(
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
    plan_line: str = "",
) -> str:
    stamp = _stamp(arena_id, role="candidate", target=target, slot=cand["slot"], vendor=cand["vendor"], model=cand["label"])
    stamp += plan_line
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
            f"- Definition output path: `{cand['definition_path']}`\n"
            f"- Hidden Holdout directory: `{cand['holdout_dir']}`\n\n"
            f"## Request\n{request}\n\n"
            f"{isolation}"
            f"## Instructions\n"
            f"Follow the preloaded `factonio:define` skill. From this Card's own worktree, never the registered checkout, write "
            f"`{cand['definition_path']}` and hidden scenarios under `{cand['holdout_dir']}`. "
            f"Do not write `{canonical_spec.with_name('definition.json')}`.\n"
            + definition_command(Path(cand['definition_path']).parent)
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
    plan_line: str = "",
) -> str:
    stamp = _stamp(arena_id, role="judge", target=target, vendor=judge.get("vendor"), model=judge.get("label")) + plan_line
    lines = []
    for cand in candidates:
        if target == "define":
            artifacts = f"definition `{cand['definition_path']}`, holdout `{cand['holdout_dir']}`"
        else:
            artifacts = f"design `{cand['design_dir']}`"
        lines.append(
            f"- `{cand['slot']}` (vendor `{stamp_token(cand['vendor'], 'unknown')}`, model "
            f"`{stamp_token(cand['label'], 'unset')}`, card `{cand['task_id']}`): {artifacts}"
        )
    if target == "define":
        definition = canonical_spec.with_name("definition.json")
        outputs = (f"- Definition output path: `{definition}`\n"
                   f"- Hidden Holdout directory: `{canonical_holdout}`\n")
        canonical = f"`{definition}` (and merged hidden scenarios under `{canonical_holdout}`, never quoted in the definition)"
        skill = "factonio:define"
        switcher = ""
        barrier = "Read the repository in this Card's own worktree, never the registered checkout.\n\n" + definition_command(definition.parent)
        canonical_path = str(definition)
        account = "the `synthesis` field"
    else:
        account = "the `## Arena Synthesis` section"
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
        f"wholesale and do not concatenate them. Done when:\n"
        f"1. Every candidate artifact listed above was weighed in full, with at least one concrete strength and one "
        f"concrete risk cited for EVERY candidate (slot + section).\n"
        f"2. {canonical} is hand-grafted section by section from the strongest candidate material, with conflicts "
        f"reconciled explicitly instead of averaged, and {account} lists each "
        f"candidate's strengths and risks and which candidate every grafted section came from.\n"
        f"{switcher}"
        f"3. The outcome is logged with `factonio_log_decision` (decision `arena_synthesis`, phase `{target}`, "
        f"workstream `{workstream}`, result `synthesized`, evidence: `arena_id`, `candidates`, `grafted_from`, "
        f"`strengths`, `risks`, `canonical_path`) in the Decision Trail.\n"
        f"4. Completion metadata carries `arena_id: {arena_id}`, `canonical_path: {canonical_path}`, and the "
        f"`arena_synthesis` decision id.\n"
    )


def create_judge_card(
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
    admitted: Optional[AdmittedDesign] = None,
) -> str:
    canonical_spec = admitted.spec_path if admitted else spec_file_path(workstream)
    canonical_design = None
    if admitted is not None:
        canonical_design = admitted.design_dir
        canonical_design.mkdir(parents=True)
    elif target == "design":
        canonical_design = design_dir_path(workstream)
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
        canonical_design=canonical_design,
        plan_line=admitted.card_line if admitted else "",
    )
    return create_workstream_task(
        conn,
        title=f"[{target}] [arena:judge] {short_title}"[:120],
        body=body,
        assignee=WORKER_PROFILE,
        created_by=PLUGIN_ID,
        workspace_kind="worktree" if target == "define" else "dir",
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
        fence=assign_design(workstream, str(repo["repo"]), SYNTHESIS, version=admitted.version if admitted else None,
                            key=admitted.design_dir.name if admitted else None, arena=arena_id) if target == "design" else None,
    )


def prepare_candidate_slots(entries: list[dict[str, Any]], arena_dir: Path, canon_target: str) -> list[dict[str, Any]]:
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
            cand["definition_path"] = str(slot_dir / "definition.json")
            cand["holdout_dir"] = str(slot_dir / "holdout")
            (slot_dir / "holdout").mkdir(parents=True, exist_ok=True)
        else:
            cand["design_dir"] = str(slot_dir / "design")
            (slot_dir / "design").mkdir(parents=True, exist_ok=True)
        candidates.append(cand)
    return candidates


def subscribe_arena_tasks(conn: Any, task_ids: list[str], session_id: Optional[str]) -> bool:
    all_subscribed = True
    for task_id in task_ids:
        all_subscribed = auto_subscribe_task(conn, task_id, session_id=session_id) and all_subscribed
    return all_subscribed
