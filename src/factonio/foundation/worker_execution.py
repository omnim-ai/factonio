"""Worker evidence from one JSON report: the exact value of a top-level key, or proof that the key is absent.

A worker sees long reports clipped, so this decides on the complete input or refuses. `worker_section` is how a worker
learns of it; `tools/report_field.py` is its command. Pure: the caller supplies the bytes.
"""

from __future__ import annotations

import json
import math
import shlex
from pathlib import Path
from typing import Any, NamedTuple, Optional

from .private_text import for_record
from .validators import no_duplicate_keys
from .vocabulary import is_utf8_text

FOUND, ABSENT = "found", "absent"
INCOMPLETE, INVALID, WITHHELD, UNSUPPORTED = "incomplete", "invalid", "withheld", "unsupported"
MAX_REPORT_BYTES = 8 * 1024 * 1024
MAX_REPORT_DEPTH = 64
MAX_SCALAR_CHARS = 1000


def definition_command(directory: Path) -> str:
    """Use the installed validator, even when the Card runs in an unrelated checkout."""
    import sys
    tool = Path(__file__).resolve().parents[3] / "tools" / "define_outcomes.py"
    command = shlex.join([sys.executable or "python3", "-B", str(tool), "validate"])
    source = shlex.quote(str(directory / "definition.json"))
    return ("Factonio makes `spec.md` and `acceptance.md` from the submitted definition. Check the file with:\n\n"
            f"```sh\n{command} < {source}\n```\n")


class FieldEvidence(NamedTuple):
    """``status`` and, only when it is `FOUND`, the value as one JSON scalar."""

    status: str
    scalar: str = ""


class _Number(str):
    """A JSON number exactly as the report wrote it (never rounded)."""


def _float(literal: str) -> _Number:
    if not math.isfinite(float(literal)):
        raise ValueError("number out of range")
    return _Number(literal)


def _constant(name: str) -> Any:
    raise ValueError("not a JSON number")


def _problem(report: dict[str, Any]) -> Optional[str]:
    """Validate the entire report before offering a verbatim scalar as evidence."""
    stack: list[tuple[Any, int]] = [(report, 1)]
    while stack:
        value, depth = stack.pop()
        if depth > MAX_REPORT_DEPTH:
            return UNSUPPORTED
        if isinstance(value, str) and not is_utf8_text(value):
            return INVALID
        if isinstance(value, dict):
            if not all(map(is_utf8_text, value)):
                return INVALID
            stack.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            stack.extend((child, depth + 1) for child in value)
    return WITHHELD if for_record(report) != report else None


def _scalar(value: Any) -> Optional[str]:
    """``value`` as a JSON scalar with every unprintable character escaped; ``None`` for a container or a long one."""
    if isinstance(value, (dict, list)):
        return None
    if isinstance(value, _Number):
        text = str(value)
    else:
        text = json.dumps(value, ensure_ascii=False)
        text = "".join(ch if ch.isprintable() else json.dumps(ch)[1:-1] for ch in text)
    return text if len(text) <= MAX_SCALAR_CHARS else None


def _selector_problem(key: str) -> Optional[str]:
    if not is_utf8_text(key) or not key.strip():
        return UNSUPPORTED
    return WITHHELD if for_record({key: "value"}) != {key: "value"} else None


def _parse(raw: bytes) -> Any:
    return json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicate_keys, parse_float=_float, parse_int=_Number,
                      parse_constant=_constant)


def lookup_field(raw: bytes, key: str, *, partial: bool = False) -> FieldEvidence:
    """The value of the literal top-level ``key`` in the JSON object ``raw``.

    `FOUND` and `ABSENT` need the complete object: one UTF-8 JSON object, unique keys and finite numbers at every depth,
    nothing after it, within the limits, and nothing restricted anywhere in it. Any other input is refused as a whole,
    without a value or a reason that quotes it. ``partial`` says the caller holds only an excerpt.
    """
    refused = _selector_problem(key) or (INCOMPLETE if partial else UNSUPPORTED if len(raw) > MAX_REPORT_BYTES else None)
    if refused:
        return FieldEvidence(refused)
    try:
        report = _parse(raw)
    except ValueError:  # also a decoding error
        return FieldEvidence(INVALID)
    except RecursionError:
        return FieldEvidence(UNSUPPORTED)
    if not isinstance(report, dict):
        return FieldEvidence(UNSUPPORTED)
    refused = _problem(report)
    if refused:
        return FieldEvidence(refused)
    if key not in report:
        return FieldEvidence(ABSENT)
    scalar = _scalar(report[key])
    return FieldEvidence(UNSUPPORTED) if scalar is None else FieldEvidence(FOUND, scalar)


def worker_section(plugin_dir: Path, python: str) -> str:
    """The prompt section every worker receives. Which Phase reads it is unknown here, so it names nothing a Phase may be
    forbidden: forge and source commands stay on the Cards allowed to use them."""
    command = shlex.join([python, "-B", str(plugin_dir / "tools" / "report_field.py")])
    return f"""## Evidence in this Card

This grants no access. Your Card, Phase skill and Information Barrier decide what you may read and run.

- **One field of a JSON report.** File and tool previews clip long lines and pages, so a key missing from one proves nothing. Pipe the whole report you may read: `<report command> | {command} --field='<key>'`. It prints `found <JSON scalar>` or `absent` for that top-level key. `incomplete`, `invalid`, `withheld` and `unsupported` are refusals, never absence. Add `--partial` when you hold only an excerpt.
- **Running a check.** Use the command and interpreter that the Card or the Repository's public docs and manifests declare, on the revision under test. An import that fails in your default `python3` says nothing about the project's environment.
- **Reporting a check.** It passed only if its own output shows the required cases ran and passed. An import, a probe, an exit code alone, zero cases or a skip leaves it unverified. Otherwise name what you observed: no supported interpreter, a missing package, a browser that did not launch, or a check that ran and failed. Do not install anything or bypass the project's runner to get a result.
"""
