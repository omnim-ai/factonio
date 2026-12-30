"""One owner question, its answer and the work the answer authorizes."""

from __future__ import annotations

import re
from typing import Any

from .. import ledger
from ..foundation.store_kanban import gate_state, open_board_ro, require_known_state
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import StateUnknown, is_utf8_text
from ..ledger import Event, New
from ..ledger.events import stored_text
from ..ledger.questions import FIELDS, Conflict, Question, questions
from ..runtime import decision_host as host
from ..verification.decision_host import Caller, Terms, caller_verdict, confirmed_desktop, terms_digest, typed_prefix_verdict
from . import actions, pause_owner
from .common import facade


def finished(stream: str) -> bool:
    """Use the board's archive rule and the same closure rule as Desktop, never a synthetic withdrawal."""
    with open_board_ro(None) as conn:
        if pause_owner.archived(conn, stream):
            return True
    state, cards, _ = facade()._closure_snapshot(stream, None, None)
    if not state["ok"] or not cards:
        raise StateUnknown("Cannot establish whether this Workstream is finished.", stream)
    return bool(state["closed"])


def _require_open(stream: str) -> None:
    if finished(stream):
        raise Conflict("This Workstream is finished. It no longer takes questions or answers.")
    require_known_state(stream)  # a pause is known state and permits a decision


def _get(events: list[Event], identity: str) -> Question:
    if not isinstance(identity, str) or not (q := questions(events).get(identity)):
        raise Conflict("This question is no longer available. Review the open questions.")
    return q


def _text(value: Any, field: str) -> str:
    if not is_utf8_text(value) or not value.strip() or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value):
        raise ValueError(f"{field} needs nonempty text without control characters.")
    return stored_text(value.strip(), "orchestrator")


def _terms(args: dict[str, Any]) -> dict[str, Any]:
    if args.keys() - {"workstream", *FIELDS}:
        raise ValueError("Give only the Workstream and the terms of the question.")
    options = args.get("options")
    if not isinstance(options, list) or len(options) < 2:
        raise ValueError("Give at least two options.")
    offered, ids = [], set()
    for item in options:
        if not isinstance(item, dict) or item.keys() != {"id", "label", "consequence"}:
            raise ValueError("Options need an id, label and consequence.")
        option = {k: _text(v, f"options: {k}") for k, v in item.items()}
        key = option["id"]
        if key != item["id"] or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", key) or key in ids:
            raise ValueError("Options need distinct, short ids made of letters, digits, dots, underscores or hyphens.")
        ids.add(key)
        offered.append(option)
    if not isinstance(args.get("recommended"), str) or args["recommended"] not in ids:
        raise ValueError("Recommended must be one of the offered option ids.")
    return {"question": _text(args.get("question"), "question"), "why": _text(args.get("why"), "why"),
            "options": offered, "recommended": args["recommended"],
            "blocks": _text(args["blocks"], "blocks") if "blocks" in args else ""}


def ask_owner(args: dict[str, Any], session: str | None) -> dict[str, Any]:
    stream = validate_workstream_slug(args.get("workstream"))
    if args.keys() == {"workstream", "status"}:
        q = _get(ledger.read(stream), args["status"])
        view = q.view()
        if not q.end and finished(stream):
            view["state"] = "finished"
        return {"ok": True, **view}
    if args.keys() == {"workstream", "withdraw", "why"}:
        reason = _text(args["why"], "why")

        def withdraw(events: list[Event]) -> list[New]:
            q = _get(events, args["withdraw"])
            _require_open(stream)
            if q.end or q.asked.data["kind"] != "question":
                raise Conflict("Only an open orchestrator question can be withdrawn.")
            return [New("decision.withdrawn", "orchestrator", {"reason": reason}, cause=q.asked.id)]

        ledger.append(stream, withdraw)
        return {"ok": True, "question_id": args["withdraw"], "state": "withdrawn"}

    return ask(stream, "question", args, session)


def ask(stream: str, kind: str, args: dict[str, Any], session: str | None) -> dict[str, Any]:
    """Ask once per kind and set of terms. A duplicate cannot redirect the answer."""
    prepare, _ = _KINDS[kind]
    fields = prepare(args)
    if not isinstance(session, str) or not host.valid_session(session) or stored_text(session, "orchestrator") != session:
        raise ValueError("The asking session is missing or cannot receive an answer.")
    repo = pause_owner.repo_slug(stream)
    if not repo:
        raise ValueError("Unknown Workstream. Ask about a Workstream that has started.")
    digest = terms_digest(fields)
    data = {**fields, "digest": digest, "kind": kind, "session": session, "repo": repo}
    previous: list[Event] = []

    def open_once(events: list[Event]) -> list[New]:
        _require_open(stream)
        for q in questions(events).values():
            if not q.end and q.asked.data["kind"] == kind and q.asked.data["digest"] == digest:
                previous.append(q.asked)
                return []
        return [New("decision.asked", "orchestrator", data)]

    asked, = ledger.append(stream, open_once) or previous
    return {"ok": True, **Question(asked).view(), "directive": f'::decision{{question="{asked.id}"}}'}


def read_question(identity: str) -> dict[str, Any] | None:
    """One snapshot for the answer and its delivery. A request alone is not delivery."""
    if not re.fullmatch(r"e_[0-9a-f]{12}", identity):
        return None
    for stream, events in ledger.histories("decision.asked").items():
        if not (q := questions(events).get(identity)):
            continue
        data = q.asked.data
        view = {**q.view(), "id": identity, "at": q.asked.at, "repo": data["repo"], "digest": data["digest"]}
        if not q.end:
            if finished(stream):
                return {**view, "state": "finished"}
            if data["kind"] not in _KINDS or terms_digest(q.terms()) != data["digest"]:
                return {**view, "state": "changed"}
        elif q.end.type == "decision.withdrawn":
            return view
        else:
            requests = {e.id for e in events if e.type == "action.requested" and e.cause == q.end.id
                        and e.data["kind"] == "tell_session" and e.data["question_id"] == identity}
            view["delivered"] = any(e.type == "action.settled" and e.cause in requests and e.data["outcome"] == "done"
                                    for e in events)
            if view["delivered"]:
                return view
        with open_board_ro(None) as conn:
            return {**view, "paused": gate_state(conn, stream) is not None}
    return None


def _tell_session(q: Question, choice: dict[str, str], events: list[Event]) -> dict[str, Any]:
    _require_open(q.asked.stream)  # Recheck inside the answer append, after returning any standing receipt.
    return {"kind": "tell_session", "session": q.asked.data["session"], "question_id": q.asked.id,
            "question": q.asked.data["question"], "label": choice["label"]}


# One entry per kind: prepare the options and facts, then recheck them under append and name the action.
_KINDS = {"question": (_terms, _tell_session)}


def confirmation(stream: str, question: str, option: str, note: str, digest: str) -> Terms:
    return Terms(question, 1, digest, option, {"stream": stream, "note": note}, "cli")


def decide(stream: str, question: str, option: str, note: str, digest: str, caller: Caller,
           *, typed: str | None = None) -> dict[str, Any]:
    if caller.surface == "cli":
        allowed = caller_verdict(caller, host.support()).allowed and typed_prefix_verdict(
            typed, confirmation(stream, question, option, note, digest)).allowed
    else:
        allowed = confirmed_desktop(caller)
    if not allowed:
        raise PermissionError("Only the owner can confirm this answer.")
    if not is_utf8_text(note) or len(note) > 4000 or "\0" in note:
        raise ValueError("A note can have at most 4000 characters and no NUL.")
    previous: list[Event] = []

    def answer(events: list[Event]) -> list[New]:
        q = _get(events, question)
        data = q.asked.data
        current = terms_digest(q.terms())
        if current != data["digest"] or current != digest or data["kind"] not in _KINDS:
            raise Conflict("The question changed. Review it again.")
        choice = q.option(option)
        made = {"kind": data["kind"], "option": option, "note": stored_text(note, "owner"), "digest": current}
        if q.end:
            if q.end.type != "decision.made" or q.end.data != made:
                raise Conflict("This question was withdrawn or already has a different answer.")
            previous.append(q.end)
            return []
        _, start = _KINDS[data["kind"]]
        request = start(q, choice, events)
        return [New("decision.made", "owner", made, cause=question),
                New("action.requested", "system", request, cause=ledger.PREVIOUS)]

    written = ledger.append(stream, answer)
    if written:
        actions.run(written[1])
    return {"decision_id": (written or previous)[0].id, "workstream": stream, "replayed": not written}
