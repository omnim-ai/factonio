"""The current plan of one Workstream from store facts already read (`verification.plan_review` decides): the Cards and
Decision Trail rows its caller lends plus the two public documents (`spec.md`, `acceptance.md`) read here. Shared by the
owner's review and every locked write (`orchestrator.plan_review`) and by the `/v2` Plan gate (`owner_gates`), so what is
shown and what is decided on can never be told apart by two readers. It writes nothing.
"""

from __future__ import annotations

import contextlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from ..arena.arena import MANIFEST_NAME, canonical_changed
from ..arena.arena.manifests import load_manifest, runs_root
from ..config.config import PLAN_APPROVAL_INVALID, get_root_hermes_home_path, stored_plan_approval
from ..foundation.confined_fs import observed_absent, read_confined
from ..foundation.run_files import DOCUMENT_MAX_BYTES, Scenarios, document_text, private_names, scan_scenarios
from ..foundation.validators import safe_workstream_dirname
from ..foundation.vocabulary import (
    ORIGIN_DECISIONS, WORKSTREAM_PAUSE_DECISIONS, contains_holdout_reference,
)
from ..verification.define_outputs import (
    CONTRACT_STAMP_INVALID, DefineCard, HandoffState, contract_failures, define_card_from_row, references_scenarios,
    spec_failures, use_case_failures,
)
from ..verification.panel_parts.stamps import REPO_LINE_RE, card_header_block
from ..verification.plan_review import (
    ACCEPTANCE_NAME, DEFINE, ORIGIN_KINDS, SPEC_NAME, SYNTHESIS, Checkpoint, DefineFacts, Document, NotReady, Plan,
    PlanNotFound, PlanUnavailable, Producer, Target, authorship_failure, current_producer, define_kind, policy_command, proven_producers, revision_decision,
)

_JUDGE_SPEC_RE = re.compile(r"^- Canonical spec output path: `([^`\n]+)`[ \t]*$", re.MULTILINE)
# Every Decision Trail row a plan is judged from, read in append order.
PLAN_ROWS = tuple(dict.fromkeys((*ORIGIN_KINDS, *ORIGIN_DECISIONS, *WORKSTREAM_PAUSE_DECISIONS)))


@dataclass(frozen=True)
class StoreFacts:
    board: str
    rows: list[dict[str, Any]]  # `PLAN_ROWS` of the Workstream
    cards: list[dict[str, Any]]
    runs: Mapping[str, list[dict[str, Any]]]
    scenarios: Optional[Scenarios] = None  # the `private_names` its caller already read, if any
    unread: bool = False  # its caller could not read them: a generated pair is refused, never read again


def plan_excerpt(plan: Plan) -> str:
    """Keep goals, Units and use cases on separate lines. Exclude private material and machine identifiers."""
    from ..verification.plan_review import inert_lines
    from .served import safe_lines, served_lines, served_text

    spec = plan.documents[0].text if plan.documents else None
    goals = re.search(r"^##[ \t]+Goals and acceptance criteria[ \t]*$(.*?)(?=^#{1,2}[ \t]|\Z)", spec or "", re.M | re.S)
    if not goals:
        return ""
    text = "\n".join(inert_lines(goals.group(1), plan.places)[0])
    kept = safe_lines(served_lines(text, (), max_bytes=1 << 20, host_paths=True))
    lines = [re.sub(r"^\s*(?:#+|[-*](?:\s+\[[ xX]\])?)\s+", "", line) for line in kept.splitlines()]
    return re.sub(r"[0-9a-fA-F]{40,}", "…", "\n".join(s for line in lines if (s := served_text(line, 600))))


def _card_repository(card: Mapping[str, Any]) -> Optional[str]:
    match = REPO_LINE_RE.search(card_header_block(card.get("body")))
    return match.group(1).lower() if match else None


def origin_slugs(rows: list[dict[str, Any]]) -> set[str]:
    """The registered Repositories a Workstream's `PLAN_ROWS` name as its origin; the owner's choices name none."""
    return {row["repo_slug"] for row in rows if row.get("repo_slug")}


def belongs(facts: StoreFacts, repo: Mapping[str, Any]) -> bool:
    """Whether the Workstream is ``repo``'s alone: by the Repository its origin rows name, else its Card headers."""
    slugs = origin_slugs(facts.rows)
    if slugs:
        return slugs == {repo["slug"]}
    return {name for card in facts.cards if (name := _card_repository(card))} == {str(repo["repo"]).lower()}


def _same_file(declared: Optional[Path], canonical: Path) -> bool:
    return (declared is not None and declared.name == canonical.name
            and os.path.realpath(declared.parent) == os.path.realpath(canonical.parent))


def _define_facts(row: Mapping[str, Any], card: DefineCard, runs: list[dict[str, Any]]) -> DefineFacts:
    header = card_header_block(row.get("body"))
    kind, arena_id = define_kind(header, card.mode)
    return DefineFacts(card.card_id, str(row["status"]), kind, arena_id,
                       tuple((int(run["id"]), run.get("outcome")) for run in runs),
                       decision_id=revision_decision(header))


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
        path = run_dir / "arena" / str(arena_id) / MANIFEST_NAME
        with contextlib.suppress(FileNotFoundError):
            path.read_bytes()  # `load_manifest` reads one that cannot be read as none
        manifest = load_manifest(path)
        if manifest is None or not canonical_changed(run_dir / SPEC_NAME, manifest):
            return f"{SPEC_NAME} is not shown to be the Arena's synthesis"
    return None


def _read_document(run_dir: Path, name: str) -> Union[Document, str]:
    """The exact public document, or why it cannot be shown whole; ``OSError`` when it could not be read at all."""
    try:
        raw = read_confined(run_dir.parent, f"{run_dir.name}/{name}", DOCUMENT_MAX_BYTES + 1)
    except FileNotFoundError:
        return Document(name, None)
    except OSError as exc:
        if not observed_absent(exc):
            raise
        return f"{name} is not a readable regular file"
    try:
        return Document(name, document_text(raw))
    except ValueError as exc:
        return f"{name} {exc}"


def _scenario_names(scenarios: Path, generated: Optional[bool], facts: StoreFacts) -> Optional[Scenarios]:
    """The private names no document may repeat, as the caller read them or read here; ``None`` when those of a generated
    pair could not all be listed. For any other plan that is a failed read here (`OSError`), as it always was."""
    if facts.scenarios is not None:
        return facts.scenarios
    if not generated:
        return scan_scenarios(scenarios)
    if facts.unread:
        return None
    try:
        return private_names(scenarios)
    except OSError:
        return None


def _document_failure(doc: Document, kind: str, scenarios: Path, names: Scenarios) -> Optional[str]:
    if doc.text is None:
        return f"{doc.name} is missing" if kind == DEFINE or doc.name == SPEC_NAME else None
    if contains_holdout_reference(doc.text) or references_scenarios(doc.text, scenarios, names):
        return f"{doc.name} refers to private verification material"
    return None


def _content_failure(documents: tuple[Document, ...], kind: str, generated: Optional[bool], scenarios: Path,
                     names: Optional[Scenarios]) -> Optional[str]:
    """The first public handoff check the documents fail. An Arena judge's handoff never required use cases, and only a
    Card stamped for it (``generated``) delivers a generated `acceptance.md`."""
    if names is None:
        return "the names of its private scenarios cannot be listed, so its documents cannot be checked against them"
    unusable = next(filter(None, (_document_failure(doc, kind, scenarios, names) for doc in documents)), None)
    if unusable is not None:
        return unusable
    spec, acceptance = documents
    failures = spec_failures(scenarios, HandoffState(spec.text, None, False, names))
    failures += use_case_failures(acceptance.name, acceptance.text or "")
    if kind == SYNTHESIS:
        failures = [line for line in failures if not line.startswith("use_cases_")]
    elif generated is False:
        failures.append(CONTRACT_STAMP_INVALID)
    elif generated:
        failures += contract_failures((spec.text, ""), (acceptance.text, ""), scenarios, names)
    return failures[0].partition(": ")[2].rstrip(".") if failures else None


def _documents(producer: Producer, arena_id: Optional[str], generated: Optional[bool], facts: StoreFacts,
               run_dir: Path) -> Union[tuple[Document, ...], NotReady]:
    scenarios = run_dir / "holdout"
    read = [_read_document(run_dir, name) for name in (SPEC_NAME, ACCEPTANCE_NAME)]
    documents = tuple(d for d in read if isinstance(d, Document))
    failure = next((d for d in read if isinstance(d, str)), None)
    if failure is None:
        failure = _content_failure(documents, producer.kind, generated, scenarios, _scenario_names(scenarios, generated, facts))
    if failure is None:
        failure = _origin_failure(producer, arena_id, facts.runs[producer.card_id], documents, run_dir)
    if failure is None:
        return documents
    return NotReady(f"The result of Define Card {producer.card_id} cannot be reviewed: {failure}. Ask the Workstream's "
                    "driving session for a corrected Define result.")


def _checkpoint(repo: Mapping[str, Any], rows: list[dict[str, Any]], target: Target) -> Checkpoint:
    setting = stored_plan_approval(repo)
    if setting.policy == PLAN_APPROVAL_INVALID:
        raise PlanUnavailable("The Repository's stored plan approval setting is invalid, so Design and Build wait. The "
                              f"owner sets it with `{policy_command(str(repo['repo']))} --set ask` or `--set auto`.")
    from .. import ledger
    from ..ledger.questions import questions
    from ..verification.plan_review import OwnerChoice

    choices = []
    for q in questions(ledger.read(target.workstream)).values():
        if q.asked.data["kind"] == "plan" and q.asked.data["repo"] == repo["slug"] and q.end and q.end.type == "decision.made":
            facts = q.asked.data["facts"]
            choices.append(OwnerChoice(q.end.id, q.end.data["option"], facts["version"], facts["period"], q.end.data["note"]))
    return Checkpoint(setting.policy, setting.period, tuple(choices))


def observe_plan(repo: Mapping[str, Any], workstream: str, facts: StoreFacts) -> Plan:
    """``repo``'s plan of ``workstream``; `PlanRefused`, ``OSError`` or ``ValueError`` when it cannot be judged."""
    if not belongs(facts, repo):
        raise PlanNotFound("That Repository has no such Workstream.")
    run_dir = runs_root() / safe_workstream_dirname(workstream)
    target = Target(facts.board, str(repo["repo"]), workstream)
    defines = {str(row["id"]): (row, card) for row in facts.cards
               if (card := define_card_from_row(row)) is not None}
    cards = {card_id: _define_facts(row, card, facts.runs.get(card_id, [])) for card_id, (row, card) in defines.items()}
    producer = current_producer(list(cards.values()), proven_producers(facts.rows, str(repo["slug"])))
    checkpoint = _checkpoint(repo, facts.rows, target)
    if isinstance(producer, NotReady):
        return Plan(target, producer, checkpoint=checkpoint)
    if not _delivers_here(*defines[producer.card_id], producer.kind, repo, run_dir):
        return Plan(target, NotReady(f"Define Card {producer.card_id} does not name this Repository and this "
                                     "Workstream's documents, so its result cannot be verified. Ask the Workstream's "
                                     "driving session for a new Define result."), checkpoint=checkpoint)
    documents = _documents(producer, cards[producer.card_id].arena_id, defines[producer.card_id][1].generated,
                           facts, run_dir)
    if isinstance(documents, NotReady):
        return Plan(target, documents, checkpoint=checkpoint)
    return Plan(target, producer, documents, _places(repo), checkpoint)


def _places(repo: Mapping[str, Any]) -> dict[str, str]:
    """Host directories the review shortens, as given and resolved."""
    places: dict[str, str] = {}
    for path, label in ((Path.home(), "<home>"), (get_root_hermes_home_path(), "<hermes-home>"),
                        (repo.get("path"), "<repository>")):
        for spelling in {str(path or ""), os.path.realpath(path) if path else ""}:
            if len(Path(spelling).parts) > 2:
                places[spelling.rstrip("/")] = label
    return places
