#!/usr/bin/env python3
"""Shrink-only JSON-array baseline ratchet (standalone, stdlib only).

Materialized by `hermes factonio harness init` as `.factonio/baseline_ratchet.py` next to a known-violations
baseline (for example dependency-cruiser's ``--ignore-known`` file).

Usage:
    python3 .factonio/baseline_ratchet.py <baseline.json> [--base REF] [--root .]

The live ``<baseline.json>`` (root-relative, a regular non-symlink file holding a JSON array) is compared with its
copy at ``merge-base(--base, HEAD)`` (``--base`` defaults to ``FACTONIO_BASE_REF``, else ``HEAD``). Entries are
compared by canonical JSON (sorted keys, compact) as a multiset: each live entry may occur at most as often as at
the base.

Exit 0 when the baseline is new (absent at the base), equal or shrunk; 1 when any entry was added or its count
increased (the number of added entries is printed); 2 when the file is not an array, unreadable, a symlink or
outside the root. Read-only towards git (every probe uses ``--no-optional-locks``).
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, List, Optional, Sequence


# --- pure core -------------------------------------------------------------------------------------------------

def canonical(entry: Any) -> str:
    return json.dumps(entry, sort_keys=True, separators=(",", ":"))


def ratchet_additions(base: Sequence[Any], live: Sequence[Any]) -> int:
    """Number of live entries beyond their count in ``base`` (``0``: equal or shrunk)."""
    allowed = Counter(canonical(entry) for entry in base)
    grown = Counter(canonical(entry) for entry in live)
    return sum(max(0, count - allowed[key]) for key, count in grown.items())


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-standard JSON constant {name}")


def parse_array(text: str, label: str) -> List[Any]:
    """The JSON array in ``text``; `ValueError` for invalid JSON, ``NaN`` / ``Infinity`` or a non-array."""
    try:
        doc = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{label} is not valid JSON: {str(exc)[:200]}") from None
    if not isinstance(doc, list):
        raise ValueError(f"{label} must hold a JSON array")
    return doc


# --- thin shell ------------------------------------------------------------------------------------------------

def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "--no-optional-locks", *args], cwd=root, capture_output=True, text=True,
                          timeout=120)


def resolve_baseline(root: Path, raw: str) -> str:
    """Root-relative POSIX path of ``raw``; `ValueError` when it leaves the root."""
    real_root = os.path.realpath(root)
    parent = os.path.realpath(os.path.join(real_root, os.path.dirname(raw) or os.curdir))
    rel = os.path.relpath(os.path.join(parent, os.path.basename(raw)), real_root)
    if not os.path.basename(raw) or rel.split(os.sep)[0] == os.pardir:
        raise ValueError(f"{raw!r} is outside the root {str(root)!r}")
    return Path(rel).as_posix()


def read_live(root: Path, rel: str) -> List[Any]:
    """The live array; `ValueError` / `OSError` for a symlink, a non-regular file or unreadable content."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(os.path.join(os.path.realpath(root), rel), flags)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError(f"{rel} must be a regular file")
        return parse_array(handle.read().decode("utf-8"), rel)


def read_base(root: Path, base: str, rel: str) -> Optional[List[Any]]:
    """The array at ``merge-base(base, HEAD)``, ``None`` when the file does not exist there."""
    if not base or base.startswith("-"):
        raise ValueError(f"base ref must be non-empty and not start with '-': {base!r}")
    merge_base = _git(root, "merge-base", base, "HEAD")
    if merge_base.returncode != 0:
        raise ValueError(f"git merge-base {base} HEAD failed: {merge_base.stderr.strip()[-300:]}")
    spec = f"{merge_base.stdout.strip()}:./{rel}"
    if _git(root, "cat-file", "-e", spec).returncode != 0:
        return None
    shown = _git(root, "show", spec)
    if shown.returncode != 0:
        raise ValueError(f"git show {spec} failed: {shown.stderr.strip()[-300:]}")
    return parse_array(shown.stdout, f"{rel} at {base}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Shrink-only JSON-array baseline ratchet against the merge-base.")
    parser.add_argument("baseline", help="root-relative JSON array file")
    parser.add_argument("--base", default=os.environ.get("FACTONIO_BASE_REF") or "HEAD")
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        rel = resolve_baseline(root, args.baseline)
        live = read_live(root, rel)
        base = read_base(root, args.base, rel)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"baseline_ratchet: error: {exc}", file=sys.stderr)
        return 2
    added = 0 if base is None else ratchet_additions(base, live)
    if added:
        print(f"baseline_ratchet: {rel}: {added} added entr{'y' if added == 1 else 'ies'} vs merge-base of "
              f"{args.base}; fix them instead of baselining")
        return 1
    print(f"baseline_ratchet: {rel}: {'new baseline' if base is None else 'ok'} ({len(live)} entries)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
