#!/usr/bin/env python3
"""Print the files a pull request changes, one per line, for PR-scoped path gates in `.github/workflows/`.

A PR's files are ``git diff --merge-base BASE HEAD`` with ``HEAD`` the PR head commit
(``github.event.pull_request.head.sha``), never the synthetic merge checkout: that one is built on the current base
tip, so diffing it against an older ``pull_request.base.sha`` attributes the base branch's own commits to the PR.
Renames list both paths (``--no-renames``). Read-only; exit 2 on a git error or a path containing a newline, so a
gate never silently sees fewer files.

Usage: python3 tools/pr_changed_files.py BASE HEAD
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


class ChangedFilesError(RuntimeError):
    pass


def pr_changed_files(root: Path, base: str, head: str) -> list[str]:
    """Files ``head`` changes since its merge base with ``base``, sorted."""
    for rev in (base, head):
        if not rev or rev.startswith("-"):
            raise ChangedFilesError(f"invalid revision {rev!r}")
    proc = subprocess.run(
        ["git", "--no-optional-locks", "diff", "--name-only", "--no-renames", "-z", "--merge-base", base, head, "--"],
        cwd=root, capture_output=True, timeout=60, check=False)
    if proc.returncode != 0:
        raise ChangedFilesError(f"git diff failed: {os.fsdecode(proc.stderr).strip()}")
    paths = [os.fsdecode(p) for p in proc.stdout.split(b"\0") if p]
    if any("\n" in p for p in paths):
        raise ChangedFilesError("a changed path contains a newline")
    return sorted(paths)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    try:
        paths = pr_changed_files(Path.cwd(), argv[0], argv[1])
    except ChangedFilesError as exc:
        print(f"pr_changed_files: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write("".join(f"{p}\n" for p in paths))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
