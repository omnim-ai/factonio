"""The typed Define results of a Workstream on disk and on its board (Domain Operations). `verification.definition.submission`
decides what they prove. No online command or gate reads them yet.

A Define run writes `definition.json` and its two documents into its own draft directory. `retain_definition` keeps the exact
bytes as private immutable versions and, last, the receipt that binds them to the run. That is inert until Hermes stores its
version with the run's completion. `current_definition` starts again from the board and the Decision Trail on every call.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import os
import sqlite3
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..config.config import contract_version_path, get_root_hermes_home_path
from ..foundation.confined_fs import open_confined, open_parent
from ..foundation.run_files import DOCUMENT_MAX_BYTES, confined_document, private_names, read_private
from ..foundation.store_kanban import WORKSTREAM_SELECT, chunked_in_query, open_kanban_ro, read_task_row, resolve_kanban_db_path
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import WORKER_PROFILE, StateUnknown
from ..projections.plan_source import DefineResults, StoreFacts, define_origins, observe_results, origin_slugs
from ..repos.plan_policy import registered_repository
from ..verification.define_outputs import references_scenarios
from ..verification.definition import (
    AMBIGUOUS, CONFLICT, FOREIGN, MISSING, UNAVAILABLE, CheckedResult, Completion, Definition, DefinitionRefused, Documents,
    EvidenceRefused, Origin, PastResult, Submission, bind_submission, check_running, credit, damaged, decode_submission,
    encode_submission, may_be_altered, named_version, open_result, past_result, proven_chain, recover, unprovable,
)
from ..verification.plan_review import DEFINE, SYNTHESIS, NotReady, PlanRefused, unread_producers
from .common import facade
from .plan_review import read_stores
from .run_documents import board_file_id, publish_private, store_version

RECEIPT_MAX_BYTES = 1 << 20
_DOCUMENTS = ("definition.json", "spec.md", "acceptance.md")


@contextlib.contextmanager
def evidence_reads() -> Iterator[None]:
    """`EvidenceRefused` for a store, setting or file that could not be read or written: its own text can name a path."""
    try:
        yield
    except DefinitionRefused:
        raise
    except PlanRefused as exc:  # a fixed public sentence
        raise EvidenceRefused(UNAVAILABLE, str(exc)) from None
    except (StateUnknown, sqlite3.Error, OSError, ValueError):
        raise EvidenceRefused(UNAVAILABLE, "the board, the Decision Trail or a stored file could not be read or written.") \
            from None


def run_file(workstream: str, folder: str, name: str) -> Path:
    """An evidence file of the Workstream; no directory is created."""
    return contract_version_path(workstream, "").parents[1] / folder / name


def version_file(workstream: str, sha256: str) -> Path:
    return run_file(workstream, "definition-versions", f"{sha256}.txt")


def read_receipt(workstream: str, name: str) -> Optional[bytes]:
    """The stored receipt ``name``, ``None`` when it is missing or is no private regular file."""
    try:
        return read_private(get_root_hermes_home_path(), run_file(workstream, "definition-receipts", name), RECEIPT_MAX_BYTES)
    except OSError:
        return None


def write_receipt(workstream: str, name: str, receipt: bytes,
                  held: Optional[contextlib.AbstractContextManager[None]] = None) -> None:
    """Store ``receipt`` once. The same receipt again changes nothing; another one under its name is refused and kept.
    ``held`` is entered first: it refuses, or keeps what the receipt says true until the receipt is on disk. A call that is
    refused or fails leaves no receipt that was not there before."""
    path = run_file(workstream, "definition-receipts", name)
    staged = path.with_name(f".{name}.{uuid.uuid4().hex}.staged")
    with held or contextlib.nullcontext():
        try:
            publish_private(staged, receipt)
            if read_receipt(workstream, staged.name) != receipt:
                raise EvidenceRefused(UNAVAILABLE, "a receipt could not be stored for certain. Try again.")
        except (OSError, EvidenceRefused):
            with contextlib.suppress(OSError):
                staged.unlink()
            raise
        if not _adopt(staged, path) and read_receipt(workstream, name) != receipt:
            raise EvidenceRefused(CONFLICT, "another receipt is stored under this identity. Nothing was replaced.")


def _adopt(staged: Path, path: Path) -> bool:
    """Give the checked file ``staged`` the name ``path`` beside it; ``False`` when that is taken. No read accepts a file with
    two names, so the receipt starts to count with the removal of the first one, after which nothing can fail."""
    home = get_root_hermes_home_path()
    folder, _ = open_parent(home, path.relative_to(home).as_posix())
    try:
        try:
            os.link(staged.name, path.name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
        except OSError as exc:
            os.unlink(staged.name, dir_fd=folder)
            if isinstance(exc, FileExistsError):
                return False
            raise
        try:
            os.fsync(folder)
        except OSError:
            os.unlink(path.name, dir_fd=folder)  # first: were ``staged`` removed before it, the receipt would count
            os.unlink(staged.name, dir_fd=folder)
            raise
        os.unlink(staged.name, dir_fd=folder)
        with contextlib.suppress(OSError):  # a power loss can bring the first name back: the receipt then counts for nothing
            os.fsync(folder)
        return True
    finally:
        os.close(folder)


def read_version(workstream: str, sha256: str) -> bytes:
    """The stored document ``sha256`` names; refused unless the bytes returned are exactly those."""
    try:
        data = read_private(get_root_hermes_home_path(), version_file(workstream, sha256), DOCUMENT_MAX_BYTES)
    except OSError:
        raise EvidenceRefused(MISSING, "a stored document is missing or cannot be read.") from None
    if hashlib.sha256(data).hexdigest() != sha256:
        damaged()
    return data


@dataclass(frozen=True)
class Observed:
    """One read of the board, the Decision Trail and the registry."""

    repo: Mapping[str, Any]
    facts: StoreFacts
    results: DefineResults
    completions: tuple[Completion, ...]  # of every Card that delivers a plan, by run; the producer's is the last
    unread: tuple[str, ...]  # the Cards that deliver a plan by the Decision Trail, but not by this board read

    def require_whole(self) -> None:
        """Refuse to say which result is current, or what came before one, while a recorded Define Card is not read."""
        if self.unread:
            raise EvidenceRefused(MISSING, f"the Decision Trail records Define Card {', '.join(self.unread)}, but the board does "
                                           "not show it as it was issued, so the Define results are not all known. Assign it to "
                                           f"{WORKER_PROFILE} again or restore it from a backup, then try again. If "
                                           "neither is possible, start a new Workstream.")

    def origin(self, card_id: str, run_id: int) -> Origin:
        found = define_origins(self.repo, self.facts, self.results).get(card_id)
        if found is None:
            raise EvidenceRefused(AMBIGUOUS, "no single reserved record shows that Factonio issued this Define Card here.")
        return _origin(self.results, found, card_id, run_id)


def _origin(results: DefineResults, issued: tuple[str, str, str], card_id: str, run_id: int) -> Origin:
    issuance, kind, mode = issued
    target = results.target
    return Origin(board_file_id(target.board), target.repository, target.workstream, mode, issuance, kind, card_id, run_id)


def _run_events(facts: StoreFacts, card_ids: Sequence[str]) -> dict[int, list[tuple[str, Any]]]:
    """How the board says each run of ``card_ids`` was completed and edited. Read after ``facts``, so it has every edit they show."""
    conn = open_kanban_ro(Path(facts.board), strict=True)
    if conn is None:
        raise sqlite3.OperationalError("the board is missing")
    events: dict[int, list[tuple[str, Any]]] = {}
    with contextlib.closing(conn):
        for run_id, kind, payload in chunked_in_query(
                conn, "SELECT run_id, kind, payload FROM task_events WHERE task_id IN ({placeholders}) AND run_id IS NOT NULL "
                "AND kind IN ('completed', 'edited') ORDER BY id", card_ids):
            events.setdefault(int(run_id), []).append((kind, payload))
    return events


def _stored_by(workstream: str, card_id: str, run_id: int) -> set[str]:
    """Every version that the run stored a submission under, whether or not its completion named it."""
    found = set()
    with contextlib.suppress(FileNotFoundError):
        for name in os.listdir(run_file(workstream, "definition-receipts", "")):
            with contextlib.suppress(EvidenceRefused):
                origin = decode_submission(read_receipt(workstream, name), name).origin
                if (origin.card_id, origin.run_id) == (card_id, run_id):
                    found.add(name)
    return found


def observe(workstream: str) -> Observed:
    validate_workstream_slug(workstream)
    facts = read_stores(workstream)
    slugs = origin_slugs(facts.rows)
    if len(slugs) != 1:
        raise EvidenceRefused(AMBIGUOUS, "the Decision Trail does not name one Repository for this Workstream.")
    [slug] = slugs
    repo = registered_repository(slug, facade().get_repo)
    results = observe_results(repo, workstream, facts)
    issued = define_origins(repo, facts, results)
    ended = {(card_id, int(run["id"])): named_version(run.get("metadata"))
             for card_id, (_, _, card) in results.cards.items() if card.kind in (DEFINE, SYNTHESIS)
             for run in facts.runs.get(card_id, []) if run.get("outcome") == "completed"}
    newest = dict(sorted(ended))  # the last completed run of each Card, whose result text the Card holds
    events = _run_events(facts, list(newest))
    completions = [Completion(card_id, run_id, _origin(results, issued[card_id], card_id, run_id) if card_id in issued else None,
                              version, may_be_altered(version, newest[card_id] == run_id and results.cards[card_id][0]["result"] is None,
                                                      events.get(run_id, []), functools.partial(_stored_by, workstream, card_id, run_id)))
                   for (card_id, run_id), version in ended.items()]
    return Observed(repo, facts, results, tuple(sorted(completions, key=lambda done: done.run_id)),
                    unread_producers(facts.rows, [found for _, _, found in results.cards.values()]))


def _documents(submission: Submission) -> Documents:
    content = submission.content
    return Documents(*(read_version(submission.origin.workstream, sha256) for sha256 in (
        content.source_sha256, content.specification_sha256, content.acceptance_sha256)))


def _lineage(workstream: str, completions: Sequence[Completion]) -> list[tuple[Submission, Definition]]:
    """Every submission a new one must follow, with its definition."""
    chain = proven_chain(completions, lambda version: read_receipt(workstream, version))
    try:
        return [(past, recover(past, _documents(past))) for past in chain]
    except EvidenceRefused as exc:
        raise unprovable(exc) from None


def draft_directory(card_id: str, run_id: Optional[int]) -> Path:
    """The private directory in which only the active run ``run_id`` of ``card_id`` drafts; created when missing."""
    with evidence_reads():
        return _draft(_running_workstream(card_id, run_id), card_id, run_id, create=True)


def _draft(workstream: str, card_id: str, run_id: Optional[int], *, create: bool = False) -> Path:
    folder = run_file(workstream, f"definition-draft-{card_id}-{run_id}", "")
    if create:
        with contextlib.suppress(FileExistsError):
            os.mkdir(folder, 0o700)
    return folder


def _running_workstream(card_id: str, run_id: Optional[int]) -> str:
    row = read_task_row(resolve_kanban_db_path(), card_id, f"status, current_run_id, {WORKSTREAM_SELECT}") or {}
    check_running(row.get("status"), row.get("current_run_id"), run_id)
    return str(row["workstream"])


def _identity(root: Path, path: Path) -> Optional[tuple[int, ...]]:
    """Which file ``path`` is and when it last changed; ``None`` when it cannot be opened without following a link."""
    try:
        with open_confined(root, path.relative_to(root).as_posix()) as (_, fd):
            info = os.fstat(fd)
    except OSError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _drafted(workstream: str, folder: Path) -> Documents:
    """The three drafted files as they were together at one moment. No file, or none that is safe whole text, is no draft."""
    home, holdout = get_root_hermes_home_path(), run_file(workstream, "holdout", "")

    def state() -> list[tuple[Optional[tuple[int, ...]], tuple[Optional[str], str]]]:
        return [(_identity(home, folder / name), confined_document(home, folder / name)) for name in _DOCUMENTS]
    # Nothing changed from the first look at each file to its second, so all three were there between the two passes. The
    # bytes are compared too: an edit within one clock tick can leave the times as they were.
    first = state()
    if state() != first:
        raise EvidenceRefused(UNAVAILABLE, "the draft changed while it was read. Finish writing it, then complete again.")
    source, spec, acceptance = (text for _, (text, _) in first)
    if source is None or spec is None or acceptance is None:
        raise EvidenceRefused(MISSING, "definition.json, spec.md and acceptance.md must all be whole in this run's draft "
                                       "directory. Generate them there, then complete again.")
    names = private_names(holdout)
    if any(references_scenarios(text, holdout, names) for text in (spec, acceptance)):
        raise DefinitionRefused("definition_references_private_material: the definition names private verification material; "
                                "describe the behaviour instead.")
    return Documents(*(text.encode("utf-8") for text in (source, spec, acceptance)))


def retain_definition(card_id: str, run_id: Optional[int]) -> str:
    """Keep exactly what the active run ``run_id`` of the Define Card ``card_id`` drafted and return the version its
    completion must name. The same draft again gives the same version and changes nothing. `DefinitionRefused` when it is
    not acceptable or could not be kept for certain."""
    with evidence_reads():
        workstream = _running_workstream(card_id, run_id)
        assert run_id is not None
        seen = observe(workstream)
        seen.require_whole()
        origin = seen.origin(card_id, run_id)
        if origin.board != board_file_id(resolve_kanban_db_path()):
            raise EvidenceRefused(FOREIGN, "the Workstream lives on another board than this run.")
        result = bind_submission(origin, _drafted(workstream, _draft(workstream, card_id, run_id)),
                                 _lineage(workstream, [done for done in seen.completions if done.run_id < run_id]))
        content, documents = result.submission.content, result.documents
        for sha256, data in ((content.source_sha256, documents.source), (content.specification_sha256, documents.specification),
                             (content.acceptance_sha256, documents.acceptance)):
            store_version(version_file(workstream, sha256), data)
        write_receipt(workstream, result.submission.version, encode_submission(result.submission))
        return result.submission.version


def current_result(seen: Observed) -> CheckedResult:
    """The one result of ``seen`` that counts now."""
    seen.require_whole()
    producer = seen.results.producer
    if isinstance(producer, NotReady):
        raise EvidenceRefused(UNAVAILABLE, producer.next_step)
    submission = credit(seen.completions, lambda version: read_receipt(seen.results.target.workstream, version))
    return open_result(submission, _documents(submission))


def observe_current(workstream: str) -> tuple[Observed, CheckedResult]:
    """One state of the stores and the current result in it; refused when they changed while the files were read."""
    seen = observe(workstream)
    result = current_result(seen)
    if observe(workstream) != seen:
        raise EvidenceRefused(UNAVAILABLE, "the Workstream changed while it was read. Try again.")
    return seen, result


def current_definition(workstream: str) -> CheckedResult:
    """The current typed plan of ``workstream``, read anew from its stores; `DefinitionRefused` when nothing proves one."""
    with evidence_reads():
        return observe_current(workstream)[1]


def definition_history(workstream: str) -> tuple[PastResult, ...]:
    """Every completed Define run of ``workstream`` (oldest first) and what it submitted, gaps included; last, as run 0, each
    recorded Define Card whose runs cannot be read. It shows what happened and permits nothing."""
    with evidence_reads():
        seen = observe(workstream)
        return tuple(past_result(done, lambda version: read_receipt(workstream, version), _documents)
                     for done in (*seen.completions, *(Completion(card_id, 0, None, None) for card_id in seen.unread)))
