"""One rejected round, the owner's successive answers, and one optional specialist attempt."""

from __future__ import annotations

import logging
import re
import sqlite3
import subprocess
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable, ContextManager

from .. import ledger
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, WORKSTREAM_SELECT, open_board_ro, query_workstream_cards, resolve_kanban_db_path
from ..foundation.validators import is_full_sha
from ..foundation.vocabulary import StateUnknown
from ..ledger import Event, New
from ..ledger.events import Cause, stored_text
from ..ledger.questions import Conflict, Question, bound_terms, questions
from ..ledger.reviews import KIND
from ..ledger.store import review_versions
from ..projections.watermark import open_trail
from ..trail.store import workstream_column
from ..projections.covered_failures import finding_texts
from ..repos.delivery_target import live_repair_head
from ..repos.publish_remote import git_read
from ..repos.publish_verify import local_verify_outcome, review_evidence, verify_state_outcome
from ..repos.round_scope import published_branches, round_matches
from ..repos.specialist_gate import SpecialistStoreUnavailableError, specialist_evidence, specialist_review
from ..trail import keyed_decision, query_decisions_in_append_order
from ..verification.decision_host import terms_digest
from ..verification.panel import classify_phase_from_card, newest_verdict_run, parse_json_dict, verdict_bucket
from ..verification.pause import round_lane_ids
from ..verification.review_correction import assessment_stamps
from ..verification.rounds import SubjectClaim
from ..verification.specialist_rerun import parse_request, rerun_availability
from .common import facade
from .retry_limit import load_unit_retry_context

Row = dict[str, Any]
_MOVED = "The review or the change moved on. This question no longer applies."
_UNKNOWN = "Cannot check this review right now. Please try again."


def terms(f: Row) -> Row:
    review, after = f["review"], f["after"]
    name = "required specialist reviews" if f["scope"] == "specialist" else "AI review"
    target = f"{review['head_sha'][:8]} into {review['base_branch']}"
    change = f["change_id"]
    subject = f"Change #{change}" if isinstance(change, int) else f"branch {change}"
    why = [f"{f['repository']} · {subject} · {target}", *f["findings"]]
    options: list[Row] = []
    if after == "accept_review":
        question = f"Take back your acceptance of the {name} for {target}?"
        options.append({"id": "take_back", "label": "Take back acceptance", "needs_note": True, "still_waits": True,
                        "consequence": "This review will block the change again."})
    else:
        question = f"Accept the {name} for {target} despite the findings?"
        effect = "Accept responsibility for this round only. This does not publish, land or waive any other check."
        if f["scope"] == "specialist" and f["before_publication"]:
            effect += " After publication, landing needs a separate review decision."
        options.append({"id": "accept_review", "label": "Accept review", "needs_note": True, "consequence": effect})
        if not after:
            options.append({"id": "leave_review", "label": "Leave it", "consequence": "This does not accept the round, unlock landing or start a Retry. You can still accept it later."})
            for rid, attempt in f["reruns"].items():
                options.append({"id": f"retry_{rid}", "label": f"Rerun {attempt['name']}",
                                "consequence": "Start one fresh attempt for this reviewer. It costs one Retry."})
            if f.get("unavailable"):
                why.append(f["unavailable"])
    why.append("The original verdict stays on the record.")
    return {"question": question, "why": "\n".join(why), "options": options,
            "recommended": "leave_review" if not after else "", "blocks": "" if after == "accept_review" else "This review has not passed."}


def _data(f: Row, session: str) -> Row:
    data = {**terms(f), "kind": KIND, "repo": f["slug"], "session": session, "facts": f}
    return {**data, "digest": terms_digest(bound_terms(data))}


def lock(review: bool) -> ContextManager[Any]:
    """No new round or repair may start between the last check of a review and its answer."""
    from ..config.config import kanban_spawn_lock

    return kanban_spawn_lock(resolve_kanban_db_path(None)) if review else nullcontext()


def follow_up(data: Row, option: str) -> list[New]:
    if data["kind"] != KIND or option.startswith("retry_"):
        return []
    f = dict(data["facts"], after="" if option == "take_back" else option)
    return [New("decision.asked", "system", _data(f, data["session"]), cause=Cause.DECISION)]


def _line(name: str, verdict: str, meta: Row) -> str:
    parts = []
    behavior = meta.get("phase") == "verify-behavior"
    findings = meta.get("findings")
    for item in findings if isinstance(findings, list) else ():
        for line in finding_texts([item], (), behavior=behavior):
            location = item.get("location") if isinstance(item, dict) and not behavior else None
            parts.append(f"{location}: {line}" if location else line)
    if not parts and verdict == "inconclusive":
        parts = finding_texts(meta.get("limits"), (), behavior=behavior)
    if not parts and not behavior and meta.get("reason"):
        parts = finding_texts([meta["reason"]], ())
    quoted = ["“" + p.replace("“", '"').replace("”", '"') + "”" for p in parts[:3]]
    if len(parts) > 3:
        quoted.append(f"and {len(parts) - 3} more.")
    detail = " ".join(quoted) or "No finding text is available."
    text = stored_text(f"{name} · {'Rejected' if verdict == 'reject' else 'Inconclusive'}: {detail}", "worker")
    return re.sub(r"[a-fA-F0-9]{40,64}", lambda m: m[0][:8], "\n".join(" ".join(line.split()) for line in text.splitlines()))


def _built_in(f: Row, head: str, base: str, claim: SubjectClaim, ids: list[str], runs: Row, ev: Row) -> Row | None:
    repo, cid = f["repository"], f["change_id"]
    result = (verify_state_outcome(repo, cid, head_sha=head, base_branch=base, claim=claim) if isinstance(cid, int)
              else local_verify_outcome(repo, cid, head, base, claim.workstream, claim))
    review = review_evidence(result, repo, head, base)
    if not review or review["round_id"] != f["round"]:
        return None
    lanes = {lane.get(f"verify_{phase}_task_id"): (phase, lane.get("vendor"))
             for lane in ev.get("panel_lanes") or [ev] if isinstance(lane, dict) for phase in ("code", "behavior")}
    failed: dict[str, int] = {}
    lines, words = [], []
    for card in ids:
        verdict, run, _ = newest_verdict_run(runs.get(card))
        bucket = verdict_bucket(verdict)
        if not run or bucket not in ("reject", "inconclusive") or not (review["panel_id"] or card in result.verdicts):
            continue
        meta = parse_json_dict(run.get("metadata"))
        if meta.get("phase") == "verify-specialist":
            continue
        phase, vendor = lanes.get(card, (None, None))
        if phase:
            meta["phase"] = f"verify-{phase}"
        name = "Behavior Check" if meta.get("phase") == "verify-behavior" else "Code Check"
        if vendor:
            name += f" ({vendor})"
        lines.append(_line(name, bucket, meta))
        words.append(f"{name} · {'Rejected' if bucket == 'reject' else 'Inconclusive'}")
        failed[card] = _run_id(run)
    return dict(f, scope="built_in", review=review, card_id=next(iter(failed), ids[0]), failing="; ".join(words),
                deciding_runs=failed,
                findings=lines or ["The Verification Panel was inconclusive."])


def _run_id(run: Row | None) -> int:
    """An identical verdict on the same Card can still be a new rejection."""
    if not run or type(run.get("id")) is not int:
        raise OSError(_UNKNOWN)
    return int(run["id"])


def _specialists(f: Row, head: str, base: str, claim: SubjectClaim, repo: Row, tasks: list[Row], runs: Row) -> Row | None:
    cid = f["change_id"]
    target = {"pr_number": cid} if isinstance(cid, int) else {"branch": cid}
    result = specialist_review(f["repository"], target, live_head=head, target_base=base, claim=claim,
                               verify_round_id=f["round"], raise_unavailable=True)
    review = specialist_evidence(repo, target, result, live_head=head, target_base=base)
    if not review:
        return None
    failed = [r for r in result["reviewers"] if r["id"] in result["failing_reviewer_ids"]]
    limit, entry, cards, builds, _, decision, amended, mode, used, _ = load_unit_retry_context(
        str(claim.workstream), repo, f["unit"], tasks, runs)
    if used is None:
        raise OSError(_UNKNOWN)
    blocked = rerun_availability(cards, f["unit"], builds, runs, limit, decision, entry=entry,
                                  amendment_done=amended, mode=mode, epoch_used=used).refusal
    word = "rejected" if any(r["state"] == "reject" for r in failed) else "inconclusive"
    return dict(f, scope="specialist", review=review, card_id=failed[0]["card_id"],
                deciding_runs={r["card_id"]: _run_id(newest_verdict_run(runs.get(r["card_id"]))[1]) for r in failed},
                failing="; ".join(f"{r['name']} · {'Rejected' if r['state'] == 'reject' else 'Inconclusive'}" for r in failed),
                review_reason=f"Specialist review {word}: {', '.join(r['name'] for r in failed)}",
                findings=[_line(r["name"], r["state"], r) for r in failed],
                unavailable="A fresh attempt is unavailable: the Unit cannot spend another Retry now." if blocked else "",
                reruns={} if blocked else {r["id"]: {"attempt": r["controlling_attempt"], "name": r["name"]} for r in failed})


def _live(f: Row, repo: Row, *, local: bool) -> bool:
    head, base = f["review"]["head_sha"], f["review"]["base_branch"]
    change = f["change_id"]
    if isinstance(change, int):
        return local or live_repair_head(repo, change, base) == head
    root = Path(repo["path"]).expanduser()
    def tip(ref: str) -> str:
        return git_read(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"refs/{ref}^{{commit}}", absent=(1,)).strip()
    if tip(f"heads/{change}") != head:
        return False
    target = tip(f"heads/{base}") or tip(f"remotes/origin/{base}")
    return bool(target and git_read(root, "rev-list", "--max-count=1", head, f"^{target}").strip())


def _target(row: Row, rows: list[Row]) -> int | str | None:
    ev = row["evidence"]
    change = ev.get("pr_number") or ev.get("branch")
    for other in reversed(rows):
        if other["repo_slug"] != row["repo_slug"] or other["is_superseded"]:
            continue
        number = other["evidence"].get("change_id")
        if other["decision"] == "publish_change" and isinstance(number, int) and round_matches(
                ev, {"pr_number": number}, published_branches([other], number)):
            change = number
            break
    landed = any(r["decision"] == "land_change" and r["repo_slug"] == row["repo_slug"] and not r["is_superseded"]
                 and r["result"] == "merged" and r["evidence"].get("change_id") == change for r in rows)
    return None if landed else change


def _board(stream: str) -> tuple[list[Row], Row, dict[str, int]]:
    db = resolve_kanban_db_path(None)
    with open_board_ro() as conn:
        status, tasks, runs = query_workstream_cards(db, workstream=stream, conn=conn)
        order = {c: i for c, i in conn.execute(f"SELECT id, rowid FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN}=?", (stream,))}
    if status != "ok":
        raise OSError(_UNKNOWN)
    return tasks, runs, order


def failure_order(ids: list[str], order: dict[str, int], *, panel: bool = False) -> int | None:
    """One Panel begins with its first lane. Independent failures survive until all have been retried."""
    if not ids or not all(c in order for c in ids):
        return None
    return (min if panel else max)(order[c] for c in ids)


def _successor(review: Row, ids: list[str], order: dict[str, int], builds: list[str]) -> str | None:
    failed = review["review"].get("verify_card_ids")
    start = failure_order(failed or ids, order, panel=not failed)
    return max((b for b in builds if start is not None and order[b] > start), key=order.__getitem__, default=None)


def _current(stream: str, *, local: bool, retired: dict[tuple[str, str], str]) -> list[Row]:
    tasks, runs, order = _board(stream)
    rows = query_decisions_in_append_order(("spawn_verify", "publish_change", "land_change"), workstream=stream)
    stamps = {t["id"]: assessment_stamps(t["body"]) for t in tasks}
    successors = [t["id"] for t in tasks if classify_phase_from_card(t) in ("build", "assess")]
    found = []
    seen: set[tuple[Any, ...]] = set()
    for row in reversed(rows):
        if row["decision"] != "spawn_verify" or row["is_superseded"]:
            continue
        ev, slug = row["evidence"], row["repo_slug"]
        ids = [c for c in round_lane_ids(ev) if c in order]
        if not ids:
            continue
        repository, _, unit = stamps[ids[0]]
        unit = ev.get("unit") or unit
        repo = facade().get_repo(slug)
        if not repo or repo["repo"] != repository or (slug, unit) in seen:
            continue
        seen.add((slug, unit))
        builds = [b for b in successors if stamps[b][::2] == (repository, unit)]
        head, base = ev.get("head_sha"), ev.get("reviewed_base_branch") or ev.get("base_branch")
        change = _target(row, rows)
        if not is_full_sha(head) or not base or not change:
            continue
        f = dict(repository=repository, slug=slug, unit=unit, round=row["id"], change_id=change, after="", reruns={},
                 before_publication=isinstance(change, str) and repo.get("forge") != "local")
        claim = SubjectClaim(workstream=stream, unit=unit, unit_named=True)
        built_in = round_lane_ids(dict(ev, specialists=None))
        reviews = [_built_in(f, head, base, claim, built_in, runs, ev)] if built_in else []
        if ev.get("specialists"):
            reviews.append(_specialists(f, head, base, claim, repo, tasks, runs))
        for review in reviews:
            if not review or not _live(review, repo, local=local):
                continue
            if successor := _successor(review, ids, order, builds):
                retired[row["id"], review["scope"]] = successor
            found.append(review)
    pending = {t["id"] for t in tasks if t["status"] in ("todo", "ready", "running")}
    return [f for f in found if retired.get((f["round"], f["scope"])) in pending | {None}]


def _read(stream: str, *, local: bool, retired: dict[tuple[str, str], str] | None = None) -> list[Row]:
    try:
        moved = {} if retired is None else retired
        current = _current(stream, local=local, retired=moved)
        return current if retired is not None else [f for f in current if (f["round"], f["scope"]) not in moved]
    except (OSError, sqlite3.Error, subprocess.SubprocessError, SpecialistStoreUnavailableError, ValueError) as exc:
        raise StateUnknown(_UNKNOWN, stream) from exc


def _same(old: Row, new: Row) -> bool:
    # The round selector proves the publication link. Only specialist terms also pin the target itself.
    if old["after"] == "accept_review" and old["review"] == new["review"]:
        # A take-back stays available while this exact acceptance still clears the gate.
        return True
    return old == dict(new, after=old["after"], change_id=old["change_id"], before_publication=old["before_publication"])


def _withdraw(q: Question, successor: str | None = None) -> New:
    data = {"reason": _MOVED}
    if successor:
        data["successor"] = successor
    return New("decision.withdrawn", "system", data, cause=q.asked.id)


def check_local(q: Question) -> None:
    f = q.asked.data["facts"]
    if isinstance(f["change_id"], int):
        return
    try:
        repo = facade().get_repo(f["slug"])
        if repo and not _live(f, repo, local=True):
            ledger.append(q.asked.stream, lambda events: [_withdraw(q)] if questions(events).get(q.asked.id) == q else [])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise StateUnknown(_UNKNOWN, q.asked.stream) from exc


def authorize(q: Question, choice: dict[str, str], events: list[Event]) -> Row:
    stream, data = q.asked.stream, q.asked.data
    f = data["facts"]
    if terms(f) != q.terms() or not any(_same(f, live) for live in _read(stream, local=False)):
        ledger.append(stream, lambda current: [_withdraw(q)] if events == current else [])
        raise Conflict(_MOVED)
    if choice["id"].startswith("retry_"):
        return {"kind": "retry_specialist", "reviewer": choice["id"][6:]}
    return {"kind": "tell_session", "session": data["session"], "question_id": q.asked.id,
            "question": data["question"], "label": choice["label"]}


def sync(stream: str, finished: Callable[[str], bool]) -> None:
    from .driver import starting_session

    history = ledger.read(stream)
    retired: dict[tuple[str, str], str] = {}
    current = [] if finished(stream) else _read(stream, local=True, retired=retired)
    writes = []
    for q in questions(history).values():
        if q.asked.data["kind"] != KIND:
            continue
        old = q.asked.data["facts"]
        if q.end and q.end.type == "decision.made":
            continue
        same = next((f for f in current if _same(old, f)), None)
        if same:
            current.remove(same)
        successor = retired.get((old["round"], old["scope"]))
        if not q.end and (not same or successor):
            writes.append(_withdraw(q, successor))
    for f in current:
        writes.append(New("decision.asked", "system", _data(f, starting_session(stream) or "")))
        if successor := retired.get((f["round"], f["scope"])):
            # A late handoff can already have a Retry. It must never be actionable, even briefly.
            writes.append(New("decision.withdrawn", "system", {"reason": _MOVED, "successor": successor}, cause=ledger.PREVIOUS))
    if writes:
        if not ledger.append(stream, lambda events: writes if events == history else []):
            raise StateUnknown(_UNKNOWN, stream)


_checked: dict[str, Any] = {}


def missed(conn: sqlite3.Connection, finished: Callable[[str], bool]) -> None:
    """An idle turn reads only board identities and local refs. Lost hooks leave the watermark behind."""
    streams: dict[str, list[Any]] = {}
    for stream, card, status, run in conn.execute(
            f"SELECT {WORKSTREAM_SELECT}, id, status, (SELECT max(id) FROM task_runs WHERE task_id=tasks.id) "
            "FROM tasks WHERE skills LIKE '%factonio:verify-code%' OR skills LIKE '%factonio:verify-behavior%' "
            "OR skills LIKE '%factonio:verify-specialist%' OR skills LIKE '%factonio:build%' OR skills LIKE '%factonio:assess%' ORDER BY rowid"):
        if stream:
            streams.setdefault(stream, []).append((card, status, run))
    if not streams:
        return
    receipts = review_versions()
    with open_trail() as trail:
        if trail is None:
            return
        ws = workstream_column(trail, "decisions")
        versions = dict(trail.execute(f"SELECT {ws}, max(rowid) FROM decisions WHERE decision IN "
                                      f"('land_change','spawn_verify','verify_panel_consensus','rerun_specialist') GROUP BY {ws}"))
    for stream, cards in streams.items():
        token = versions.get(stream), receipts.get(stream)
        if stream not in versions or _checked.get(stream) == (cards, token):
            continue
        try:
            sync(stream, finished)
            _checked[stream] = cards, token
        except StateUnknown as exc:
            logging.getLogger(__name__).warning("Cannot check reviews for %s yet: %s", stream, exc)


class SpecialistAttempt:
    question: Row | None = None

    def __init__(self, request: Event, events: list[Event]):
        self.request = request
        self.decision = next(e for e in events if e.id == request.cause)
        self.asked = next(e for e in events if e.id == self.decision.cause)
        self.result: Row = {}

    def look(self) -> str:
        return "attempt"

    def perform(self, step: str) -> str:
        f, rid = self.asked.data["facts"], self.request.data["reviewer"]
        request = parse_request(dict(repo=f["slug"], workstream=self.asked.stream, unit=f["unit"], change_id=f["change_id"],
                                     reviewer_id=rid, round_id=f["round"], expected_attempt=f["reruns"][rid]["attempt"],
                                     idempotency_key=self.request.id, why=self.decision.data["note"] or "Owner requested a fresh review."))
        try:
            if not keyed_decision(self.request.id) and not any(_same(f, live) for live in _read(self.asked.stream, local=False)):
                raise ValueError(_MOVED)
            self.result = facade().review_rerun(request, "human", None, None, dict(f["review"], unit=f["unit"]))
            return "done"
        except facade().ReviewForgeUnproven:
            return "wait"
        except ValueError:
            self.result = {"error": "The review changed. No new attempt was started."}
            return "refused"

    def confirmed(self) -> None:
        from .driver import subscribe_starting_session

        if session := self.asked.data["session"]:
            subscribe_starting_session(self.asked.stream, session, self.result["card_id"])

    def told(self) -> str:
        return self.result.get("error") or f"Started a fresh specialist review on Card {self.result['card_id']}."
