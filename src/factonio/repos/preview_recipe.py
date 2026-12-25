"""What a publish preview may run (#473): the recipe committed at one exact revision, held against the owner's grants.

Nothing here comes from a preview's record but its pins. The recipe is read from the commit itself, and it runs only
while the digest of that commit's whole command set is the one the preview was started with and is still granted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, NamedTuple, Optional

from ..config.config import get_repo
from ..foundation.git_cli import clean_git_env, run_git, run_git_ro
from ..harness import execution_approval_kwargs
from ..harness.approval import (
    HarnessApprovalError, compute_harness_command_digest, grant_digests, load_approval_grants, publish_preview_entry, read_harness_at_ref,
    require_harness_approved,
)
from ..harness.schema import normalize_setup_steps, validate_manifest, validate_publish_preview
from ..verification.preview import Candidate, UnitRef


class NotAuthorized(Exception):
    """The commit's recipe may not run now; the message is fixed and safe to show."""


class CommittedRecipe(NamedTuple):
    """``recipe`` is `validate_publish_preview`'s: defaults filled in."""

    manifest: dict[str, Any]
    verify_md: Optional[str]
    digest: str
    recipe: dict[str, Any]


class Authority(NamedTuple):
    committed: CommittedRecipe
    setup_steps: list[dict[str, Any]]
    approval_key: str
    verdict: dict[str, Any]  # `require_harness_approved`


def registered_checkout(ref: UnitRef) -> Optional[tuple[Path, str]]:
    """``(checkout, approval key)`` of the preview's registered Repository, ``None`` when it is not registered or the
    registry cannot be read."""
    try:
        entry = get_repo(ref.repo)
    except ValueError:
        return None
    if entry is None or not entry.get("path") or not entry.get("slug"):
        return None
    return Path(str(entry["path"])).expanduser(), f"repo:{entry['slug']}"


def granted_digests(ref: UnitRef) -> tuple[str, ...]:
    """The command digests the owner grants the Repository now; none when that cannot be established."""
    found = registered_checkout(ref)
    try:
        return () if found is None else tuple(grant_digests(load_approval_grants(found[1])))
    except HarnessApprovalError:  # the approval store itself is not trustworthy
        return ()


def committed_recipe(repo_path: Path, head_sha: str) -> Optional[CommittedRecipe]:
    """The recipe committed at ``head_sha``, ``None`` when that commit declares none. ``ValueError`` when the commit is
    unknown, its harness is invalid or a partial clone lacks it: nothing is fetched."""
    manifest, verify_md, commit = read_harness_at_ref(repo_path, head_sha, fetch=False)
    if commit != head_sha:
        raise ValueError("the revision does not name one commit")
    if manifest is None or not publish_preview_entry(manifest):
        return None
    if validate_manifest(manifest):
        raise ValueError("the committed harness.json is invalid")
    digest, _commands = compute_harness_command_digest(manifest, verify_md)
    return CommittedRecipe(manifest, verify_md, digest, validate_publish_preview(manifest["publish_preview"]))


def head_is(checkout: Path, sha: str) -> bool:
    proc = run_git_ro(["rev-parse", "--verify", "-q", "HEAD^{commit}"], cwd=checkout, capture_errors=True,
                      env=clean_git_env())
    return proc.returncode == 0 and proc.stdout.strip() == sha


def authorize(checkout: Path, ref: UnitRef, candidate: Candidate) -> Authority:
    """Proof, valid for the one command about to start, that ``checkout`` is still at the reviewed commit and that the
    owner still grants exactly that commit's recipe. `NotAuthorized` otherwise."""
    found = registered_checkout(ref)
    if found is None:
        raise NotAuthorized("The Repository is not registered.")
    if not head_is(checkout, candidate.head_sha):
        raise NotAuthorized("The preview checkout is no longer at the reviewed revision.")
    try:
        committed = committed_recipe(checkout, candidate.head_sha)
    except ValueError:
        committed = None
    if committed is None or committed.digest != candidate.approval_digest or committed.recipe["kind"] != candidate.kind:
        raise NotAuthorized("The reviewed revision does not declare the preview commands this preview was started with.")
    steps = normalize_setup_steps(committed.manifest)
    verdict = require_harness_approved(
        checkout, approval_key=found[1], snapshot=(committed.manifest, committed.verify_md),
        extra_commands=[publish_preview_entry(committed.manifest)],
        **execution_approval_kwargs(committed.manifest, steps))
    if verdict["approved"] is not True:
        raise NotAuthorized("The Repository commands this preview uses are not approved.")
    return Authority(committed, steps, found[1], verdict)


def restore_tracked_files(checkout: Path, sha: str) -> bool:
    """Put every tracked file of the private ``checkout`` (already at ``sha``) back to its committed content, so the
    cleanup command is the reviewed one whatever setup or start wrote. Only once no command runs in it. ``HEAD`` is not
    written, so a ref lock that a killed git left behind does not matter."""
    try:
        # That git may have left the lock too, and git would not restore a file the old index flags skip-worktree.
        for name in ("index.lock", "index"):
            (checkout / ".git" / name).unlink(missing_ok=True)
    except OSError:
        return False
    return run_git(["-c", "core.hooksPath=/dev/null", "read-tree", "--reset", "-u", "--no-sparse-checkout", sha],
                   cwd=checkout, timeout=300, capture_errors=True, env=clean_git_env()).returncode == 0
