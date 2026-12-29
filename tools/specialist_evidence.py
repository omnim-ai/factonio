#!/usr/bin/env python3
"""The repository evidence of one specialist review: a pinned comparison and its committed files, offline.

Usage (a specialist Card carries the whole command; only the first words change):
    specialist_evidence.py diff [PINS] -- TARGET              # every changed file
    specialist_evidence.py list SIDE [PINS] -- TARGET         # the files of one side
    specialist_evidence.py show SIDE PATH [PINS] -- TARGET    # one committed file

SIDE is `head`, `base` (the pinned base branch) or `diff-base` (the left side of the diff). TARGET is the Card's own
diff command: it selects the comparison and is never run. Reviewer definitions that a Change proposes are withheld, and the
answer says so. Exit 0 with evidence, 1 with `unavailable: <reason>` on stderr and nothing on stdout, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import importlib
import signal
import sys
import types
from pathlib import Path
from typing import NoReturn

SOURCE = Path(__file__).resolve().parent.parent / "src" / "factonio"
_PKG = "_factonio_specialist_evidence"
_WORDS = {"diff": 1, "list": 2, "show": 3}


def _load(name: str) -> types.ModuleType:
    # A synthetic package: the plugin's own __init__.py needs a Hermes runtime.
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(SOURCE)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(f"{_PKG}.{name}")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:  # argparse would quote the arguments
        self.exit(2, "usage: specialist_evidence.py {diff | list SIDE | show SIDE PATH} [PINS] -- TARGET\n")


def main(argv: list[str] | None = None) -> int:
    words = sys.argv[1:] if argv is None else argv
    parser = _Parser(prog="specialist_evidence.py", allow_abbrev=False, description=__doc__,
                     formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("--target", "--checkout", "--base", "--head", "--diff-base"):
        parser.add_argument(name, help="recorded by the Card for a numbered Change")
    if words[:1] in (["-h"], ["--help"]):
        parser.parse_args(words[:1])
    count = _WORDS.get(words[0], 0) if words else 0
    request, rest = words[:count], words[count:]  # by position, so a PATH may start with a dash
    if not count or "--" not in rest:
        parser.error("")
    split = rest.index("--")
    pins = parser.parse_args(rest[:split])
    try:
        scope, evidence = _load("repos.evidence_scope"), _load("repos.specialist_evidence")
        answer = evidence.read_evidence(request, rest[split + 1:], scope.Pins(**vars(pins)))
    except Exception as exc:  # any other error's text could name a host path or quote what is withheld
        reason = str(exc) if type(exc).__name__ == "EvidenceUnavailable" else "the evidence could not be read"
        sys.stderr.write(f"unavailable: {reason}. A review that needs this evidence is `inconclusive`.\n")
        return 1
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    sys.stderr.write(answer.note)
    sys.stderr.flush()
    sys.stdout.buffer.write(answer.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
