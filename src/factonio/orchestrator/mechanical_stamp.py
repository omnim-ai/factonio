"""The public lines a Mechanical Verification receipt gives its warnings and Verify Cards: what it proved, what did not run
and the watched files it saw change. Pure text."""

from __future__ import annotations

from typing import Any, Mapping

from ..harness.journey_acceptance import ACCEPTED_KEY
from ..trail import scrub_public
from .common import mapping_or_empty

MAX_INLINE_WATCHED_FILES = 50


def optional_not_run(fields: Mapping[str, Any]) -> list[str]:
    """The public warnings of ``fields`` (a run's local fields or its receipt) about optional hooks that did not run."""
    return [str(scrub_public(line)) for line in fields.get("optional_not_run") or [] if isinstance(line, str)]


def escape_public_path(path: str) -> str:
    r"""``path`` with a backslash doubled, a backtick as ``\x60`` and every unprintable character as its Python
    ``repr`` escape (``\n``, ``\x00``, ``\u200b``, a lone surrogate): injective, printable and backtick-free."""
    return "".join(ch if ch.isprintable() and ch not in "`\\" else "\\x60" if ch == "`" else repr(ch)[1:-1]
                   for ch in path)


def _display_paths(paths: list[str]) -> list[str]:
    """``paths`` verbatim when every one is display-safe (a `public_watched_files` receipt, escaped exactly once),
    else ALL escaped by `escape_public_path` (a raw list): per list, never per path, so a raw literal ``\\x60``
    and an escaped backtick can never render alike."""
    return paths if all(p.isprintable() and "`" not in p for p in paths) else [escape_public_path(p) for p in paths]


def mv_proven_line(receipt: Mapping[str, Any]) -> str:
    """What the receipt proves (every declared check only when each optional hook passed), then what did not run."""
    hooks = [h for h in receipt.get("hook_results") or [] if isinstance(h, Mapping)]
    passed = sum(1 for h in hooks if h.get("ok") is True)
    ci = mapping_or_empty(receipt.get("ci_gate")).get("status")
    formal = mapping_or_empty(receipt.get("formal_spec")).get("status")
    not_run = optional_not_run(receipt)
    all_passed = not not_run and all(mapping_or_empty(h).get("ok") is True for h in receipt.get("optional_hook_results") or [])
    return (f"- Proven on this head: {passed}/{len(hooks)} required hooks passed (unit tests, lint, type checks and "
            f"every other {'declared' if all_passed else 'required'} check), Doctor and read-only probes ok, formal specs `{formal}`, "
            f"{'only owner-accepted journey loosening' if ACCEPTED_KEY in receipt else 'no gate loosening'}, remote CI "
            f"pre-gate `{ci}`\n" + "".join(f"- Not proven on this head: {line}\n" for line in not_run))


def watched_files_line(receipt: Mapping[str, Any]) -> str:
    """The Code Check review bullet for non-blocking ``watched_file_changes`` (``""`` when none): at most
    `MAX_INLINE_WATCHED_FILES` inline, then an explicit count of the omitted ones (all stay on the receipt)."""
    stored = receipt.get("watched_file_changes")
    items = dict.fromkeys(p for p in (stored if isinstance(stored, (list, tuple)) else []) if isinstance(p, str) and p)
    changed = [str(scrub_public(p)) for p in _display_paths(list(items))]
    if not changed:
        return ""
    more = len(changed) - MAX_INLINE_WATCHED_FILES
    suffix = (f" ... (+{more} more; all {len(changed)} watched files recorded on the Mechanical Verification receipt)"
              if more > 0 else "")
    return ("- Watched files changed vs the base (non-blocking; review them for indirect gate loosening): "
            + ", ".join(f"`{p}`" for p in changed[:MAX_INLINE_WATCHED_FILES]) + suffix + "\n")
