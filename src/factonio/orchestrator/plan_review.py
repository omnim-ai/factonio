"""Plan review (Domain Operations): the current plan of one Workstream, read only.

`current_plan` resolves the registered Repository and the Workstream on the board its Trail records, reads the Cards,
the origin rows and the two public documents (`spec.md`, `acceptance.md`) and hands the facts to
`verification.plan_review`. Everything is read twice and must agree, so a Define that starts or a file that changes
meanwhile never yields a mixed plan. It creates no directory, store or sidecar and writes nothing. Every `PlanRefused`
message is a fixed public sentence: no path, input or store error text.
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from ..arena.arena import MANIFEST_NAME, canonical_changed
from ..arena.arena.manifests import load_manifest, runs_root
from ..config.config import PLAN_APPROVAL_INVALID, get_root_hermes_home_path, stored_plan_approval
from ..foundation.confined_fs import read_confined
from ..foundation.store_kanban import (
    guarded_ro, open_kanban_ro, query_workstream_cards, read_snapshot, resolve_kanban_db_path,
)
from ..foundation.validators import safe_workstream_dirname, validate_workstream_slug
from ..foundation.vocabulary import (
    ORIGIN_DECISIONS, PLAN_DECISION, WORKSTREAM_PAUSE_DECISIONS, StateUnknown, contains_holdout_reference,
)
from ..trail import read_workstream_rows
from ..verification.panel_parts.stamps import REPO_LINE_RE, card_header_block
from ..verification.plan_review import (
    ACCEPTANCE_NAME, DEFINE, ORIGIN_KINDS, SPEC_NAME, SYNTHESIS, Checkpoint, DefineFacts, Document, NotReady, Plan,
    PlanRefused, Producer, Target, authorship_failure, current_producer, define_kind, owner_choices, policy_command,
    proven_producers,
)
from .common import facade
from .define_guardrails import (
    DefineCard, HandoffState, define_card_from_row, references_scenarios, scan_scenarios, spec_failures,
    use_case_failures,
)
from .run_documents import DOCUMENT_MAX_BYTES, document_text

_JUDGE_SPEC_RE = re.compile(r"^- Canonical spec output path: `([^`\n]+)`[ \t]*$", re.MULTILINE)


def _registered(repo_spec: str) -> dict[str, Any]:
    try:
        repo = facade().get_repo(repo_spec)
    except Exception:  # any unreadable registry or settings file; its own text can name host paths
        raise PlanRefused("The Repository registry could not be read.") from None
    if not isinstance(repo, dict) or not all(isinstance(repo.get(k), str) and repo[k] for k in ("slug", "repo")):
        raise PlanRefused("That Repository is not registered with Factonio.")
    return repo


@dataclass(frozen=True)
class _Facts:
    board: str
    rows: list[dict[str, Any]]
    choices: list[dict[str, Any]]
    cards: list[dict[str, Any]]
    runs: dict[str, list[dict[str, Any]]]


def _recorded_board(rows: list[dict[str, Any]]) -> Path:
    """The board the Workstream lives on: the one its newest pause / resume row names, else its newest origin row's,
    else (a start older than recorded boards) the board used when none is named."""
    for names in (WORKSTREAM_PAUSE_DECISIONS, ORIGIN_DECISIONS):
        board = next((row["evidence"].get("board") for row in reversed(rows) if row["decision"] in names), None)
        if isinstance(board, str) and board:
            return Path(board)
    return resolve_kanban_db_path(None)


def _read_stores(workstream: str) -> _Facts:
    """The Workstream's origin rows, and its Cards on the board its Trail records."""
    names = dict.fromkeys((*ORIGIN_KINDS, *ORIGIN_DECISIONS, *WORKSTREAM_PAUSE_DECISIONS, PLAN_DECISION))
    found = read_workstream_rows(workstream, tuple(names))
    rows = [row for row in found if row["decision"] != PLAN_DECISION]
    choices = [row for row in found if row["decision"] == PLAN_DECISION]
    path = _recorded_board(rows)
    with guarded_ro(path, lambda p, immutable: open_kanban_ro(p, strict=True, immutable=immutable)) as conn, \
            read_snapshot(conn):
        if conn is None:
            raise sqlite3.OperationalError("the board is missing")
        status, cards, runs = query_workstream_cards(path, workstream=workstream, conn=conn)
        if status != "ok":
            raise sqlite3.OperationalError("the board is unreadable")
    return _Facts(os.path.realpath(path), rows, choices, cards, runs)


def _card_repository(card: Mapping[str, Any]) -> Optional[str]:
    match = REPO_LINE_RE.search(card_header_block(card.get("body")))
    return match.group(1).lower() if match else None


def _belongs(facts: _Facts, repo: Mapping[str, Any]) -> bool:
    """Whether the Workstream is ``repo``'s alone: by the Repository its origin rows name, else its Card headers."""
    slugs = {row["repo_slug"] for row in facts.rows if row.get("repo_slug")}
    if slugs:
        return slugs == {repo["slug"]}
    return {name for card in facts.cards if (name := _card_repository(card))} == {str(repo["repo"]).lower()}


def _same_file(declared: Optional[Path], canonical: Path) -> bool:
    return (declared is not None and declared.name == canonical.name
            and os.path.realpath(declared.parent) == os.path.realpath(canonical.parent))


def _define_facts(row: Mapping[str, Any], card: DefineCard, runs: list[dict[str, Any]]) -> DefineFacts:
    kind, arena_id = define_kind(card_header_block(row.get("body")), card.mode)
    return DefineFacts(card.card_id, str(row["status"]), kind, arena_id,
                       tuple((int(run["id"]), run.get("outcome")) for run in runs))


def _delivers_here(row: Mapping[str, Any], card: DefineCard, kind: str, repo: Mapping[str, Any], run_dir: Path) -> bool:
    """Whether the producing Card's header names this Repository and the canonical documents of this Workstream."""
    if _card_repository(row) != str(repo["repo"]).lower():
        return False
    if kind == SYNTHESIS:
        match = _JUDGE_SPEC_RE.search(card_header_block(row.get("body")))
        return match is not None and _same_file(Path(match.group(1)), run_dir / SPEC_NAME)
    return (_same_file(card.spec_path, run_dir / SPEC_NAME)
            and _same_file(card.acceptance_path, run_dir / ACCEPTANCE_NAME))


def _origin_failure(producer: Producer, arena_id: Optional[str], runs: list[dict[str, Any]],
                    documents: tuple[Document, ...], run_dir: Path) -> Optional[str]:
    """Why the canonical files are not the producing run's own result: a delivered document that run is not shown to
    have written, or a Specification unchanged since before the Arena."""
    started = next((run.get("started_at") for run in runs if int(run["id"]) == producer.run_id), None)
    for doc in documents:
        if doc.text is not None:
            written_ns = os.lstat(run_dir / doc.name).st_mtime_ns
            failure = authorship_failure(doc.name, written_ns, started, producer.kind)
            if failure is not None:
                return failure
    if producer.kind == SYNTHESIS:
        manifest = load_manifest(run_dir / "arena" / str(arena_id) / MANIFEST_NAME)
        if manifest is None or not canonical_changed(run_dir / SPEC_NAME, manifest):
            return f"{SPEC_NAME} is not shown to be the Arena's synthesis"
    return None


def _read_document(run_dir: Path, name: str) -> Union[Document, str]:
    """The exact public document, or why it cannot be shown whole."""
    try:
        raw = read_confined(run_dir.parent, f"{run_dir.name}/{name}", DOCUMENT_MAX_BYTES + 1)
    except FileNotFoundError:
        return Document(name, None)
    except OSError:
        return f"{name} is not a readable regular file"
    try:
        return Document(name, document_text(raw))
    except ValueError as exc:
        return f"{name} {exc}"


def _content_failure(documents: tuple[Document, ...], kind: str, run_dir: Path) -> Optional[str]:
    """The first public handoff check the documents fail. An Arena judge's handoff never required use cases."""
    scenarios = run_dir / "holdout"
    names = scan_scenarios(scenarios)
    for doc in documents:
        if doc.text is None:
            if kind == DEFINE or doc.name == SPEC_NAME:
                return f"{doc.name} is missing"
        elif contains_holdout_reference(doc.text) or references_scenarios(doc.text, scenarios, names):
            return f"{doc.name} refers to private verification material"
    spec, acceptance = documents
    failures = spec_failures(scenarios, HandoffState(spec.text, None, False, names))
    failures += use_case_failures(acceptance.name, acceptance.text or "")
    if kind == SYNTHESIS:
        failures = [line for line in failures if not line.startswith("use_cases_")]
    return failures[0].partition(": ")[2].rstrip(".") if failures else None


def _documents(producer: Producer, arena_id: Optional[str], runs: list[dict[str, Any]], run_dir: Path
               ) -> Union[tuple[Document, ...], NotReady]:
    read = [_read_document(run_dir, name) for name in (SPEC_NAME, ACCEPTANCE_NAME)]
    documents = tuple(d for d in read if isinstance(d, Document))
    failure = next((d for d in read if isinstance(d, str)), None) or _content_failure(documents, producer.kind, run_dir)
    if failure is None:
        failure = _origin_failure(producer, arena_id, runs, documents, run_dir)
    if failure is None:
        return documents
    return NotReady(f"The result of Define Card {producer.card_id} cannot be reviewed: {failure}. Ask the Workstream's "
                    "driving session for a corrected Define result.")


def _checkpoint(repo: Mapping[str, Any], choices: list[dict[str, Any]]) -> Checkpoint:
    setting = stored_plan_approval(repo)
    if setting.policy == PLAN_APPROVAL_INVALID:
        raise PlanRefused("The Repository's stored plan approval setting is invalid, so Build waits. The owner sets it "
                          f"with `{policy_command(str(repo['repo']))} --set ask` or `--set auto`.")
    return Checkpoint(setting.policy, setting.period, owner_choices(choices, str(repo["slug"])))


def _observe(repo: Mapping[str, Any], workstream: str) -> Plan:
    facts = _read_stores(workstream)
    if not _belongs(facts, repo):
        raise PlanRefused("That Repository has no such Workstream.")
    run_dir = runs_root() / safe_workstream_dirname(workstream)
    target = Target(facts.board, str(repo["repo"]), workstream)
    defines = {str(row["id"]): (row, card) for row in facts.cards
               if (card := define_card_from_row(row)) is not None}
    cards = {card_id: _define_facts(row, card, facts.runs.get(card_id, [])) for card_id, (row, card) in defines.items()}
    producer = current_producer(list(cards.values()), proven_producers(facts.rows, str(repo["slug"])))
    checkpoint = _checkpoint(repo, facts.choices)
    if isinstance(producer, NotReady):
        return Plan(target, producer, checkpoint=checkpoint)
    if not _delivers_here(*defines[producer.card_id], producer.kind, repo, run_dir):
        return Plan(target, NotReady(f"Define Card {producer.card_id} does not name this Repository and this "
                                     "Workstream's documents, so its result cannot be verified. Ask the Workstream's "
                                     "driving session for a new Define result."), checkpoint=checkpoint)
    documents = _documents(producer, cards[producer.card_id].arena_id, facts.runs[producer.card_id], run_dir)
    if isinstance(documents, NotReady):
        return Plan(target, documents, checkpoint=checkpoint)
    return Plan(target, producer, documents, _places(repo), checkpoint)


def current_plan(repo_spec: str, workstream: str) -> Plan:
    """The Workstream's current plan; `PlanRefused` for an unknown target or a store that cannot be read."""
    repo = _registered(repo_spec)
    try:
        validate_workstream_slug(workstream)
    except ValueError:
        raise PlanRefused("That Repository has no such Workstream.") from None
    try:
        plan = _observe(repo, workstream)
        stable = _observe(repo, workstream) == plan
    except (StateUnknown, sqlite3.Error, OSError, ValueError):  # a malformed Arena manifest is a ValueError
        raise PlanRefused("The board, the Decision Trail or the Workstream's files could not be read; the plan's "
                          "state is unknown.") from None
    if not stable:
        raise PlanRefused("The plan changed while it was read; run the command again.")
    return plan


def _places(repo: Mapping[str, Any]) -> dict[str, str]:
    """Host directories the review shortens, as given and resolved."""
    places: dict[str, str] = {}
    for path, label in ((Path.home(), "<home>"), (get_root_hermes_home_path(), "<hermes-home>"),
                        (repo.get("path"), "<repository>")):
        for spelling in {str(path or ""), os.path.realpath(path) if path else ""}:
            if len(Path(spelling).parts) > 2:
                places[spelling.rstrip("/")] = label
    return places
