"""Read the exact committed journey change. Only an owner decision can accept it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import ledger
from ..config.config import get_repo, registered_repo_for_path
from ..foundation.git_cli import run_git_ro
from ..foundation.validators import validate_full_sha, validate_repo_path
from ..harness.approval import compute_harness_command_digest, read_harness_at_ref, require_outside_git, resolve_commit
from ..harness.journey_acceptance import (
    build_acceptance_evidence, companion_path_errors, upgrade_path_violations, validate_allowed_paths, valid_acceptance,
)
from ..harness.markdown import effective_hooks_and_phases, split_sections
from ..harness.reports import declared_journeys, journey_loosening, pinned_paths
from ..harness.schema import any_match, validate_ref


def _diff(root: Path, spec: list[str]) -> list[str]:
    proc = run_git_ro(["diff", "--name-only", "-z", "--no-renames", *spec, "--"], cwd=root, text=False,
                      capture_errors=True, timeout=60)
    if proc.returncode != 0:
        raise OSError("Git could not list the changed files. Please try again.")
    return sorted({p.decode("utf-8", "surrogateescape") for p in proc.stdout.split(b"\0") if p})


def _hooks(root: Path, sha: str) -> list[Any]:
    manifest, md, _ = read_harness_at_ref(root, sha, commands_only=True)
    return effective_hooks_and_phases(manifest, split_sections(md) if md is not None else None)[0]


def journey_evidence(repo: Any, *, ref: Any, base_ref: Any, allowed_paths: Any = None,
                     proposal: bool = False) -> dict[str, Any]:
    """List companion files explicitly in a proposal. A terminal caller must name each one."""
    allowed = validate_allowed_paths(allowed_paths)
    entry = (get_repo(repo) or registered_repo_for_path(repo)) if isinstance(repo, str) and repo.strip() else None
    if not entry or not entry.get("path") or not entry.get("repo"):
        raise ValueError(f"Repository {repo!r} is not registered with Factonio")
    full_repo = validate_repo_path(entry["repo"])
    root = Path(str(entry["path"])).expanduser()
    if not root.is_dir():
        raise ValueError(f"Registered repo {repo!r} has no local checkout at {root}")
    head = resolve_commit(root, validate_full_sha(ref, "--ref"), "--ref")
    base = resolve_commit(root, validate_ref(base_ref), "--base")
    base_hooks, head_hooks = _hooks(root, base), _hooks(root, head)
    loosened = journey_loosening(base_hooks, head_hooks, _diff(root, [base, head]), match=any_match)
    if not loosened:
        raise ValueError(f"the head {head[:12]} loosens no journey contract against the base {base[:12]}: there is "
                         "nothing to accept")
    pinned = pinned_paths(*(c for hooks in (base_hooks, head_hooks)
                            for _, c in declared_journeys(hooks)[0].values()))
    outside = upgrade_path_violations(_diff(root, [f"{base}...{head}"]), pinned, any_match)
    if proposal:
        allowed = validate_allowed_paths(list(outside))
    error = companion_path_errors(outside, allowed)
    if error:
        raise ValueError(error)
    manifest, md, _ = read_harness_at_ref(root, head, commands_only=True)
    digest, _ = compute_harness_command_digest(manifest, md)
    return build_acceptance_evidence(repo=full_repo, base_sha=base, head_sha=head, loosened_journeys=loosened,
                                     approval_digest=digest, allowed_paths=allowed)


def acceptance_candidate(event: ledger.Event, *, repo: str, head_sha: str | None = None) -> dict[str, str] | None:
    data = event.data
    if (event.type != "decision.made" or event.actor != "owner" or data.get("kind") != "journey_loosened"
            or data.get("option") != "accept_loosening" or not str(data.get("note") or "").strip()):
        return None
    ev = data.get("evidence")
    if not isinstance(ev, dict) or type(ev.get("schema_version")) is not int:
        return None
    try:
        canonical = build_acceptance_evidence(**{k: v for k, v in ev.items() if k not in ("schema_version", "findings_digest")})
        if canonical != ev:
            # Withheld fields cannot prove their own identity. Re-read the pinned commits instead.
            if canonical["repo"].lower() != repo.lower() or journey_evidence(
                    repo, ref=canonical["head_sha"], base_ref=canonical["base_sha"], proposal=True) != ev:
                return None
    except (TypeError, ValueError, OSError):
        return None
    if ev["repo"].lower() != repo.lower() or head_sha is not None and ev["head_sha"] != head_sha.lower():
        return None
    pin = {"decision_id": event.id, "findings_digest": ev["findings_digest"]}
    return {**pin, "base_sha": ev["base_sha"], "head_sha": ev["head_sha"]} if valid_acceptance(pin) else None


def journey_acceptances(repo: Any, head_sha: Any) -> list[dict[str, str]]:
    try:
        wanted, head = validate_repo_path(repo), validate_full_sha(head_sha, "head_sha")
        ledger.check_location(require_outside_git)
        histories = ledger.histories("decision.made")
    except (ValueError, ledger.LedgerUnavailable, OSError):
        return []
    decisions = [e for events in histories.values() for e in events if e.type == "decision.made"]
    revoked = max((e.seq for e in decisions if e.data.get("revoked") and e.data.get("repository") == wanted), default=0)
    return [c for e in decisions if e.seq > revoked and (c := acceptance_candidate(e, repo=wanted, head_sha=head))]
