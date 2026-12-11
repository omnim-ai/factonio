"""Stdlib-only run-time vocabulary of the harness schema: carried Stack Pack ids, sensitivity-probe and gate
keys, watched-file warnings, unit scenario scopes, worktree-path scrubbing and container cache prefixes.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional, Sequence


def carried_pack_ids(carried: Mapping[str, Any]) -> set[str]:
    """The Stack Pack ids the carried ``toolkit`` keys and stack-scoped ``gap_waivers`` name; values of any other
    shape are skipped (`validate_manifest` rejects them afterwards)."""
    toolkit, waivers = carried.get("toolkit"), carried.get("gap_waivers")
    ids = {key for key in toolkit if isinstance(key, str)} if isinstance(toolkit, Mapping) else set()
    if isinstance(waivers, list):
        ids |= {w["stack"] for w in waivers if isinstance(w, Mapping) and isinstance(w.get("stack"), str)}
    return ids


SENSITIVITY_PROBE_KEYS: tuple[str, ...] = (
    "name", "command", "negative_command", "timeout", "description", "verified_commit", "verified_at", "exit_code",
)


FORMAL_STATUS_RANK = {"unchecked": 0, "in_sync": 1, "stale": 2, "unresolved": 3}


# Exit codes that mean "the gate could not run" (shell: not executable / command not found), not "the gate failed".
ENV_EXIT_CODES = frozenset({126, 127})


# Every name list a gate-loosening result carries (`visual_baseline_changes` and `findings` merge separately).
GATE_LIST_KEYS: tuple[str, ...] = (
    "removed_required_hooks", "downgraded_hooks", "removed_doctor_commands", "loosened_visual_hooks",
    "loosened_formal_hooks", "loosened_code_health_hooks", "loosened_mutation_hooks", "removed_sensitivity_probes",
    "loosened_hook_commands", "changed_setup_command", "loosened_sensitivity_probes", "loosened_watched_files",
    "changed_runtime", "loosened_report_hooks", "changed_dep_cache", "loosened_gap_waivers", "loosened_journeys",
)


def unchecked_gate(base_ref: Optional[str]) -> dict[str, Any]:
    return {
        "checked": False, "loosened": False, "base_ref": base_ref, "base_commit": None, "baseline_source": None,
        **{key: [] for key in GATE_LIST_KEYS}, "visual_baseline_changes": [], "findings": [],
        "watched_file_changes": [],
    }


def watched_file_warnings(gate: dict[str, Any], warnings: list[str]) -> list[str]:
    """``gate``'s non-blocking ``watched_file_changes``, also appended to ``warnings``."""
    changed = list(gate.get("watched_file_changes") or [])
    if changed:
        warnings.append(f"watched_files changed vs the base (review for indirect gate loosening; non-blocking): "
                        f"{', '.join(changed[:20])}" + (f" (+{len(changed) - 20} more)" if len(changed) > 20 else ""))
    return changed


IGNORED_SCENARIO_SUBDIRS: frozenset[str] = frozenset({"__pycache__", "node_modules"})


BAD_SCENARIO_ENTRIES_ERROR = "scenario entry(ies) are symlinks, special files or unreadable"


def is_ignored_scenario_dir(name: str) -> bool:
    """Hidden (``.pytest_cache``, ``.git``, ...) and cache directories never hold scenarios or partition units."""
    return name.startswith(".") or name in IGNORED_SCENARIO_SUBDIRS


def scope(unit: Optional[str], mode: str, subdir: Optional[str] = None, error: Optional[str] = None) -> dict[str, Any]:
    return {"unit": unit, "mode": mode, "subdir": subdir, "errors": [error] if error else []}


WORKTREE_PLACEHOLDER = "[worktree]"


SCENARIO_DIR_PLACEHOLDER = "[scenario-dir]"


MAX_SHOWN_MUTATION_PATHS = 5


PUBLIC_EXCERPT_CHARS = 200


def replace_longest_first(text: str, needles: Sequence[str], placeholder: str) -> str:
    """``text`` with every non-empty string of ``needles`` (deduplicated, longest first) replaced by ``placeholder``."""
    for needle in sorted({n for n in needles if isinstance(n, str) and n}, key=lambda n: (-len(n), n)):
        text = text.replace(needle, placeholder)
    return text


def scrub_worktree_paths(text: str, worktree_paths: Sequence[str]) -> str:
    """``text`` with every non-empty path in ``worktree_paths`` (longest first) replaced by ``[worktree]``."""
    return replace_longest_first(text, worktree_paths, WORKTREE_PLACEHOLDER)


CONTAINER_CACHE_PREFIX = "/tmp/factonio-cache-"


CONTAINER_CACHE_ROOT_RE = re.compile(r"factonio-cache-[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
