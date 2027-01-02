"""Run documents Verification Cards link: the direct Build Specification written at start, the Verify preflight that
refuses a round whose Specification does not exist, the immutable Acceptance Contract version a Behavior Check is
assigned, the versions an amendment Card starts from and hands over, and the digests of what a round's reviewers were
linked."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from .. import ledger
from ..ledger.plans import governing_plan
from ..projections.plan_source import observe_plan, recorded_document
from ..verification.define_outputs import AmendmentRevision, Gap, Version, UNREADABLE, UNFINISHED
from ..verification.definition import Definition
from ..verification.plan_review import Plan, PlanRefused
from ..config.config import contract_version_path, get_root_hermes_home_path
from ..config.config.settings import private_digest
from ..foundation.confined_fs import open_parent
from ..foundation.host_bindings import CardFence
from ..foundation.run_files import AmendmentSourceUnavailable, intact_version, stamp
from ..foundation.private_text import for_record
from ..foundation.store_kanban import board_id as board_id
from ..foundation.validators import validate_workstream_slug
from ..harness.checked_directory import open_checked_dir, publish_new_file
from ..verification.use_cases import ACCEPTANCE_DOCUMENT

REQUEST_RECORD = "<!-- factonio direct-build request {} -->"

DIGEST_MAX_BYTES = 1 << 26  # per file; a larger review input has no digest, so nothing can prove it unchanged
DIGEST_MAX_FILES = 1000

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


def _starts_with(path: Path, prefix: bytes) -> bool:
    """Whether the first bytes of ``path`` (`_read_regular_prefix`) are ``prefix``; reads only those bytes, so a
    document of any size is recognized."""
    return _read_regular_prefix(path, len(prefix)) == prefix


def document_copy(text: str, name: str) -> str:
    """Project a definition as data, not serialized prose: withholding must not break its JSON."""
    if name != "definition.json":
        return str(for_record(text, writing=True))
    fields = json.loads(text)
    clean = for_record(fields, writing=True)
    return text if fields == clean else json.dumps(clean, ensure_ascii=False, indent=2) + "\n"


def seal(data: bytes, mark: str, *, name: str = "") -> bytes:
    """The safe copy and the mark of the original. The file checksum covers both."""
    return stamp(document_copy(data.decode("utf-8"), name).encode("utf-8"), mark)


def request_record(request: str) -> str:
    """The first line of a direct Build Specification: the private digest of the owner's original (stripped) request, which
    identifies a retried start without reading the request back from document text."""
    return REQUEST_RECORD.format(private_digest(request.strip().encode("utf-8")))


def render_direct_spec(request: str, *, title: str, mode: str, workstream: str) -> str:
    """The Specification of a direct Build (``quick`` / ``skip_define``) Workstream: its request record, then the
    owner's request in a fence longer than any backtick run it holds. Nothing is generated or inferred."""
    mark = request_record(request)
    body = document_copy(request.strip(), "spec.md")
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", body)), default=0))
    heading = " ".join(document_copy(title, "spec.md").split()) or workstream
    return (
        f"{mark}\n"
        f"# {heading}\n\n"
        "## Goals and acceptance criteria\n\n"
        f"The owner's request below, with private material withheld, is the Goals and Acceptance Criteria of this direct Build "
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
        if _starts_with(path, f"{request_record(request)}\n".encode("utf-8")):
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


def store_contract(workstream: str, data: bytes, *, name: str = "") -> tuple[str, Path]:
    """``(SHA-256, private file)`` of the content-addressed version holding ``data`` and its last line (`run_files.seal`), stored
    once; `OSError` unless it is that exact version."""
    data = seal(data, private_digest(data), name=name)
    home, digest = get_root_hermes_home_path(), hashlib.sha256(data).hexdigest()
    path = contract_version_path(workstream, digest)
    if not intact_version(home, path):
        publish_private(path, data)
        if not intact_version(home, path):
            raise OSError(f"the entry {path} is not that exact private version; move it away")
    return digest, path


def before_request(repo: Mapping[str, Any], stream: str, key: str) -> Plan:
    """The version to revise is the one immediately before this outstanding action."""
    events = ledger.read(stream)
    active = governing_plan(events).request
    if not active or key != f"decision:{active.id}":
        raise PlanRefused("A newer plan was requested.")
    return observe_plan(repo, stream, events[:active.n - 1])


class DraftChanged(ValueError):
    """The saved copy hides a part of the plan, and the draft promises something else than what was handed over."""


def _keeps_promise(draft: str, plan: Plan) -> bool:
    from ..verification.definition import decode_definition
    from ..verification.retry_assessment import promise_digest

    try:
        return promise_digest(decode_definition(draft.encode())) == plan.promise_digest
    except ValueError:
        return False


def restore_draft(plan: Plan) -> None:
    """A revision starts from the checked bytes, even if somebody has edited the output paths."""
    from ..config.config import run_data_dir
    from ..foundation.run_files import read_public_document, replace_public_documents

    def original(text: str) -> bool:
        # The saved bytes end with the mark of the original. Filtering either text again would compare two filters.
        return hashlib.sha256(stamp(plan.definition_text.encode(), private_digest(text.encode()))).hexdigest() == plan.definition_digest

    directory = run_data_dir(plan.target.workstream)
    if plan.definition_text and original(plan.definition_text):
        replace_public_documents(directory, {"definition.json": plan.definition_text}, lambda: True)
        return
    # A masked version cannot restore the draft. The worker's own file stays in place while it keeps the promise: an editor
    # may have added a line break. The revision is handed over and checked again in any case.
    draft, _ = read_public_document(directory, "definition.json")
    if not draft or not (original(draft) or _keeps_promise(draft, plan)):
        raise DraftChanged("definition.json no longer holds the promise of this plan, and the saved copy hides a part of it. "
                           "The work can start once the original definition.json is back.")


def amendment_source(repo: Mapping[str, Any], stream: str, key: str | None, board: str | None) -> Plan:
    try:
        plan = before_request(repo, stream, key) if key else observe_plan(repo, stream, ledger.read(stream))
    except (PlanRefused, OSError, ValueError) as exc:
        raise AmendmentSourceUnavailable() from exc
    if not plan.adopted or plan.target.board != board_id(board):
        raise ValueError("The Workstream has no adopted plan to amend on this board.")
    return plan


def amendment_fence(plan: Plan, reason: str, unit: str | None, fence: CardFence | None) -> CardFence:
    @contextlib.contextmanager
    def recorded() -> Iterator[Callable[[Any, str], None]]:
        with fence() if fence else contextlib.nullcontext() as last:
            def commit(conn: Any, card_id: str) -> None:
                if last:
                    last(conn, card_id)
                restore_draft(plan)
                if not fence:
                    request = ledger.New("action.requested", "orchestrator", dict(kind="amendment", reason=reason,
                                                                                unit=unit, version=plan.version))
                    end = ledger.New("action.settled", "system", {"outcome": "done", "result": {"card_id": card_id}},
                                     cause=ledger.PREVIOUS)
                    ledger.append(plan.target.workstream, lambda _: [request, end])
            yield commit
    return recorded


def record_request(stream: str, board: Optional[str], **accepted: Any) -> None:
    """Keep the original request and the board it belongs to for later plan revisions."""
    from .build_delivery import accept_request
    accepted["board"] = board_id(board)
    ledger.append(stream, lambda events: [accept_request(stream, events, accepted)])


def original_promise(events: list[ledger.Event], request: ledger.Event) -> str | None:
    from ..verification.retry_assessment import DIGEST_REASONS

    if request.data["reason"] not in DIGEST_REASONS:
        return None
    prior = governing_plan(events[:request.n - 1])
    if not prior.submission:
        raise ValueError("The original promise is unavailable.")
    return recorded_promise(prior.submission)[1]


def recorded_promise(submission: ledger.Event) -> tuple[Definition, str]:
    from ..projections.plan_source import promise_mark, recorded_definition

    definition = recorded_definition(submission)
    return definition, promise_mark(submission, definition)


def _contract_side(stream: str, submission: ledger.Event | None) -> Gap | Version:
    if submission is None:
        return Gap(UNFINISHED)
    digest = submission.data["documents"]["acceptance.md"]
    try:
        text = recorded_document(stream, "acceptance.md", digest).text
    except (OSError, ValueError):
        return Gap(UNREADABLE)
    return Version(digest, text.encode()) if text else Gap(UNREADABLE)


def amendment_revision(workstream: str, card_id: str, *, board: str | None = None) -> AmendmentRevision:
    """The two public contracts, independently checked. No Card, run or working file is evidence."""
    validate_workstream_slug(workstream)
    events = ledger.read(workstream)
    by_id = {event.id: event for event in events}
    for event in events:
        if event.type != "action.settled" or event.data.get("result", {}).get("card_id") != card_id:
            continue
        request = by_id[event.cause or ""]
        if request.data.get("kind") != "amendment" and not request.data.get("requests_plan"):
            continue
        before = governing_plan(events[:request.n - 1])
        if not before.origin or before.origin.data["board"] != board_id(board) or not before.adoption:
            break
        result = next((e for e in reversed(events) if e.type == "plan.submitted" and e.cause == request.id
                       and e.data["card_id"] == card_id), None)
        return AmendmentRevision(workstream, card_id, before.origin.data["repository"], request.data["unit"],
                                 request.data["reason"], request.cause, "completed" if result else UNFINISHED,
                                 result.data["run_id"] if result else None, _contract_side(workstream, before.submission),
                                 _contract_side(workstream, result))
    raise ValueError("No such amendment on this board.")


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


def input_digest(raw: Optional[bytes]) -> Optional[str]:
    """The private digest of one review input read up to one byte past `DIGEST_MAX_BYTES`; ``None``: it proves nothing."""
    return None if raw is None or len(raw) > DIGEST_MAX_BYTES else private_digest(raw)


def _file_digest(path: Path) -> Optional[str]:
    return input_digest(_read_regular_prefix(path, DIGEST_MAX_BYTES + 1))


def _raise(error: OSError) -> None:
    raise error


def _tree_digest(root: Path) -> Optional[str]:
    """The digest of every file name and content under ``root``; ``None`` when any entry cannot be read whole as a
    regular file (a symbolic link included)."""
    try:
        found = [(Path(at) / name) for at, dirs, files in os.walk(root, onerror=_raise)
                 for name in (*files, *(d for d in dirs if (Path(at) / d).is_symlink()))]
    except OSError:
        return None
    if root.is_symlink() or not found or len(found) > DIGEST_MAX_FILES:
        return None
    listed = {os.fsencode(p.relative_to(root)).hex(): _file_digest(p) for p in found}
    return None if None in listed.values() else private_digest(listed)


def review_input_digests(ctx: Mapping[str, Any]) -> dict[str, Optional[str]]:
    """The private digest of the Specification and, when the round links one, the approved Design directory its Code Check and
    specialist Cards name (never a path): what proves later that a reviewer would read the same inputs. ``None``: that
    input could not be read whole, so it proves nothing."""
    design = ctx["common"]["design_dir"]
    return {"specification": _file_digest(Path(ctx["common"]["spec_path"])),
            **({} if design is None else {"design": _tree_digest(Path(design))})}
