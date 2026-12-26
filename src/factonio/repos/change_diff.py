"""Reads the lines a Change adds and removes, beside the forge facts already read for it (thin shell over local git).

Never part of a Dashboard read: `pr_gate` stores the result with the Merge Gate snapshot and Mechanical Verification with
a local branch's row (`trail.change_diff`). Totals are the forge's own when it reports them; the generated share, and a
Change whose forge reports none, are measured from the merge base of the known commits. Git runs without any checkout,
repository or user configuration (`git_ops.run_git_isolated`), and whatever cannot be read is ``None``, never zero.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from ..foundation.validators import is_full_sha
from ..trail.change_diff import normalize_diff
from .git_ops import classify_generated_paths, resolve_attr_source, run_git_isolated

_TIMEOUT_S = 20


class FileLines(NamedTuple):
    path: bytes
    lines: tuple[int, int]  # added, removed; a binary file has none


def parse_numstat_z(stdout: Any) -> Optional[list[FileLines]]:
    """The files of `git diff --numstat -z` (a rename under its new path); ``None`` when malformed or truncated."""
    if not isinstance(stdout, bytes) or stdout and not stdout.endswith(b"\0"):
        return None
    fields, out = iter(stdout[:-1].split(b"\0") if stdout else ()), []
    for field in fields:
        parts = field.split(b"\t", 2)
        if len(parts) != 3:
            return None
        path = parts[2]
        if not path and (next(fields, None) is None or not (path := next(fields, b""))):
            return None
        if parts[:2] == [b"-", b"-"]:
            out.append(FileLines(path, (0, 0)))
        elif parts[0].isdigit() and parts[1].isdigit():
            out.append(FileLines(path, (int(parts[0]), int(parts[1]))))
        else:
            return None
    return out


def _measured(cwd: Path, base_ref: str, head_sha: str) -> Optional[dict[str, Any]]:
    head, base = resolve_attr_source(cwd, head_sha), resolve_attr_source(cwd, base_ref)
    if head is None or base is None:
        return None
    sha256 = len(head[0]) == 64
    fork = run_git_isolated(head[1], ["merge-base", base[0], head[0]], timeout=_TIMEOUT_S, sha256=sha256)
    anchor = fork.stdout.decode("ascii", "replace").strip() if fork.returncode == 0 else ""
    if not is_full_sha(anchor) or anchor == head[0]:  # the base already holds the head: its own diff is gone
        return None
    diff = run_git_isolated(head[1], ["diff", "--numstat", "-z", "-M", "--no-ext-diff", "--no-textconv", anchor, head[0], "--"],
                            timeout=_TIMEOUT_S, sha256=sha256)
    files = parse_numstat_z(diff.stdout) if diff.returncode == 0 else None
    if files is None:
        return None
    marked, checked = classify_generated_paths(cwd, base[0], {f.path for f in files})
    return {"added": sum(f.lines[0] for f in files), "removed": sum(f.lines[1] for f in files), "files": len(files),
            "generated": sum(sum(f.lines) for f in files if f.path in marked) if checked else None, "head_sha": head[0]}


def measure_diff(cwd: Optional[Path], base_refs: Iterable[Any], head_sha: Any) -> Optional[dict[str, Any]]:
    """The ``diff`` of ``head_sha`` against the first of ``base_refs`` this checkout has; best effort, never raises."""
    if cwd is None or not is_full_sha(head_sha):
        return None
    try:
        for ref in base_refs:
            if isinstance(ref, str) and ref and (found := _measured(cwd, ref, head_sha)) is not None:
                return normalize_diff(found)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def github_diff(pull: Mapping[str, Any], cwd: Optional[Path], remote: str) -> Optional[dict[str, Any]]:
    """The ``diff`` GitHub reports for the ``pull`` node of the gate query. The generated share is measured locally and
    counts only when that measurement is of the very same diff (equal totals)."""
    head = pull.get("headRefOid")
    told = normalize_diff({"added": pull.get("additions"), "removed": pull.get("deletions"),
                           "files": pull.get("changedFiles"), "generated": None, "head_sha": head})
    if told is None:
        return None
    base = pull.get("baseRefName")
    local = measure_diff(cwd, (pull.get("baseRefOid"), f"{remote}/{base}" if base else None), head)
    return local if local is not None and {**local, "generated": None} == told else told
