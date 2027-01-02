#!/usr/bin/env python3
"""Print one top-level field of the complete JSON report on stdin. Run it with Hermes's Python, as the worker's section says.

Usage:
    <report command> | python3 tools/report_field.py --field KEY [--partial]

Prints `found <JSON scalar>` or `absent` and exits 0. Any other report is refused as a whole with exit 1: `incomplete`
(`--partial`, or stdin failed), `invalid` (not one well-formed JSON value with unique keys), `withheld` (something in it is
restricted: a credential or a barrier reference; or Hermes cannot be asked) or `unsupported` (not an object, not a scalar, or
over a limit). It takes no path and never quotes the report or its arguments.
"""

from __future__ import annotations

import argparse
import importlib
import sys
import types
from pathlib import Path
from typing import NoReturn

SOURCE = Path(__file__).resolve().parent.parent / "src" / "factonio"
_PKG = "_factonio_report_field"


def _load_core() -> types.ModuleType:
    # A synthetic package: the plugin's own __init__.py needs a Hermes runtime.
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(SOURCE)]
        sys.modules[_PKG] = pkg
        from hermes_filter import bind_filter

        bind_filter(package=_PKG)
    return importlib.import_module(f"{_PKG}.foundation.worker_execution")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:  # argparse would quote the arguments
        self.exit(2, "usage: <report command> | report_field.py --field KEY [--partial]\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(prog="report_field.py", allow_abbrev=False, description=__doc__,
                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--field", action="append", required=True, metavar="KEY", help="one literal top-level key")
    parser.add_argument("--partial", action="store_true", help="the report is only an excerpt")
    args = parser.parse_args(argv)
    if len(args.field) != 1 or sys.stdin is None or sys.stdin.isatty():
        parser.error("")
    core = _load_core()
    partial = args.partial
    try:
        raw = sys.stdin.buffer.read(core.MAX_REPORT_BYTES + 1)
    except OSError:
        raw, partial = b"", True
    evidence = core.lookup_field(raw, args.field[0], partial=partial)
    sys.stdout.buffer.write(" ".join(filter(None, evidence)).encode("utf-8") + b"\n")
    return 0 if evidence.status in (core.FOUND, core.ABSENT) else 1


if __name__ == "__main__":
    sys.exit(main())
