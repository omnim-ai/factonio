"""GitHub repository registration, Hermes Project anchoring, and PR gate operations.

Public facade for the ``repos/`` subpackage. Every public name and every legacy test seam of the
former monolithic ``repos.py`` is importable from here. Submodules call the patchable seams
(``_run_gh``, ``_run_git``, ``_run_git_ro``, ``_graphql_sleep``, ``_require_clean_str``,
``inspect_github_repo``, ``audit_worktrees``, ``_dirty_inventory``, ``tempfile``) through this module at call time,
so ``mock.patch("factonio.repos._run_gh", ...)`` reaches every caller in every submodule.
"""

from __future__ import annotations

import tempfile as tempfile  # seam: submodules resolve ``factonio.repos.tempfile`` at call time

from ..git_cli import parse_status_z
from ..validators import normalize_repo, require_clean_str
from ..vocabulary import WORKTREE_BUCKETS
from . import git_ops, pr_gate, registry, worktrees
from .git_ops import (
    assess_trunk_drift,
    compute_patch_id,
    seed_stacked_branch,
    verify_patch_continuity,
)
from .pr_gate import inspect_pr_gate, inspect_stack_gate
from .publish_merge import merge_pr, publish_pr
from .registry import (
    EDITABLE_REPO_FIELDS,
    RepoNotFoundError,
    add_repo,
    inspect_github_repo,
    remove_repo,
    update_repo,
)
from .restack import inspect_pr_patch_id, restack_pr, restack_stack
from .worktrees import audit_worktrees, prune_safe_worktrees

__all__ = [
    "EDITABLE_REPO_FIELDS",
    "WORKTREE_BUCKETS",
    "RepoNotFoundError",
    "add_repo",
    "assess_trunk_drift",
    "audit_worktrees",
    "compute_patch_id",
    "inspect_github_repo",
    "inspect_pr_gate",
    "inspect_pr_patch_id",
    "inspect_stack_gate",
    "merge_pr",
    "normalize_repo",
    "parse_status_z",
    "prune_safe_worktrees",
    "publish_pr",
    "remove_repo",
    "restack_pr",
    "restack_stack",
    "seed_stacked_branch",
    "update_repo",
    "verify_patch_continuity",
]

# Patch seams: submodules resolve these names on this module at call time.
_run_gh = git_ops.run_gh_default
_run_git = git_ops.run_git_default
_run_git_ro = git_ops.run_git_ro_default
_graphql_sleep = pr_gate.graphql_sleep_default
_require_clean_str = require_clean_str
_dirty_inventory = worktrees.dirty_inventory

# Legacy private names of the former ``repos.py`` that callers and tests still import.
_CLEARABLE_REPO_FIELDS = registry.CLEARABLE_REPO_FIELDS
_validate_publish_policy = registry.validate_publish_policy
_PR_GATE_QUERY = pr_gate.PR_GATE_QUERY
_GateQueryError = pr_gate.GateQueryError
_gate_graphql = pr_gate.gate_graphql
_parse_worktree_porcelain = worktrees.parse_worktree_porcelain
