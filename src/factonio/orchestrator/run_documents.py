"""Run documents Verification Cards link: the direct Build Specification written at start and the Verify preflight
that refuses a round whose linked document is missing."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any, Mapping, Optional

from ..harness.checked_directory import publish_new_file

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


def _request_record(request: str) -> str:
    """The first line of a direct Build Specification: the digest of the owner's original (stripped) request, which
    identifies a retried start without reading the request back from document text."""
    digest = hashlib.sha256(request.strip().encode("utf-8")).hexdigest()
    return f"<!-- factonio direct-build request sha256:{digest} -->"


def render_direct_spec(request: str, *, title: str, mode: str, workstream: str) -> str:
    """The Specification of a direct Build (``quick`` / ``skip_define``) Workstream: its request record, then the
    owner's full request, verbatim in a fence longer than any backtick run it holds (its own headings stay inside the
    Goals section), as the Goals and Acceptance Criteria. Nothing is generated or inferred."""
    body = request.strip()
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", body)), default=0))
    heading = " ".join(title.split()) or workstream
    return (
        f"{_request_record(request)}\n"
        f"# {heading}\n\n"
        "## Goals and acceptance criteria\n\n"
        f"The owner's full request below, verbatim, is the Goals and Acceptance Criteria of this direct Build "
        f"Workstream (mode `{mode}`, Define skipped). No criteria were generated or inferred.\n\n"
        f"{fence}text\n{body}\n{fence}\n\n"
        "## Provenance\n\n"
        f"Recorded by the Factonio orchestrator when Workstream `{workstream}` started. The orchestrator owns this "
        "file and any later scope amendment.\n"
    )


def publish_direct_spec(path: Path, request: str, *, title: str, mode: str, workstream: str) -> bool:
    """Write the direct Build Specification of ``request`` to ``path`` atomically and never over an existing file, in
    a directory opened without following a symlink. ``False`` when ``path`` already exists with this exact request's
    record as its first line (a retried start; any amendment is kept). Raises ``ValueError`` (no Card is created) for
    any other existing entry, which is never overwritten or merged, or for a failed write."""
    if os.path.lexists(path):
        existing = read_run_document(path)
        if existing is not None and existing.split("\n", 1)[0] == _request_record(request):
            return False
        raise ValueError(
            f"Workstream `{workstream}` already has a Specification `{path}` that records a different request; it is "
            "not overwritten or merged. Start this request under a different title."
        )
    text = render_direct_spec(request, title=title, mode=mode, workstream=workstream)
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW)
    except OSError as exc:
        raise ValueError(f"could not open the run directory of {path}: {exc.strerror or exc}") from None
    try:
        publish_new_file(dir_fd, path.name, text.encode("utf-8"), partial=f".{path.name}.{os.getpid()}.partial",
                         mode=0o644)
        os.fsync(dir_fd)
    except OSError as exc:
        raise ValueError(f"could not write the direct Build Specification {path}: {exc.strerror or exc}") from None
    finally:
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
