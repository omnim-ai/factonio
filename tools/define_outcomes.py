#!/usr/bin/env python3
"""Generate or check the public documents of one Define run directory, offline.

Usage, for a Define Card:
    python3 -B tools/define_outcomes.py render DIR   # DIR/spec.md -> DIR/acceptance.md, created or replaced atomically
    python3 -B tools/define_outcomes.py check DIR    # read-only: is DIR/acceptance.md exactly what DIR/spec.md generates?

Usage, for a typed definition, which no Card or gate reads yet:
    python3 -B tools/define_outcomes.py validate < definition.json          # prints `valid`
    python3 -B tools/define_outcomes.py public UNIT < definition.json       # prints the public contract of that Unit ID
    python3 -B tools/define_outcomes.py render-definition DIR               # DIR/definition.json -> spec.md, acceptance.md
    python3 -B tools/define_outcomes.py check-definition DIR                # read-only: are both exactly what it generates?

Exit 0 on success, 1 with the reasons on stderr when refused, 2 on a usage error. A refusal leaves the previous documents
as they were, or says `views_unrestored`. No command writes anything else, needs a board or a forge, runs a submitted check, or repeats what it refused.
`validate` checks the definition alone: a document generated from it can still be refused as larger than 1 MiB.
`render` and `check` decide with `verification.define_outputs`, as the Define handoff and the plan review do, and need
markdown-it-py (the Hermes environment has it). The others decide with `verification.definition`.
"""

from __future__ import annotations

import argparse
import importlib
import os
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

SOURCE = Path(__file__).resolve().parent.parent / "src" / "factonio"
_PKG = "_factonio_define_outcomes"
_VIEWS = ("spec.md", "acceptance.md")
_BUSY = "views_busy: another command is writing the documents of this directory. Nothing was changed; try again when it is done."


def _load(name: str) -> types.ModuleType:
    # A synthetic package: the plugin's own __init__.py needs a Hermes runtime.
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(SOURCE)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(f"{_PKG}.{name}")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:  # argparse would quote the arguments
        self.exit(2, "usage: define_outcomes.py {render,check,render-definition,check-definition} DIR\n"
                     "       define_outcomes.py validate | public UNIT < definition.json\n")


def _render(directory: Path) -> list[str]:
    files, outputs = _load("foundation.run_files"), _load("verification.define_outputs")
    spec, _, entries = files.read_public_pair(directory)
    contract, failures = outputs.generate_contract(spec, directory / "holdout", entries)
    if contract is None:
        return list(failures)
    try:
        files.replace_public_document(directory, "acceptance.md", contract,
                                      lambda: files.read_public_document(directory, "spec.md") == spec)
    except BlockingIOError:
        return [_BUSY]
    except OSError:
        return ["acceptance_unwritable: acceptance.md could not be replaced: it is not a regular file, its directory is not "
                "writable, or spec.md changed meanwhile."]
    return []


def _check(directory: Path) -> list[str]:
    files, outputs = _load("foundation.run_files"), _load("verification.define_outputs")
    spec, acceptance, entries = files.read_public_pair(directory)
    return list(outputs.contract_failures(spec, acceptance, directory / "holdout", entries))


def _submitted() -> bytes:
    return sys.stdin.buffer.read(_load("foundation.run_files").DOCUMENT_MAX_BYTES + 1)


def _print(text: str) -> None:
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def _bounded(name: str, text: str) -> str:
    """The generated document ``text``, refused when its UTF-8 bytes exceed the limit every public document has."""
    if len(text.encode("utf-8")) > _load("foundation.run_files").DOCUMENT_MAX_BYTES:
        raise _load("verification.definition").DefinitionRefused(f"view_too_large: {name} would be larger than 1 MiB.")
    return text


def _validate(_: str) -> list[str]:
    _load("verification.definition").decode_definition(_submitted())
    _print("valid\n")
    return []


def _public(unit: str) -> list[str]:
    typed = _load("verification.definition")
    _print(_bounded("the contract of this Unit", typed.unit_acceptance_view(typed.decode_definition(_submitted()), unit)))
    return []


def _views(directory: Path) -> tuple[str, dict[str, str]]:
    """The exact `definition.json` of ``directory`` and the text of each document it generates."""
    files, typed = _load("foundation.run_files"), _load("verification.definition")
    entries = files.private_names(directory / "holdout")
    source, problem = files.read_public_document(directory, "definition.json")
    if source is None:
        raise typed.DefinitionRefused(f"definition_unreadable: definition.json {problem or 'is missing or empty'}.")
    definition = typed.decode_definition(source.encode("utf-8"))
    texts = dict(zip(_VIEWS, (typed.specification_view(definition), typed.acceptance_view(definition)), strict=True))
    for name, text in texts.items():
        if _load("verification.define_outputs").references_scenarios(_bounded(name, text), directory / "holdout", entries):
            raise typed.DefinitionRefused("definition_references_private_material: the definition names private verification "
                                          "material; describe the behaviour instead.")
    return source, texts


def _differing(directory: Path, source: str, texts: dict[str, str]) -> list[str]:
    read = _load("foundation.run_files").read_public_document
    failures = [f"view_differs: {name} is not exactly what definition.json generates. Correct definition.json if needed, "
                "then generate both documents again; never edit them by hand."
                for name, text in texts.items() if read(directory, name) != (text, "")]
    if read(directory, "definition.json") != (source, ""):
        failures.append("definition_changed: definition.json changed meanwhile.")
    return failures


def _render_definition(directory: Path) -> list[str]:
    files = _load("foundation.run_files")
    source, texts = _views(directory)
    failures: list[str] = []

    def settled() -> bool:
        failures.extend(_differing(directory, source, texts))
        return not failures

    try:
        files.replace_public_documents(directory, texts,
                                       lambda: files.read_public_document(directory, "definition.json") == (source, ""), settled)
    except files.NotRestored as exc:
        return [*failures, *(f"views_unrestored: {name} could not be " + (
            "removed. There was no such document before, so there is no backup." if backup is None else
            f"put back. Its previous version is kept beside it as {backup}.") for name, backup in exc.backups.items())]
    except BlockingIOError:
        return [_BUSY]
    except OSError:
        return failures or ["views_unwritable: spec.md and acceptance.md could not both be replaced: one is not a regular "
                            "file, their directory is not writable, or definition.json changed meanwhile."]
    return []


def _check_definition(directory: Path) -> list[str]:
    return _differing(directory, *_views(directory))


# Each action's one operand, what it does with it and what it says on success (``None``: it printed its own result).
_ACTIONS: dict[str, tuple[str, Callable[..., list[str]], str | None]] = {
    "render": ("DIR", _render, "acceptance.md generated from spec.md"),
    "check": ("DIR", _check, "acceptance.md matches spec.md"),
    "validate": ("", _validate, None),
    "public": ("UNIT", _public, None),
    "render-definition": ("DIR", _render_definition, "spec.md and acceptance.md generated from definition.json"),
    "check-definition": ("DIR", _check_definition, "spec.md and acceptance.md match definition.json"),
}


def _reasons(exc: Exception) -> list[str]:
    typed = sys.modules.get(f"{_PKG}.verification.definition")
    if isinstance(exc, getattr(typed, "DefinitionRefused", ())):
        return [str(exc)]
    # Any other text could name a host path or a private scenario.
    return ["documents_unverifiable: the documents or the scenario names beside them could not be read."]


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(prog="define_outcomes.py", allow_abbrev=False, description=__doc__,
                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=tuple(_ACTIONS))
    parser.add_argument("operand", nargs="?", metavar="DIR | UNIT", help="the run directory, or the Unit ID of `public`")
    args = parser.parse_args(argv)
    operand, act, done = _ACTIONS[args.action]
    if (args.operand is None) != (not operand):
        parser.error("operand")
    try:
        failures = act(Path(os.path.abspath(args.operand)) if operand == "DIR" else args.operand)
    except Exception as exc:
        failures = _reasons(exc)
    if failures:
        sys.stderr.write("".join(f"refused: {line}\n" for line in failures))
        return 1
    if done:
        print(done)
    return 0


if __name__ == "__main__":
    sys.exit(main())
