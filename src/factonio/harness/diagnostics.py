"""Local setup failures: retain the diagnosis and bound just the worker-supplied text."""

from typing import Any, Sequence

from ..foundation.vocabulary import HOLDOUT_REDACTED, is_utf8_text, fold_text
from ..trail.reader_text import excerpt, clip
from .schema import MAX_SHOWN_MUTATION_PATHS, PUBLIC_EXCERPT_CHARS


def diagnostic(text: str, hidden: Sequence[str] | None, limit: int | None = None) -> str:
    """Interpret terminal controls only after checking the original."""
    shown = fold_text(excerpt(text, hidden, None))
    return shown if limit is None else clip(shown, limit)


def report_line(value: str, limit: int, ellipsis: str) -> str:
    shown = diagnostic(value, ())
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in shown).split())
    return text if len(text) <= limit else clip(text, limit - len(ellipsis)).rstrip() + ellipsis


def format_setup_failure_error(*, exit_code: int | None, timed_out: bool, timeout: int | float,
                               shown_line: str = "",
                               limit: int = PUBLIC_EXCERPT_CHARS, label: str = "setup_command") -> str:
    why = f"timed out after {timeout:g}s" if timed_out else f"exited with code {exit_code}"
    text = f"{label} {why}; Mechanical Verification failed fast before Doctor, hooks and read-only probes"
    if not shown_line.strip():
        return text
    shown = clip(fold_text(shown_line.strip()), limit)
    return f"{text} (first output line: {shown})"


def _public_mutation_path(path: Any, hidden: Sequence[str] | None) -> str:
    if not is_utf8_text(path) or not path.isprintable():
        return HOLDOUT_REDACTED
    return excerpt(path, hidden, PUBLIC_EXCERPT_CHARS)


def sanitize_mutation_paths(paths: Sequence[str], *, hidden: Sequence[str] | None,
                            max_items: int = MAX_SHOWN_MUTATION_PATHS) -> str:
    """One unsafe path does not erase the other paths or the enclosing error."""
    unique = sorted({str(p) for p in paths})
    shown = ", ".join(_public_mutation_path(p, hidden) for p in unique[:max(0, max_items)])
    more = len(unique) - max(0, max_items)
    return shown + (f" (+{more} more)" if more > 0 else "")
