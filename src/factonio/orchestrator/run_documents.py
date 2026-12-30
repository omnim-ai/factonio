"""Run documents Verification Cards link: the direct Build Specification written at start, the Verify preflight that
refuses a round whose Specification does not exist, the immutable Acceptance Contract version a Behavior Check is
assigned, the versions an amendment Card starts from and hands over, and the digests of what a round's reviewers were
linked."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sqlite3
import stat
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import PLUGIN_ID, contract_version_path, get_root_hermes_home_path
from ..foundation.confined_fs import open_parent
from ..foundation.host_bindings import CardFence
from ..foundation.run_files import (
    DOCUMENT_MAX_BYTES, DocumentChanged, ScenariosUnusable, confined_document, document_text, intact_version,
    observe_public_document, private_names, read_private,
)
from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..foundation.validators import safe_workstream_dirname
from ..harness.checked_directory import open_checked_dir, publish_new_file
from ..verification.define_outputs import (
    INCONSISTENT, INELIGIBLE, ISSUED, MISSING, SUBMITTED, DefineCard, Gap, Read, Recorded, contract_failures, encode_record,
)
from ..verification.use_cases import ACCEPTANCE_DOCUMENT, REQUEST_RECORD, select_contract

DIGEST_MAX_BYTES = 1 << 26  # per file; a larger review input has no digest, so nothing can prove it unchanged
DIGEST_MAX_FILES = 1000
RECORD_MAX_BYTES = 1 << 14  # an amendment record holds identities and digests only

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class DocumentUnreadable(OSError):
    """A run document that exists but cannot be read whole as text."""


def _read_observed(path: Path, byte_count: int) -> Optional[bytes]:
    """At most the first ``byte_count`` bytes (all of them when negative) of ``path`` when it is a regular non-symlink
    file in a non-symlink directory (opened with ``O_NOFOLLOW``, checked with ``fstat``), else ``None``. A file that
    opened but failed or changed while it was read raises `OSError`: its bytes are no one version."""
    try:
        if path.parent.is_symlink():
            return None
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    except (OSError, ValueError):
        return None
    before = os.fstat(fd)
    if not stat.S_ISREG(before.st_mode):
        os.close(fd)
        return None
    with os.fdopen(fd, "rb") as fh:
        raw = fh.read(byte_count)
        after = os.fstat(fd)
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) \
            or len(raw) != (before.st_size if byte_count < 0 else min(byte_count, before.st_size)):
        raise DocumentUnreadable(f"{path.name} changed while it was read")
    return raw


def _read_regular_prefix(path: Path, byte_count: int) -> Optional[bytes]:
    """`_read_observed`, ``None`` for a failed read too."""
    try:
        return _read_observed(path, byte_count)
    except OSError:
        return None


def read_run_document(path: Path) -> Optional[bytes]:
    """The optional `acceptance.md` candidate check. The bytes of ``path`` when it is a regular non-symlink file of
    non-blank UTF-8 text and at most `DOCUMENT_MAX_BYTES` in a non-symlink directory, else ``None``. Opened with
    ``O_NOFOLLOW`` and checked with ``fstat``, so a symlink, a directory, a FIFO, an unreadable, malformed-path, empty,
    whitespace-only, oversized or non-UTF-8 file is no document. A file that changes while it is read raises `OSError`."""
    raw = _read_observed(path, DOCUMENT_MAX_BYTES + 1)
    if raw is None:
        return None
    try:
        document_text(raw)
    except ValueError:
        return None
    return raw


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
    return REQUEST_RECORD.format(digest)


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


@dataclass(frozen=True)
class AssignedContract:
    """The one immutable Acceptance Contract of a new Behavior Check: where it came from, its bytes' SHA-256 and the
    private version file the Card links."""

    source: str
    sha256: str
    path: Path

    @property
    def whole_document(self) -> bool:
        return self.source == ACCEPTANCE_DOCUMENT


def publish_private(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path``: a private directory in the run directory and a read-only owner-only file whatever the
    umask, atomically and never over an existing entry, which is left as it is: read it back."""
    home = get_root_hermes_home_path()
    run_fd, folder = open_parent(home, path.parent.relative_to(home).as_posix())
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir(folder, 0o700, dir_fd=run_fd)
            os.chmod(folder, 0o700, dir_fd=run_fd)
            os.fsync(run_fd)
        versions = open_checked_dir(run_fd, folder, 0o077, None, 0o700, f"{folder} is not a private directory")
    finally:
        os.close(run_fd)
    try:
        with contextlib.suppress(FileExistsError):
            publish_new_file(versions, path.name, data, partial=f".{path.name}.{uuid.uuid4().hex}.partial", mode=0o400,
                             exact_mode=True)
        os.fsync(versions)
    finally:
        os.close(versions)


def store_contract(workstream: str, data: bytes) -> tuple[str, Path]:
    """``(SHA-256, private file)`` of the content-addressed version holding ``data``, stored once; `OSError` unless it is
    that exact version."""
    digest = hashlib.sha256(data).hexdigest()
    path = contract_version_path(workstream, digest)
    store_version(path, data)
    return digest, path


def store_version(path: Path, data: bytes) -> None:
    """Store ``data`` once at ``path``, which its SHA-256 names; `OSError` unless that exact version is there."""
    home = get_root_hermes_home_path()
    if not intact_version(home, path):
        publish_private(path, data)
        if not intact_version(home, path):
            raise OSError(f"the entry {path} is not that exact private version; move it away")


def capture_contract(workstream: str, document: Optional[bytes], spec_path: Path
                     ) -> tuple[AssignedContract, Optional[bytes]]:
    """The contract of a new Behavior Check, stored before any Card links it, and the Specification bytes it was taken
    from (``None`` when ``document``, the eligible `acceptance.md`, supplied it). ``spec_path`` is read at most once.
    Raises ``ValueError``, `ImportError` or `OSError` when no contract is certain and stored."""
    spec = None if document is not None else _read_observed(spec_path, -1)
    source, data = select_contract(document, spec)
    digest, path = store_contract(workstream, data)
    return AssignedContract(source, digest, path), spec


# --- The contract an amendment Card starts from and the one it hands over ----------------------------------------------
#
# `retain_original` stores the version present when the Card is issued, and its record commits with the Card.
# `retain_submission` stores what each checked handoff delivers, under a name only that `kanban_complete` stores with its
# run: whether Hermes accepted a handoff, and which, is then read from the board (`amendment_history`), needs no
# notification and is never an earlier draft of the same run.


class ContractNotRetained(ValueError):
    """The public contract could not be read or stored for certain; nothing was issued or handed over, so try again."""


def board_id(board: Optional[str] = None) -> str:
    """What a record says instead of the path of its board."""
    return board_file_id(resolve_kanban_db_path(board))


def board_file_id(path: str | Path) -> str:
    """`board_id` of the board file ``path``."""
    return hashlib.sha256(os.fsencode(os.path.realpath(path))).hexdigest()


def amendment_record_path(workstream: str, name: str) -> Path:
    """The private record ``name`` of an amendment Card or of one of its handoffs; no directory is created."""
    return contract_version_path(workstream, name).parents[1] / "amendment-records" / f"{name}.record"


def _write_record(workstream: str, name: str, record: bytes) -> None:
    path = amendment_record_path(workstream, name)
    publish_private(path, record)
    if read_private(get_root_hermes_home_path(), path, RECORD_MAX_BYTES) != record:
        raise OSError("another record is stored there")


def _stored(workstream: str, document: Read) -> Recorded:
    """``document`` as a stored version; one that is missing or unusable is recorded as that."""
    text, problem = document
    if text is None:
        return Gap(INELIGIBLE if problem else MISSING)
    return store_contract(workstream, text.encode("utf-8"))[0]


def _generated_pair(directory: Path, acceptance: Read) -> bool:
    """Whether ``acceptance`` is shown to be what the Workstream's `spec.md` generates now: never while the hidden scenarios
    it must not name hold a link or special file, which the amendment may be there to remove."""
    spec, names = observe_public_document(directory, "spec.md"), None
    with contextlib.suppress(ScenariosUnusable):
        names = private_names(directory / "holdout")
    if observe_public_document(directory, "acceptance.md") != acceptance:
        raise DocumentChanged("acceptance.md changed while it was read")
    if names is None:
        return False
    failures = contract_failures(spec, acceptance, directory / "holdout", names)
    if any(line.startswith("use_cases_unverifiable") for line in failures):
        raise OSError("the documents cannot be parsed here")
    return not failures


def _original(workstream: str, generated: bool) -> Recorded:
    directory = contract_version_path(workstream, "").parents[1]
    document = observe_public_document(directory, "acceptance.md")
    if generated and document[0] is not None and not _generated_pair(directory, document):
        return Gap(INCONSISTENT)
    return _stored(workstream, document)


def retain_original(identity: Mapping[str, Any], *, board: Optional[str], generated: bool,
                    fence: Optional[CardFence]) -> CardFence:
    """Store the contract present now, before the amendment Card of ``identity`` exists. The result is the ``fence`` that
    Card is created under: its record commits with the Card or neither does. `ContractNotRetained` when a contract that may
    be sound could not be kept; one that is missing, unsafe or (``generated``) not what `spec.md` generates is recorded as
    such, since the amendment may repair it."""
    workstream, refusal = str(identity["workstream"]), ContractNotRetained(
        "the current Acceptance Contract could not be read and stored for certain, so no amendment Card was created. Try again.")
    try:
        contract, here = _original(workstream, generated), board_id(board)
    except OSError:
        raise refusal from None

    @contextlib.contextmanager
    def recorded() -> Iterator[Callable[[Any, str], None]]:
        with fence() if fence else contextlib.nullcontext() as last:
            def commit(conn: Any, card_id: str) -> None:
                try:
                    _write_record(workstream, card_id, encode_record(
                        ISSUED, {**identity, "board": here, "card_id": card_id}, contract))
                except OSError:
                    raise refusal from None
                if last is not None:
                    last(conn, card_id)
            yield commit
    return recorded


def retain_submission(card: DefineCard, document: Read, run_id: Optional[int]) -> str:
    """Store the exact ``document`` a checked handoff of the amendment ``card`` delivers and return the name its completion
    must carry (`SUBMISSION_KEY`). It proves nothing until a completed run does. `ContractNotRetained` when it could not
    be kept."""
    name = uuid.uuid4().hex
    try:
        if run_id is None:
            row = read_task_row(resolve_kanban_db_path(), card.card_id, "current_run_id")
            run_id = row["current_run_id"] if row else None
        _write_record(card.workstream, name, encode_record(
            SUBMITTED, submission_binding(card.workstream, card.card_id, board_id(), name, run_id), _stored(card.workstream, document)))
    except (OSError, sqlite3.Error):
        raise ContractNotRetained("the amended Acceptance Contract could not be stored for certain, so nothing was handed "
                                  "off. Call kanban_complete again.") from None
    return name


def submission_binding(workstream: str, card_id: str, board: str, name: str, run_id: Optional[int]) -> dict[str, Any]:
    """What the record of one handoff is bound to."""
    return {"workstream": workstream, "card_id": card_id, "board": board, "submission": name, "run_id": run_id}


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


def require_specification(path: Path) -> None:
    """``ValueError`` before any Card exists, naming the real reason (`document_refusal`), when the Specification every
    round links does not exist as a non-empty regular file."""
    reason = document_refusal(path)
    if reason is not None:
        action = _REFUSAL_ACTIONS.get(reason, "Make its path readable" if reason.startswith("could not") else
                                      "Replace it with a regular file holding the intended document")
        raise ValueError(f"Verify refused before creating any Card: the Specification linked by Code Check `{path}` "
                         f"{reason}. {action}, then run Verify again.")


def input_sha256(raw: Optional[bytes]) -> Optional[str]:
    """The digest of one review input read up to one byte past `DIGEST_MAX_BYTES`; ``None``: it proves nothing."""
    return None if raw is None or len(raw) > DIGEST_MAX_BYTES else hashlib.sha256(raw).hexdigest()


def _file_sha256(path: Path) -> Optional[str]:
    return input_sha256(_read_regular_prefix(path, DIGEST_MAX_BYTES + 1))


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
