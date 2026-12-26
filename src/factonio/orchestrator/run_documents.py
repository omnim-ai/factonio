"""Run documents Verification Cards link: the direct Build Specification written at start and the Verify preflight
that refuses a round whose linked document does not exist, and the digests of what a round's reviewers were linked."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import PLUGIN_ID, get_root_hermes_home_path
from ..foundation.run_files import DOCUMENT_MAX_BYTES, confined_document, document_text
from ..foundation.validators import safe_workstream_dirname
from ..harness.checked_directory import publish_new_file

DIGEST_MAX_BYTES = 1 << 26  # per file; a larger review input has no digest, so nothing can prove it unchanged
DIGEST_MAX_FILES = 1000

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _read_regular_prefix(path: Path, byte_count: int) -> Optional[bytes]:
    """At most the first ``byte_count`` bytes of ``path`` when it is a regular non-symlink file in a non-symlink
    directory (opened with ``O_NOFOLLOW``, checked with ``fstat``), else ``None``."""
    try:
        if path.parent.is_symlink():
            return None
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    except (OSError, ValueError):
        return None
    try:
        with os.fdopen(fd, "rb") as fh:
            return fh.read(byte_count) if stat.S_ISREG(os.fstat(fh.fileno()).st_mode) else None
    except OSError:
        return None


def read_run_document(path: Path) -> Optional[str]:
    """The optional `acceptance.md` candidate check. The non-blank UTF-8 text of ``path`` when it is a regular
    non-symlink file of at most `DOCUMENT_MAX_BYTES` in a
    non-symlink directory, else ``None``. Opened with ``O_NOFOLLOW`` and checked with ``fstat``, so a symlink, a
    directory, a FIFO, an unreadable, malformed-path, empty, whitespace-only, oversized or non-UTF-8 file is no
    document."""
    raw = _read_regular_prefix(path, DOCUMENT_MAX_BYTES + 1)
    if raw is None:
        return None
    try:
        return document_text(raw)
    except ValueError:
        return None


class DocumentUnreadable(OSError):
    """A run document that exists but cannot be read whole as text."""


def spec_token(workstream: str) -> str:
    """The identity of the current content of the Workstream's `spec.md`, read as the served plan reads it: ``absent``
    without one; `DocumentUnreadable` when it cannot be read whole as text, so it is never taken for known or unchanged.
    The run directory is never created."""
    home = get_root_hermes_home_path()
    text, token = confined_document(
        home, home / "plugin-data" / PLUGIN_ID / "runs" / safe_workstream_dirname(workstream) / "spec.md")
    if text is None and token != "absent":
        raise DocumentUnreadable("the Workstream's spec.md cannot be read whole as text; repair it first")
    return token


def _starts_with(path: Path, prefix: bytes) -> bool:
    """Whether the first bytes of ``path`` (`_read_regular_prefix`) are ``prefix``; reads only those bytes, so a
    document of any size is recognized."""
    return _read_regular_prefix(path, len(prefix)) == prefix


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
    """Write the direct Build Specification of ``request`` to ``path`` atomically, owner-only (exactly ``0600``: it
    holds the owner's private request) and never over an existing file, in a directory opened without following a
    symlink. ``False`` when ``path`` already exists with this exact request's record as its first line (a retried start; any amendment is kept). Raises ``ValueError`` (no Card is created) for
    any other existing entry, which is never overwritten or merged, or for a failed write."""
    if os.path.lexists(path):
        if _starts_with(path, f"{_request_record(request)}\n".encode("utf-8")):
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
                         mode=0o600, exact_mode=True)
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


def document_refusal(path: Path) -> Optional[str]:
    """Why ``path`` is no linked document, or ``None`` when it exists as a regular, non-symlink, non-empty file in a
    non-symlink directory. An existence check from ``lstat`` alone: the file is never read, so any size passes."""
    try:
        if path.parent.is_symlink():
            return "is not a regular file (its run directory is a symbolic link)"
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return "is missing"
    except ValueError:
        return "is not a valid path"
    except OSError as exc:
        return f"could not be checked ({exc.strerror or exc})"
    if stat.S_ISLNK(info.st_mode):
        return "is a symbolic link, not a regular file"
    if not stat.S_ISREG(info.st_mode):
        return "is not a regular file"
    return "is empty" if info.st_size == 0 else None


_REFUSAL_ACTIONS = {
    "is missing": "Create or restore the intended document at that path",
    "is empty": "Write the intended document into it",
}


def require_linked_documents(ctx: Mapping[str, Any], *, behavior: bool) -> None:
    """``ValueError`` before any Card exists, naming the real reason (`document_refusal`), when a document the round
    would link does not exist as a non-empty regular file."""
    for path, role in linked_documents(ctx, behavior=behavior):
        reason = document_refusal(path)
        if reason is not None:
            action = _REFUSAL_ACTIONS.get(reason, "Make its path readable" if reason.startswith("could not") else
                                          "Replace it with a regular file holding the intended document")
            raise ValueError(f"Verify refused before creating any Card: the {role} `{path}` {reason}. {action}, then "
                             "run Verify again.")


def _file_sha256(path: Path) -> Optional[str]:
    raw = _read_regular_prefix(path, DIGEST_MAX_BYTES + 1)
    return None if raw is None or len(raw) > DIGEST_MAX_BYTES else hashlib.sha256(raw).hexdigest()


def _raise(error: OSError) -> None:
    raise error


def _tree_sha256(root: Path) -> Optional[str]:
    """The digest of every file name and content under ``root``; ``None`` when any entry cannot be read whole as a
    regular file (a symbolic link included)."""
    try:
        found = [(Path(at) / name) for at, dirs, files in os.walk(root, onerror=_raise)
                 for name in (*files, *(d for d in dirs if (Path(at) / d).is_symlink()))]
    except OSError:
        return None
    if root.is_symlink() or not found or len(found) > DIGEST_MAX_FILES:
        return None
    listed = {os.fsencode(p.relative_to(root)).hex(): _file_sha256(p) for p in found}
    return None if None in listed.values() else \
        hashlib.sha256("\n".join(f"{k} {v}" for k, v in sorted(listed.items())).encode("ascii")).hexdigest()


def review_input_digests(ctx: Mapping[str, Any]) -> dict[str, Optional[str]]:
    """The SHA-256 of the Specification and, when the round links one, the approved Design directory its Code Check and
    specialist Cards name (never a path): what proves later that a reviewer would read the same inputs. ``None``: that
    input could not be read whole, so it proves nothing."""
    design = ctx["common"]["design_dir"]
    return {"specification": _file_sha256(Path(ctx["common"]["spec_path"])),
            **({} if design is None else {"design": _tree_sha256(Path(design))})}
