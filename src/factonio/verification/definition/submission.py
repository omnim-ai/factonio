"""What one Define run delivered, as evidence: the receipt that binds the exact bytes to the run that submitted them, and
which submission of a Workstream counts.

A content digest shows that bytes are equal, never who delivered them. A submission's ``version`` covers both, so the same
bytes from another run, Card, issuance or board are another version. The receipt alone proves nothing: it counts only when the
completion of exactly its run names it (`credit`). What is read back is checked like new input.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, NoReturn, Optional, Union

from ...foundation.run_files import DOCUMENT_MAX_BYTES
from .decode import decode_definition
from .model import SCHEMA_VERSION, Definition, DefinitionRefused, UnitScope
from .rules import check_lineage
from .views import acceptance_view, specification_view

RECEIPT_VERSION = 1  # the grammar of every receipt, apart from the version of the definition it is about
PROJECTION_VERSION = 1  # of the generated documents: raise it when `views` generates other bytes for the same definition
SUBMISSION_KEY = "definition_submission"  # the completion metadata that names the version its run submitted
SUBMISSION = "definition-submission"
MISSING, DAMAGED, UNSUPPORTED = "evidence_missing", "evidence_damaged", "evidence_unsupported"
FOREIGN, STALE, AMBIGUOUS = "evidence_foreign", "evidence_stale", "evidence_ambiguous"
CONFLICT, UNAVAILABLE = "evidence_conflict", "evidence_unavailable"


class EvidenceRefused(DefinitionRefused):
    """Why evidence proves nothing here: a fixed ``reason`` and what to do, without any input or path."""

    def __init__(self, reason: str, needs: str) -> None:
        super().__init__(f"{reason}: {needs}")
        self.reason = reason


@dataclass(frozen=True)
class Origin:
    """The run that submits and the reserved Decision Trail row that issued its Card."""

    board: str
    repository: str
    workstream: str
    mode: str
    issuance: str
    kind: str
    card_id: str
    run_id: int


@dataclass(frozen=True)
class Content:
    """The delivered bytes by digest, equal for equal bytes whoever submits them."""

    source_sha256: str
    specification_sha256: str
    acceptance_sha256: str
    format_version: int
    projection_version: int


@dataclass(frozen=True)
class Submission:
    origin: Origin
    content: Content
    predecessor: Optional[str]  # the version submitted before it in this Workstream; None: it is the first

    @property
    def version(self) -> str:
        """The identity of this exact plan from this exact run."""
        return receipt_id(SUBMISSION, encode_submission(self))


@dataclass(frozen=True)
class Documents:
    source: bytes
    specification: bytes
    acceptance: bytes


@dataclass(frozen=True)
class CheckedResult:
    """A submission whose stored documents were read back and are what its definition generates."""

    submission: Submission
    definition: Definition
    documents: Documents


@dataclass(frozen=True)
class Completion:
    """One completed run of a Define Card and the version its completion names, if any."""

    card_id: str
    run_id: int
    origin: Optional[Origin]  # None: no single reserved record shows that Factonio issued the Card
    version: Optional[str]
    altered: bool = False  # nothing proves that it named the same version, or none, when the run ended (`may_be_altered`)


@dataclass(frozen=True)
class PastResult:
    """A completed run as history. It is no `CheckedResult`, so it can never be used as the current plan."""

    completion: Completion
    submission: Union[Submission, str]  # or the reason there is none to show
    documents: Union[Documents, str]


def framed_sha256(domain: str, *parts: bytes) -> str:
    """SHA-256 of ``parts`` for one purpose: each is preceded by its length, so no two lists of parts read the same."""
    digest = hashlib.sha256()
    for part in (domain.encode("utf-8"), *parts):
        digest.update(len(part).to_bytes(8, "big") + part)
    return digest.hexdigest()


def encode_receipt(kind: str, fields: Mapping[str, Any]) -> bytes:
    return json.dumps({**fields, "receipt": kind, "receipt_version": RECEIPT_VERSION}, sort_keys=True,
                      separators=(",", ":")).encode("ascii")


def receipt_id(kind: str, raw: bytes) -> str:
    return framed_sha256(f"factonio/{kind}", raw)


def decode_receipt(kind: str, raw: Optional[bytes]) -> dict[str, Any]:
    """The fields of a stored receipt of this ``kind`` and grammar, still unchecked."""
    if raw is None:
        raise EvidenceRefused(MISSING, "its receipt is missing or cannot be read.")
    try:
        fields = json.loads(raw)
    except (ValueError, RecursionError):
        fields = None
    if not isinstance(fields, dict) or fields.pop("receipt", None) != kind:
        damaged()
    version = fields.pop("receipt_version", None)
    if type(version) is not int or version != RECEIPT_VERSION:
        raise EvidenceRefused(UNSUPPORTED, "its receipt has a version this installation does not know.")
    return fields


def damaged() -> NoReturn:
    raise EvidenceRefused(DAMAGED, "what is stored is not what was recorded.")


def is_name(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value.isprintable() and value == value.strip()


def is_digest(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= set("0123456789abcdef")


def is_count(value: Any) -> bool:
    return type(value) is int and value > 0


def _well_formed(submission: Submission) -> bool:
    origin, content = submission.origin, submission.content
    names = (origin.repository, origin.workstream, origin.mode, origin.issuance, origin.kind, origin.card_id)
    digests = (origin.board, content.source_sha256, content.specification_sha256, content.acceptance_sha256)
    return all(map(is_name, names)) and all(map(is_digest, digests)) \
        and all(map(is_count, (origin.run_id, content.format_version, content.projection_version))) \
        and (submission.predecessor is None or is_digest(submission.predecessor))


def check_running(status: Any, active_run: Any, run_id: Any) -> None:
    """Refuse unless ``run_id`` is the run the board has active on its running Card now."""
    if status != "running" or not is_count(run_id) or active_run != run_id:
        raise EvidenceRefused(FOREIGN, "only the active run of a running Card can do this.")


def encode_submission(submission: Submission) -> bytes:
    return encode_receipt(SUBMISSION, asdict(submission))


def decode_submission(raw: Optional[bytes], version: str) -> Submission:
    """The submission ``version`` names, from its stored receipt; `EvidenceRefused` for anything else."""
    fields = decode_receipt(SUBMISSION, raw)
    try:
        submission = Submission(Origin(**fields.pop("origin")), Content(**fields.pop("content")), **fields)
    except (KeyError, TypeError):
        damaged()
    if not _well_formed(submission) or encode_submission(submission) != raw or submission.version != version:
        damaged()
    return submission


def _generate(source: bytes) -> tuple[Definition, Documents]:
    definition = decode_definition(source)
    documents = Documents(source, specification_view(definition).encode("utf-8"), acceptance_view(definition).encode("utf-8"))
    if max(len(documents.specification), len(documents.acceptance)) > DOCUMENT_MAX_BYTES:
        raise DefinitionRefused("view_too_large: a document of this definition would be larger than 1 MiB.")
    return definition, documents


def _content(documents: Documents) -> Content:
    source, specification, acceptance = (
        hashlib.sha256(data).hexdigest() for data in (documents.source, documents.specification, documents.acceptance))
    return Content(source, specification, acceptance, SCHEMA_VERSION, PROJECTION_VERSION)


def bind_submission(origin: Origin, submitted: Documents, earlier: Sequence[tuple[Submission, Definition]]) -> CheckedResult:
    """What the run ``origin`` submits, after the ``earlier`` submissions of the Workstream (oldest first). Refused unless
    both documents are exactly what the definition generates and its criteria keep their IDs."""
    definition, generated = _generate(submitted.source)
    if submitted != generated:
        raise DefinitionRefused("view_differs: spec.md or acceptance.md is not exactly what definition.json generates. "
                                "Generate both again; never edit them by hand.")
    check_lineage(definition, [past for _, past in earlier])
    submission = Submission(origin, _content(generated), earlier[-1][0].version if earlier else None)
    if not _well_formed(submission):
        raise EvidenceRefused(MISSING, "the run, its Card or what issued it is not fully known, or the Card no longer states the "
                                       "mode it was issued in. Restore the Card as it was issued, or start Define again.")
    return CheckedResult(submission, definition, generated)


def named_version(metadata: Any) -> Optional[str]:
    """The version a run's stored completion ``metadata`` (JSON text) names."""
    try:
        version = json.loads(metadata)[SUBMISSION_KEY]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return version if is_digest(version) else None


def _edits_metadata(payload: Any) -> bool:
    """Whether the edit the board recorded with ``payload`` (JSON text) replaced the metadata, or does not say."""
    try:
        fields = json.loads(payload)["fields"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return True
    return not isinstance(fields, list) or "metadata" in fields


def may_be_altered(result_unset: bool, events: Sequence[tuple[str, Any]]) -> bool:
    """Whether a completed run may have named something else, or anything at all, when it ended. Only the board can tell: a run
    that names nothing now looks the same whether it never submitted or its version was edited away, and a receipt that is
    not found or not readable decides nothing. The board replaces metadata only together with the Card's result text, so
    ``result_unset`` (no text since the completion of this run, and no later completion) rules an edit out for good.
    Otherwise the ``(kind, payload)`` events of the run must show how it ended and no such edit. They never say what was
    replaced, so an edit that names a version again proves nothing, and once they are dropped nothing is proven."""
    if any(kind == "edited" and _edits_metadata(payload) for kind, payload in events):
        return True
    return not result_unset and all(kind != "completed" for kind, _ in events)


_RESTORE = ("Restore its stored files and the board together from a backup made while both were intact, then try again. If there "
            "is none, start a new Workstream and leave this one as it is.")


def _submitted(completion: Completion, receipt: Callable[[str], Optional[bytes]]) -> Submission:
    """The submission ``completion`` names, made by that very run."""
    if completion.altered:
        raise EvidenceRefused(AMBIGUOUS, "a completed Define run was edited on the board, or may have been, so whether it "
                                         f"submitted anything, and what, cannot be told. {_RESTORE}")
    if completion.version is None:
        raise EvidenceRefused(MISSING, "the Define run completed without a checked submission. Define must deliver again.")
    submission = decode_submission(receipt(completion.version), completion.version)
    if (submission.origin.card_id, submission.origin.run_id) != (completion.card_id, completion.run_id):
        raise EvidenceRefused(FOREIGN, "the submission the run names was made by another run. Define must deliver again.")
    if submission.origin != completion.origin:
        raise EvidenceRefused(AMBIGUOUS, "the board, Repository, mode or record that issued the Card is not the one submitted under.")
    return submission


def unprovable(exc: EvidenceRefused) -> EvidenceRefused:
    """``exc`` about an earlier submission, which may have been valid: what to do before anything can follow it."""
    return EvidenceRefused(exc.reason, "what an earlier Define run of this Workstream submitted cannot be proven, so nothing can "
                                       f"be checked against it. {_RESTORE}")


def proven_chain(completions: Sequence[Completion], receipt: Callable[[str], Optional[bytes]]) -> list[Submission]:
    """The submissions among ``completions`` (in run order) that each follow the one before. A completion that provably named
    none, another run's, or one checked against an older result than was there is no part of it and is left out. Refused when
    one that may be a part cannot be proven, when one may have been edited, whatever it names now, or when one follows a
    submission that no completion before it names."""
    chain: list[Submission] = []
    known: set[Optional[str]] = {None}
    for completion in completions:
        if completion.version is None and not completion.altered:
            continue
        try:
            submission = _submitted(completion, receipt)
        except EvidenceRefused as exc:
            if exc.reason == FOREIGN:
                continue
            raise unprovable(exc) from None
        if submission.predecessor == (chain[-1].version if chain else None):
            chain.append(submission)
        elif submission.predecessor not in known:
            raise unprovable(EvidenceRefused(MISSING, ""))
        known.add(submission.version)
    return chain


def credit(completions: Sequence[Completion], receipt: Callable[[str], Optional[bytes]]) -> Submission:
    """The submission of the newest of ``completions`` (in run order): the one its own completion names, made by that run
    and next in the `proven_chain`. No older one ever stands in."""
    submission = _submitted(completions[-1], receipt)
    if proven_chain(completions, receipt)[-1:] != [submission]:
        raise EvidenceRefused(STALE, "another result was submitted before this one than it was checked against. Define must "
                                     "deliver again.")
    return submission


def _intact(submission: Submission, documents: Documents) -> None:
    recorded, stored = submission.content, _content(documents)
    if (recorded.source_sha256, recorded.specification_sha256, recorded.acceptance_sha256) != (
            stored.source_sha256, stored.specification_sha256, stored.acceptance_sha256):
        damaged()


def recover(submission: Submission, documents: Documents) -> Definition:
    """The definition of an earlier ``submission``, from its stored ``documents``."""
    _intact(submission, documents)
    if submission.content.format_version != SCHEMA_VERSION:
        raise EvidenceRefused(UNSUPPORTED, "its definition has a version this installation does not know.")
    return decode_definition(documents.source)


def open_result(submission: Submission, documents: Documents) -> CheckedResult:
    """``submission`` as a plan to rely on: its stored ``documents`` are also what this installation generates."""
    definition = recover(submission, documents)
    if submission.content.projection_version != PROJECTION_VERSION:
        raise EvidenceRefused(UNSUPPORTED, "its documents were generated by another version. Define must deliver again.")
    if _generate(documents.source)[1] != documents:
        damaged()
    return CheckedResult(submission, definition, documents)


def past_result(completion: Completion, receipt: Callable[[str], Optional[bytes]],
                stored: Callable[[Submission], Documents]) -> PastResult:
    """``completion`` as history, with the reason for each gap."""
    submission: Union[Submission, str] = MISSING
    try:
        submission = _submitted(completion, receipt)
        documents = stored(submission)
        _intact(submission, documents)
    except EvidenceRefused as exc:
        return PastResult(completion, submission if isinstance(submission, Submission) else exc.reason, exc.reason)
    return PastResult(completion, submission, documents)


def promise_sha256(definition: Definition) -> str:
    """The identity of what is promised: each criterion's ID, kind, outcome, scope and cases, the non-goals, the Units with
    their dependencies and the UI signal. Order, titles, checks and private text are no part of it, but every byte of them
    is part of the version a review or an assignment is bound to."""
    facts = {
        "has_ui": definition.has_ui,
        "units": sorted([unit.id, sorted(unit.depends_on)] for unit in definition.units),
        "criteria": sorted([c.id, c.kind, c.outcome, sorted(c.scope.units) if isinstance(c.scope, UnitScope) else None,
                            sorted([case.start, case.action, case.expected] for case in c.cases)]
                           for c in definition.criteria),
        "non_goals": sorted(definition.non_goals),
    }
    return framed_sha256("factonio/definition-promise", json.dumps(facts, sort_keys=True).encode("ascii"))
