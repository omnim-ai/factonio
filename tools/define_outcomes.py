#!/usr/bin/env python3
"""Generate or check the public Acceptance Contract of one Define run directory, offline.

Usage:
    python3 -B tools/define_outcomes.py render DIR   # DIR/spec.md -> DIR/acceptance.md, created or replaced atomically
    python3 -B tools/define_outcomes.py check DIR    # read-only: is DIR/acceptance.md exactly what DIR/spec.md generates?

Exit 0 on success, 1 with the reasons on stderr when refused, 2 on a usage error. A refused `render` leaves the previous
`acceptance.md` as it was. Neither command writes anything else, needs a board or a forge, or repeats what it read. The
generated text and the comparison are `verification.define_outputs`, as the Define handoff and the plan review use it.
Needs markdown-it-py (the Hermes environment has it).
"""

from __future__ import annotations

import argparse
import importlib
import os
import sys
import types
from pathlib import Path
from typing import NoReturn

SOURCE = Path(__file__).resolve().parent.parent / "src" / "factonio"
_PKG = "_factonio_define_outcomes"


def _load(name: str) -> types.ModuleType:
    # A synthetic package: the plugin's own __init__.py needs a Hermes runtime.
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(SOURCE)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(f"{_PKG}.{name}")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:  # argparse would quote the arguments
        self.exit(2, "usage: define_outcomes.py {render,check} DIR\n")


def _render(directory: Path) -> list[str]:
    files, outputs = _load("foundation.run_files"), _load("verification.define_outputs")
    spec, _, entries = files.read_public_pair(directory)
    contract, failures = outputs.generate_contract(spec, directory / "holdout", entries)
    if contract is None:
        return list(failures)
    try:
        files.replace_public_document(directory, "acceptance.md", contract,
                                      lambda: files.read_public_document(directory, "spec.md") == spec)
    except OSError:
        return ["acceptance_unwritable: acceptance.md could not be replaced: it is not a regular file, its directory is not "
                "writable, or spec.md changed meanwhile."]
    return []


def _check(directory: Path) -> list[str]:
    files, outputs = _load("foundation.run_files"), _load("verification.define_outputs")
    spec, acceptance, entries = files.read_public_pair(directory)
    return list(outputs.contract_failures(spec, acceptance, directory / "holdout", entries))


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(prog="define_outcomes.py", allow_abbrev=False, description=__doc__,
                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("render", "check"))
    parser.add_argument("directory", metavar="DIR", help="the directory holding spec.md")
    args = parser.parse_args(argv)
    try:
        failures = (_render if args.action == "render" else _check)(Path(os.path.abspath(args.directory)))
    except Exception:  # its text could name a host path or a private scenario
        failures = ["documents_unverifiable: the documents or the scenario names beside them could not be read."]
    if failures:
        sys.stderr.write("".join(f"refused: {line}\n" for line in failures))
        return 1
    print("acceptance.md generated from spec.md" if args.action == "render" else "acceptance.md matches spec.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
