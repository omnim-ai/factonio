"""Run documents Verification Cards link: the direct Build Specification written at start and the Verify preflight
that refuses a round whose linked document is missing."""

from __future__ import annotations

import contextlib
import os
import re
import stat
from pathlib import Path
from typing import Any, Mapping, Optional

DOCUMENT_MAX_BYTES = 1 << 20

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def read_run_document(path: Path) -> Optional[str]:
    """The non-blank UTF-8 text of ``path`` when it is a regular non-symlink file of at most `DOCUMENT_MAX_BYTES` in a
    non-symlink directory, else ``None``. Opened with ``O_NOFOLLOW`` and checked with ``fstat``, so a symlink, a
    directory, a FIFO, an unreadable, malformed-path, empty, whitespace-only, oversized or non-UTF-8 file is no
    document."""
    try:
        if path.parent.is_symlink():
            return None
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    except (OSError, ValueError):
        return None
    try:
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return None
            raw = fh.read(DOCUMENT_MAX_BYTES + 1)
    except OSError:
        return None
    if len(raw) > DOCUMENT_MAX_BYTES:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if text.strip() else None


def render_direct_spec(request: str, *, title: str, mode: str, workstream: str) -> str:
    """The Specification of a direct Build (``quick`` / ``skip_define``) Workstream: the owner's full request, verbatim
    in a fence longer than any backtick run it holds (its own headings stay inside the Goals section), as the Goals
    and Acceptance Criteria. Nothing is generated or inferred."""
    body = request.strip()
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", body)), default=0))
    heading = " ".join(title.split()) or workstream
    return (
        f"# {heading}\n\n"
        "## Goals and acceptance criteria\n\n"
        f"The owner's full request below, verbatim, is the Goals and Acceptance Criteria of this direct Build "
        f"Workstream (mode `{mode}`, Define skipped). No criteria were generated or inferred.\n\n"
        f"{fence}text\n{body}\n{fence}\n\n"
        "## Provenance\n\n"
        f"Recorded by the Factonio orchestrator when Workstream `{workstream}` started. The orchestrator owns this "
        "file and any later scope amendment.\n"
    )


def publish_direct_spec(path: Path, text: str, request: str) -> bool:
    """Write the direct Build Specification ``text`` to ``path`` atomically and never over an existing file: a private
    partial file, synced, then hard-linked into place, in a directory opened without following a symlink. ``False``
    when ``path`` already records ``request`` (a retried start, or the orchestrator's amendment, is kept). Raises
    ``ValueError`` (no Card is created) for any other existing entry or a failed write."""
    if os.path.lexists(path):
        existing = read_run_document(path)
        if existing is not None and request.strip() in existing:
            return False
        raise ValueError(
            f"{path} already exists and does not record this request, so it is not overwritten; move it aside or "
            "start the Workstream under a different title."
        )
    partial = f".{path.name}.{os.getpid()}.partial"
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW)
    except OSError as exc:
        raise ValueError(f"could not open the run directory of {path}: {exc.strerror or exc}") from None
    try:
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=dir_fd)
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.link(partial, path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd, follow_symlinks=False)
        os.fsync(dir_fd)
    except OSError as exc:
        raise ValueError(f"could not write the direct Build Specification {path}: {exc.strerror or exc}") from None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(partial, dir_fd=dir_fd)
        os.close(dir_fd)
    return True


def linked_documents(ctx: Mapping[str, Any], *, behavior: bool) -> list[tuple[Path, str]]:
    """``(path, role)`` of every document the round's Cards link: Code Check (and every specialist) the Specification,
    Behavior Check (when ``behavior``) its selected Acceptance Contract, which falls back to the Specification."""
    spec = Path(ctx["common"]["spec_path"])
    acceptance = ctx.get("acceptance_path")
    if not behavior:
        return [(spec, "Specification linked by Code Check")]
    if acceptance is None:
        return [(spec, "Specification linked by Code Check and as the Behavior Check Acceptance Contract")]
    return [(spec, "Specification linked by Code Check"),
            (Path(acceptance), "Acceptance Contract linked by Behavior Check")]


def require_linked_documents(ctx: Mapping[str, Any], *, behavior: bool) -> None:
    """``ValueError`` before any Card exists when a document the round would link is not a readable document."""
    for path, role in linked_documents(ctx, behavior=behavior):
        if read_run_document(path) is None:
            raise ValueError(
                f"Verify refused before creating any Card: the {role} is missing, empty or not a regular file: "
                f"`{path}`. Create or restore the intended document at that path, then run Verify again."
            )
