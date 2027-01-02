"""Read the terms of a repair decision. Run its one authorized effect under the action runner's board lock."""

from __future__ import annotations

import sqlite3
import subprocess
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..config.config import (
    PLUGIN_ID, load_settings, plan_approval_lock, repos_store_lock, settings_lock, run_data_dir,
)
from ..config.config.settings import private_digest
from ..verification.definition import Definition
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, board_id, board_mark, board_txn, check_card_creation, continues_from, host_add_comment, open_board, open_board_ro,
    query_workstreams_cards, read_snapshot, resolve_kanban_db_path, resume_amendment,
)
from ..foundation.vocabulary import StateUnknown
from ..ledger import Event, LedgerUnavailable
from ..ledger.events import recorded
from ..ledger.questions import Question, questions
from ..metrics.card_scope import read_retry_records
from ..projections.intervention_reads import current_block
from ..repos.delivery_target import live_repair_head
from ..repos.publish_remote import git_read
from ..verification import retry_assessment as rules
from ..verification.merge_only import repair_cards
from ..verification.promise_wait import RetryFacts, awaits_reply, retry_terms
from ..verification.review_correction import ReviewTarget, RetryRoute, stack_parent_on
from .lost_starts import lost_starts
from .build import spawn_build_locked
from .common import facade, pinned, require_active_board
from .question_terms import same_facts
from .run_documents import DraftChanged
from .finding_retry import base_records, finding_facts
from .guards import AutomaticStart, PRIVATE_PROMISE, public_promise, StoreUnreadable, mechanical_receipts, resolved_mode
from .plan_checkpoint import PlanApprovalRequired
from .retry_limit import spawn_amendment_locked, unit_retry_entry


class Changed(ValueError):
    """The evidence was read successfully, and is no longer the evidence shown."""


def _delivery(repo: dict[str, Any], target: ReviewTarget) -> ReviewTarget:
    head: str | None
    if target.pr_number is not None:
        head = live_repair_head(repo, target.pr_number, target.base_branch)
        if head is None:
            raise Changed("The reviewed change is no longer open against the same base.")
    else:
        root = Path(repo["path"]).expanduser()
        def branch_head(ref: str) -> str:
            return git_read(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"refs/{ref}^{{commit}}", absent=(1,)).strip()

        head = branch_head(f"heads/{target.branch}")
        if not head or not any(branch_head(f"{ref}/{target.base_branch}") for ref in ("heads", "remotes/origin")):
            raise Changed("The reviewed branch or its base no longer exists.")
    if not head:
        raise OSError("Cannot read the branch head.")
    return target._replace(head_sha=head)


def _assessment(repo: dict[str, Any], stream: str, unit: str | None, tasks: list[dict[str, Any]], runs: dict[str, Any],
                spec: str, local: bool, known_head: str | None, events: list[Event]) -> dict[str, Any]:
    card = next((t for t in reversed(tasks) if t.get("kind") == "assessment" and t["unit"] == unit), None)
    if not card:
        raise Changed("The newest assessment is not finished.")
    card_id = card["id"]
    meta, ids, run = card["result"], card["open_ids"], card["run_id"]
    if run is None or rules.assessment_handoff_failures(meta, ids):
        raise Changed("The assessment no longer has a usable result.")
    records = read_retry_records(events={stream: events}, deciding=stream)
    limit, entry = unit_retry_entry(repo, unit, tasks, runs, records)
    mode = resolved_mode(stream)
    if not mode:
        raise StoreUnreadable("Cannot read the Workstream mode.")
    facts = finding_facts(stream, None, repo, unit, tasks, runs)
    lost = lost_starts(events, card_id)
    checked = RetryFacts(repo, stream, unit, repair_cards([t for t in facts.tasks if t["id"] not in lost], records.merge_only), runs, facts.rounds,
                         mechanical_receipts(stream), base_records(facts),
                         mode, (entry or {}).get("retries", 0), limit, spec)
    try:
        proof = retry_terms(checked, card, meta["outcome"])
    except ValueError as exc:
        raise Changed("The assessment no longer matches the work that was reviewed.") from exc
    review = proof["reviewed"]
    change = ReviewTarget(**review["change"])
    if not change.base_branch:
        raise Changed("The reviewed base is no longer known.")
    build = next(t for t in tasks if t["id"] == review["build_card_id"])
    admission = build["admission"]
    route = RetryRoute(change.base_branch, change.branch, stack_parent_on(admission, change.base_branch))
    if local and change.pr_number is not None:
        # The recorded delivery is enough to ask. A tick cannot undo a more recent forge observation.
        live = change._replace(head_sha=known_head or review["reviewed_head_sha"])
    else:
        live = _delivery(repo, change)
    return {"unit": unit, "card_id": card_id, "run_id": run, "review": proof["digest"], "mode": mode,
            "round": review["round"], "retries_used": checked.retries_used, "max_retries": limit,
            "build": build["id"], "route": route._asdict(), "target": live._asdict(), "reviewed": review["reviewed_head_sha"],
            "why": meta["why"], "recommendation": meta["recommendation"],
            "recommended": meta["outcome"], "listed": not rules.retry_choice_failures(meta, ids, "complete_fix"),
            "assessment": card["report_id"], "lost": lost,
            "evidence": private_digest([build["report_id"], _without_text(facts.ledger), facts.rounds])}


def _without_text(findings: Mapping[str, Any]) -> list[Any]:
    """Which findings there are and where each one stands. Their words are shown text, and the rounds hold the originals."""
    return [[{k: entry.get(k) for k in ("id", "lane", "round", "head_sha", "kind", "status")} for entry in findings[part]]
            for part in ("entries", "history")]


def _promise(unit: str | None, tasks: list[dict[str, Any]], runs: dict[str, Any],
             card_id: str, block: dict[str, Any] | None, before: Definition, after: Definition, digest: str,
             asked: dict[str, Any] | None = None) -> dict[str, Any]:
    card = next((t for t in tasks if t["id"] == card_id), None)
    if not card or not block or not awaits_reply(card):
        raise Changed("The amendment is no longer waiting for this answer.")
    proposed = rules.promise_digest(after)
    if proposed == digest:
        raise Changed("There is no longer a changed promise to approve.")
    pair = public_promise(before, after, digest)
    if asked and (asked["original"], asked["proposed"]) == (digest, proposed):
        pair = asked["before"], asked["promise"]  # the owner has read exactly this change
    if not pair:
        raise Changed(PRIVATE_PROMISE)
    original, shown = pair
    return {"unit": unit, "card_id": card_id, "block": block["id"], "wait": private_digest(block),
            "run_id": rules.newest_run_id(runs.get(card_id)), "original": digest,
            "proposed": proposed, "before": original, "promise": shown}


def _checked_mark(conn: sqlite3.Connection, mark: Any) -> Any:
    if mark is not None and not continues_from(conn, mark):
        raise Changed("The board no longer holds the history of this question.")
    return mark if mark is not None else board_mark(conn)


def read_facts(stream: str, kind: str, card_id: str, unit: str | None, *, local: bool = False,
               known_head: str | None = None, mark: list[Any] | None = None, asked: dict[str, Any] | None = None) -> dict[str, Any]:
    """The same read at handoff, before accepting an answer and inside the Card's commit fence."""
    try:
        from .. import ledger
        events = ledger.read(stream)
        db = resolve_kanban_db_path(None)
        with open_board_ro() as conn, read_snapshot(conn):
            require_active_board(stream, events, conn)
            board = _checked_mark(conn, mark)
            status, groups, runs = query_workstreams_cards(db, workstreams=[stream], conn=conn, include_card_fields=True)
            if status != "ok":
                raise StoreUnreadable("Cannot read the board.")
            tasks = groups.get(stream, [])
            block = current_block(conn, card_id) if kind == "promise_change" else None
        from ..ledger.observations import assessment_inputs
        from ..ledger.plans import governing_plan
        from ..projections.plan_source import recorded_document
        from .run_documents import recorded_promise
        from .define_guardrails import read_definition
        tasks = assessment_inputs(events, tasks)
        asking = next((t for t in tasks if t["id"] == card_id), {})
        record = governing_plan(events)
        stamped = record.origin.data["repository"] if kind == "promise_change" and record.origin else asking.get("repository")
        repo = facade().get_repo(stamped) if stamped else None
        if not repo or repo["repo"] != stamped:
            raise Changed("The newest assessment is not finished." if not stamped and kind == "retry_limit" else
                          "The question no longer names one registered Repository.")
        settings = private_digest([repo, load_settings(use_root=True)])
        if kind == "promise_change":
            if (not record.request or record.card_id != card_id or record.submission or
                    record.request.data["reason"] not in rules.DIGEST_REASONS):
                raise Changed("The amendment is no longer current.")
            prior = governing_plan(events[:record.request.n - 1]).submission
            if not prior:
                raise Changed("The original promise is unavailable.")
            before, digest = recorded_promise(prior)
            _, after = read_definition(run_data_dir(stream))
            data = _promise(record.request.data["unit"], tasks, runs, card_id, block, before, after, digest, asked)
            token = data["proposed"]
        else:
            if record.request and record.request.data.get("requests_plan") and not record.submission:
                record = governing_plan(events[:record.request.n - 1])
            token = "absent"
            if record.submission:
                token = record.submission.data["documents"]["spec.md"]
                recorded_document(stream, "spec.md", token)
            from ..ledger.builds import builds, review_inputs
            from ..verification.review_record import check_inputs, reviews
            attempts = builds(events)
            joined = check_inputs(reviews(events), attempts, review_inputs(attempts, tasks))
            data = _assessment(repo, stream, unit, joined, runs, token, local, known_head, events)
            # Even an identical Specification can answer a different plan request.
            data["submission"] = record.submission.id if record.submission else None
        return recorded(dict(data, slug=repo["slug"], repository=stamped, settings=settings, request=token, board=board_id(), board_mark=board))
    except Changed:
        raise
    except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError, ImportError) as exc:
        raise StateUnknown("Cannot verify the terms right now. Try again.", stream) from exc


def limit_terms(facts: dict[str, Any]) -> dict[str, Any]:
    labels = {"complete_fix": "One more Build", "different_approach": "Try another approach",
              "spec_conflict": "Change the request", "verification_problem": "Fix the check"}
    starts = {"one_build": "Start one Build with the complete fix inventory.",
              "directed_build": "Start one Build following your direction without changing a plan.",
              "amendment": "Start one amendment. Build waits until the amendment is done.",
              "none": "Start no Card. Verification needs attention instead of another Build."}
    choices = [{"id": code, "label": label, "consequence": starts[rules.decision_effect(facts["mode"], code)]}
               for code, label in labels.items() if code != "complete_fix" or facts["listed"]]
    target = facts["target"]
    name = target["branch"] or f"change #{target['pr_number']}"
    moved = "" if facts["reviewed"] == target["head_sha"] else f" The assessment reviewed {facts['reviewed']}, not this new head."
    limit = facts["max_retries"]
    budget = f"the Retry limit is {limit} Retries" if limit is not None else "there is no Retry limit"
    reason = f"Round {facts['round']} was rejected after {facts['retries_used']} Retries; {budget}."
    if facts["lost"]:
        reason += f" You answered this before, but Card {facts['lost'][-1]} was deleted before it handed anything over."
    if not facts["listed"]:
        reason += " One more Build is not offered: the assessment lists no complete fix inventory."
    return {"question": f"Repairs stopped for {facts['unit'] or name}. What should happen next?",
            "why": f"{reason}\n{facts['why']}\nRecommendation: {facts['recommendation']}\n{name} at {target['head_sha']}.{moved}",
            "options": choices, "recommended": facts["recommended"], "blocks": "No further repair starts until you decide."}


def promise_terms(facts: dict[str, Any]) -> dict[str, Any]:
    return {"question": "Approve this change to the promised behaviour?",
            "why": f"Before:\n{facts['before']}\n\nAfter (proposed promise):\n{facts['promise']}",
            "options": [{"id": "approve_promise", "label": "Approve the change",
                         "consequence": "Resume this amendment and allow exactly the promise shown."},
                        {"id": "keep_promise", "label": "Keep the original promise",
                         "consequence": "Send this amendment back to restore the original Goals and Non-goals."}],
            "recommended": "keep_promise", "blocks": "This amendment cannot finish until you decide."}


def refreshed(q: Question, *, local: bool = False) -> tuple[dict[str, Any] | None, str]:
    data = q.asked.data
    old, kind = data["facts"], data["kind"]
    try:
        facts = read_facts(q.asked.stream, kind, old["card_id"], old["unit"], local=local,
                           known_head=old.get("target", {}).get("head_sha"), mark=old["board_mark"],
                           asked=old)
    except Changed as exc:
        return None, str(exc)
    if same_facts(kind, old, facts):
        return data, ""
    terms = (limit_terms if kind == "retry_limit" else promise_terms)(facts)
    return pinned(dict(data, **terms, repo=facts["slug"], facts=facts)), "The facts changed."


class Repair:
    """The action id is the Card key. A restart looks for its committed effect, including archived Cards."""

    def __init__(self, request: Event, events: list[Event]):
        self.request = request
        self.decision = next(e for e in events if e.id == request.cause)
        self.q = questions(events)[str(self.decision.cause)]
        self.facts = self.q.asked.data["facts"]
        self.stream = request.stream
        self.choice = self.decision.data["option"]
        self.label = self.q.option(self.choice)["label"]
        self.card_id = self.facts["card_id"]
        self.key = f"decision:{request.id}"
        # A board restored to the instant of the question still passes its history check.
        # A Build already observed for this answer must never be created a second time.
        attempts = {e.id for e in events if e.type == "attempt.started" and e.cause == self.decision.id}
        requests = {e.id for e in events if e.type == "action.requested" and e.cause in attempts and e.data["kind"] == "build_card"}
        self.observed = next((e.data["receipt"]["build_card_id"] for e in events if e.type == "observation.recorded"
                              and e.cause in requests and e.data["kind"] == "build_card"), None)
        self.result: dict[str, Any] = {}
        self.question: dict[str, Any] | None = None

    def _comment(self) -> str:
        return (f"Owner direction: {self.label}. {self.q.option(self.choice)['consequence']}\n"
                f"Owner note: {self.decision.data['note'] or 'None'}\nDecision: {self.decision.id}")

    def look(self) -> str:
        promise = self.request.data["kind"] == "promise_change"
        with open_board_ro() as conn:
            if board_id() != self.facts["board"]:
                return "wait"
            if not continues_from(conn, self.facts["board_mark"]):
                self.result = {"error": "The board of this decision changed."}
                return "refused"
            if promise:
                row = conn.execute("SELECT c.task_id, t.status FROM task_comments c JOIN tasks t ON t.id=c.task_id "
                                   "WHERE c.task_id=? AND c.author=? AND c.body=?",
                                   (self.card_id, PLUGIN_ID, self._comment())).fetchone()
                if row and row[1] in ("blocked", "triage") and (current_block(conn, self.card_id) or {}).get("id") == self.facts["block"]:
                    return "release" if self._current() else "refused"
            else:
                row = conn.execute(f"SELECT id FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN}=? AND idempotency_key=?",
                                   (self.stream, self.key)).fetchone()
            if self.observed and (not row or row[0] != self.observed):
                self.question, _ = refreshed(self.q)
                self.result = {"error": f"Build Card {self.observed} is missing. No second Build was started."}
                return "refused"
            if row:
                self.result = {"card_id": row[0]}
                return "done"
        if not self._current():
            return "refused"
        if promise:
            return "resume"
        effect = rules.decision_effect(self.facts["mode"], self.choice)
        return "done" if effect == "none" else effect

    def _current(self) -> bool:
        live, reason = refreshed(self.q)
        if live == self.q.asked.data:
            return True
        self.question = live
        self.result = {"error": f"{reason} Nothing was started."}
        return False

    @contextmanager
    def _fence(self) -> Iterator[Callable[[Any, str], None]]:
        def last(conn: Any, card_id: str) -> None:
            if not self._current():
                raise Changed(self.result["error"])
        with settings_lock(), repos_store_lock():
            yield last

    def perform(self, step: str) -> str | None:
        try:
            if step == "resume":
                with open_board(None) as conn, board_txn(conn):
                    check_card_creation(conn, self.stream)
                    if not self._current():
                        return "refused"
                    host_add_comment()(conn, self.card_id, PLUGIN_ID, self._comment())
            elif step == "release":
                # Hermes owns the unblock transaction. After a crash the comment and the block id
                # distinguish a pending release from an already resumed or newly blocked Card.
                with open_board(None) as conn:
                    check_card_creation(conn, self.stream)
                    if not self._current():
                        return "refused"
                    row = conn.execute("SELECT status FROM tasks WHERE id=?", (self.card_id,)).fetchone()
                    if not row or row[0] not in ("blocked", "triage") or not resume_amendment(conn, self.card_id, triage=row[0] == "triage"):
                        raise OSError("The amendment did not resume.")
            else:
                with plan_approval_lock():
                    self._create(step)
        except Changed:
            return "refused"
        except DraftChanged as exc:
            self.result = {"error": str(exc)}
            return "wait"
        except (PlanApprovalRequired, StoreUnreadable):
            return "wait"
        return None

    def _create(self, step: str) -> None:
        repo = facade().get_repo(self.q.asked.data["repo"])
        if not repo or not self._current():
            raise Changed("The Repository changed.")
        f = self.facts
        start = AutomaticStart(self.decision.id, self.q.asked.data["session"] or None, self.key, ReviewTarget(**f["target"]), self._fence)
        brief = f"Continue Build {f['build']} at {start.target.head_sha}. Follow the owner's direction on this Card."
        if step == "amendment":
            reason = "approach" if self.choice == "different_approach" else "spec_conflict"
            spawn_amendment_locked(repo, self.stream, f["unit"], reason, brief, None, None, None, start=start)
        else:
            try:
                spawn_build_locked(repo, self.stream, self.label, brief, parents=None, session_id=None, board=None,
                                   idempotency_key=self.key, repro_test_path=None, clean_unit=f["unit"], allow_closed=False,
                                   start=start, **f["route"])
            except LedgerUnavailable:
                # The board commit may have succeeded before confirmation was interrupted.
                if self.look() == "done":
                    self.confirmed()
                raise

    def confirmed(self) -> None:
        # This runs for both creation and recovery by key, before the runner settles the action.
        from .driver import subscribe_starting_session

        session = self.q.asked.data["session"]
        if session and self.request.data["kind"] == "retry_limit" and (card := self.result.get("card_id")):
            subscribe_starting_session(self.stream, session, card)

    def told(self) -> str:
        card = self.result.get("card_id")
        return self.label + ": " + (f"Card {card} is continuing." if card else self.result.get("error", "No Card was started."))
