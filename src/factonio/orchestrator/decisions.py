"""One owner question, its answer and the work the answer authorizes."""

from __future__ import annotations

import re
import subprocess
from typing import Any

from .. import ledger
from ..foundation.store_kanban import gate_state, open_board_ro, require_known_state
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import StateUnknown, is_utf8_text
from ..ledger import Event, New
from ..ledger.events import stored_text
from ..ledger.questions import FIELDS, Conflict, NoteNeeded as NoteNeeded, Question, bound_terms, questions
from ..runtime import decision_host as host
from ..verification.decision_host import Caller, Terms, caller_verdict, confirmed_desktop, terms_digest, typed_prefix_verdict
from . import actions, limit_terms, pause_owner, promise_terms, refreshed_repair
from . import command_questions, check_review, review_answer, review_follow_up, review_lock, review_terms
from .common import facade
from .publish_questions import publish_terms, same_publish


def finished(stream: str) -> bool:
    """Use the board's archive rule and the same closure rule as Desktop, never a synthetic withdrawal."""
    if stream.startswith("repo:"):
        return False
    with open_board_ro(None) as conn:
        if pause_owner.archived(conn, stream):
            return True
    state, cards, _ = facade()._closure_snapshot(stream, None, None)
    if not state["ok"] or not cards:
        raise StateUnknown("Cannot establish whether this Workstream is finished.", stream)
    return bool(state["closed"])


def _require_open(stream: str) -> None:
    if stream.startswith("repo:"):  # a Repository is never finished
        return
    if finished(stream):
        raise Conflict("This Workstream is finished. It no longer takes questions or answers.")
    require_known_state(stream)  # a pause is known state and permits a decision


def _require_answerable(stream: str, same: bool) -> None:
    """Inside the append, so that no kind of question is answered for work that finished while it was being checked."""
    if not same:
        raise Conflict("The record changed while checking this answer. Review it again.")
    _require_open(stream)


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


def _withdraw(q: Question, reason: str) -> list[New]:
    writes = [New("decision.withdrawn", "system", {"reason": reason}, cause=q.asked.id)]
    if q.asked.data["session"]:
        writes.append(actions.notice(q.asked, f"Withdrawn: {reason}", ledger.PREVIOUS))
    return writes


def _repair_duplicate(q: Question, facts: dict[str, Any], previous: list[Question]) -> list[New]:
    old = q.asked.data["facts"]
    same_handoff = all(old.get(k) == facts.get(k) for k in ("card_id", "run_id", "block"))
    if q.asked.data["kind"] == "worker_question":
        same_handoff = same_handoff and old["request_id"] == facts["request_id"]
    if q.asked.data["kind"] == "merge_only":
        if old["terms"]["change"] != facts["terms"]["change"]:
            return []
        same_handoff = old == facts
        if not same_handoff and not q.end:
            return _withdraw(q, "The Change or its earlier Builds changed.")
    if q.asked.data["kind"] in ("plan", "design"):
        if old["slug"] != facts["slug"]:
            return []
        same_handoff = old == facts and q.asked.data["kind"] == "design"
    if (not q.end and old == facts) or (q.end and q.end.type == "decision.made" and same_handoff):
        previous.append(q)
    elif not q.end and (old["card_id"] == facts["card_id"] or q.asked.data["kind"] in ("plan", "design")):
        return _withdraw(q, "The terms changed.")
    return []


def _reconcile(history: dict[str, Question], data: dict[str, Any], previous: list[Question]) -> list[New]:
    writes = []
    for q in (q for q in history.values() if q.asked.data["kind"] == data["kind"]):
        old = q.asked.data
        if "facts" in data:
            writes.extend(_repair_duplicate(q, data["facts"], previous))
            continue
        if data["kind"] != "publish":
            if not q.end and old["digest"] == data["digest"]:
                previous.append(q)
            continue
        prior, new = old["publication"], data["publication"]
        if prior["slug"] != new["slug"] or (prior["branch"] != new["branch"] and prior["head"] != new["head"]):
            continue
        if same_publish(prior, new):
            if not q.end or q.end.data.get("option") == "not_now":
                previous.append(q)
        elif not q.end:
            if old["session"] == data["session"]:  # it hears of the new question as the answer to its own call
                writes.append(New("decision.withdrawn", "system", {"reason": "The publication terms changed."}, cause=q.asked.id))
            else:
                writes.extend(_withdraw(q, "Another session asked with other terms."))
    return writes


def ask(stream: str, kind: str, args: dict[str, Any], session: str | None) -> dict[str, Any]:
    """Ask once per kind and set of terms. A duplicate cannot redirect the answer."""
    prepare, _ = _KINDS[kind]
    fields = prepare(args)
    publishing = kind == "publish"
    automatic = kind in ("retry_limit", "promise_change", "plan", "design", "worker_question", "merge_only")
    if session is not None or not (automatic or publishing and args["surface"] == "cli"):
        if not isinstance(session, str) or not host.valid_session(session) or stored_text(session, "orchestrator") != session:
            raise ValueError("The asking session is missing or cannot receive an answer.")
    repo = args["slug"] if publishing or automatic else pause_owner.repo_slug(stream)
    if not repo:
        raise ValueError("Unknown Workstream. Ask about a Workstream that has started.")
    data = {**fields, "kind": kind, "session": session or "", "repo": repo}
    data["digest"] = terms_digest(bound_terms(dict(data, facts=args)))
    if publishing:
        data["publication"] = args
    if automatic:
        data["facts"] = args
    previous: list[Question] = []

    def open_once(events: list[Event]) -> list[New]:
        _require_open(stream)
        writes = _reconcile(questions(events), data, previous)
        if not previous:
            writes.append(New("decision.asked", "orchestrator", data))
        return writes

    written = ledger.append(stream, open_once)
    question = previous[-1] if previous else Question(written[-1])
    if question.end:
        return {"ok": False, "published": False, **question.view()}
    directive = f'::decision{{question="{question.asked.id}"}}'
    if publishing:
        return {"ok": False, "published": False, "question_id": question.asked.id, "directive": directive,
                "error": "Publishing needs human approval (show this question and wait for the owner)."}
    return {"ok": True, **question.view(), "directive": directive}


def _card_fields(q: Question) -> dict[str, Any]:
    data = q.asked.data
    if data["kind"] not in ("worker_question", "merge_only"):
        return {}
    fields = {"card_id": data["facts"]["card_id"]}
    if data["kind"] == "merge_only" and q.end and q.end.type == "decision.made":
        from ..trail import merge_only_rows
        from ..verification.merge_only import admissions
        fields["admitted_card_id"] = next((a.card_id for a in admissions(merge_only_rows()) if a.choice_id == q.end.id), None)
    return fields


def read_question(identity: str) -> dict[str, Any] | None:
    """One snapshot for the answer and its delivery. A request alone is not delivery."""
    if not re.fullmatch(r"e_[0-9a-f]{12}", identity):
        return None
    for stream, events in ledger.histories("decision.asked").items():
        if not (q := questions(events).get(identity)):
            continue
        data = q.asked.data
        view = {**q.view(), "id": identity, "at": q.asked.at, "repo": data["repo"], "digest": data["digest"], "kind": data["kind"]}
        view.update(_card_fields(q))
        if not q.end:
            if finished(stream):
                return {**view, "state": "finished"}
            if data["kind"] not in _KINDS or terms_digest(bound_terms(data)) != data["digest"]:
                return {**view, "state": "changed"}
        elif q.end.type == "decision.withdrawn":
            return view
        elif data["kind"] == "worker_question":
            return {**view, "delivery": actions.receipt(stream, q.end.id, False)["message"]}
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
    return {"kind": "tell_session", "session": q.asked.data["session"], "question_id": q.asked.id,
            "question": q.asked.data["question"], "label": choice["label"]}


def _check_publication(q: Question) -> dict[str, Any]:
    from ..repos import Publication

    d = q.asked.data["publication"]
    if publish_terms(d) != q.terms() or d["workstream"] != q.asked.stream:
        raise Conflict("The publication no longer matches the question.")
    try:
        Publication.recheck(d)
    except (OSError, subprocess.SubprocessError) as exc:
        raise StateUnknown(f"Cannot check whether this can still be published: {exc}. Try again.", q.asked.stream) from exc
    except ValueError as exc:
        writes = _withdraw(q, str(exc))
        ledger.append(q.asked.stream, lambda current: writes if _get(current, q.asked.id) == q else [])
        raise Conflict(f"Publication withdrawn: {exc}") from exc
    return dict(d)


def _authorize_repair(q: Question, choice: dict[str, str], events: list[Event]) -> dict[str, Any]:
    return _check_repair(q, local=False)


def _review_data(data: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    fields = _KINDS[data["kind"]][0](facts)
    return dict(data, **fields, facts=facts, digest=terms_digest(dict(fields, facts=facts)))


def _authorize_review(q: Question, choice: dict[str, str], events: list[Event]) -> dict[str, Any]:
    request = _check_repair(q, local=False)
    if choice["id"] == "hold_plan":
        return _review_data(q.asked.data, dict(q.asked.data["facts"], held=True))
    return _tell_session(q, choice, events) if choice["id"].startswith("approve_") else request


def _check_repair(q: Question, *, local: bool) -> dict[str, Any]:
    data = q.asked.data
    if data["kind"] == "merge_only":
        live = data if current_limit(data["facts"], local=local) else None
        reason = "The Change, its base or its earlier Builds changed."
    elif data["kind"] == "worker_question":
        facts = worker_facts(q.asked.stream, data["facts"]["card_id"])
        live = _review_data(dict(data, repo=facts["slug"]), facts) if facts else None
        reason = "The Card no longer waits for this answer."
    elif data["kind"] in ("plan", "design"):
        from . import review_facts
        old = data["facts"]
        facts = review_facts(q.asked.stream, data["kind"], old["repository"], old["unit"])
        live = _review_data(data, facts) if facts and facts["card_id"] == old["card_id"] else None
        reason = "The question changed since it was shown."
    else:
        live, reason = refreshed_repair(q, local=local)
    if live != q.asked.data:
        if live:
            reason += " Review the current request."
        writes = _withdraw(q, reason)
        if live:
            writes.append(New("decision.asked", "system", live))
        ledger.append(q.asked.stream, lambda current: writes if _get(current, q.asked.id) == q else [])
        raise Conflict(reason)
    return {"kind": q.asked.data["kind"]}


def check_question(q: Question) -> None:
    """Withdraw or replace a question only on proof that its terms changed."""
    if q.asked.data["kind"] == "publish":
        _check_publication(q)
    elif q.asked.data["kind"] in command_questions.KINDS:
        command_questions.check(q, local=True)
    elif q.asked.data["kind"] == "review_rejected":
        check_review(q)
    elif "facts" in q.asked.data:
        _check_repair(q, local=True)


# One entry per kind: prepare the options and facts, then recheck them and name the action.
from . import check_note, current_limit, design_terms, merge_terms, plan_terms
from . import worker_facts, worker_terms


def _authorize_publish(q: Question, choice: dict[str, str], events: list[Event]) -> dict[str, Any]:
    request = _check_publication(q)
    if choice["id"] == "not_now":
        return _tell_session(q, choice, events)
    request["consent"] = {"publish_policy": "ask", "approval": "exact_head"}
    return request


def _authorize_limit(q: Question, choice: dict[str, str], events: list[Event]) -> dict[str, Any]:
    _check_repair(q, local=False)
    return _tell_session(q, choice, events)


def _resolve_publication(q: Question, choice: dict[str, str], events: list[Event]) -> dict[str, Any]:
    request = next(e for e in events if e.id == q.asked.cause and e.type == "action.requested")
    resolution = dict(request.data, resolution_of=request.id, selected=q.asked.data["number"],
                      confirm_only=True, leave=choice["id"] == "leave")
    if not resolution["leave"]:
        from ..repos import Publication
        from dataclasses import replace

        check = Publication(replace(request, data=resolution), [])
        if check.look() != "done":
            raise Conflict("Cannot confirm this open request on the terms shown. Leave it alone or check the forge.")
    return resolution


_KINDS = {"question": (_terms, _tell_session), "publication": (_terms, _resolve_publication),
          "worker_question": (worker_terms, _authorize_repair), "merge_only": (merge_terms, _authorize_limit),
          "plan": (plan_terms, _authorize_review), "design": (design_terms, _authorize_review),
          "review_rejected": (review_terms, review_answer),
          "retry_limit": (limit_terms, _authorize_repair),
          "promise_change": (promise_terms, _authorize_repair),
          "publish": (publish_terms, _authorize_publish),
          **{kind: (_terms, command_questions.authorize) for kind in command_questions.KINDS}}


def refuse_owner_decision(decision: str) -> None:
    name = decision.strip().lower().replace("-", "_")
    if any(name in (kind, f"approve_{kind}", f"hold_{kind}", f"change_{kind}", f"{kind}_decision",
                    f"request_{kind}_revision", f"{kind}_approved", f"{kind}_revision_requested") for kind in _KINDS):
        raise ValueError("Only the owner can answer this question. Use the Inbox or `hermes factonio decide`.")


def _resume(data: dict[str, Any]) -> dict[str, Any] | None:
    from ..ledger.publications import attempts
    from ..repos import Publication

    histories = ledger.histories("action.requested")
    ordered = sorted((pair for events in histories.values() for pair in attempts(events)), key=lambda p: -p[0].seq)
    for prior, end in ordered:
        if prior.data["initial"].get("refused") or any(prior.data.get(k) != data[k] for k in ("repo", "branch", "head", "base")):
            continue
        if end and end.data["outcome"] == "refused":
            if end.data["result"].get("check") == "request_ended":
                return dict(end.data["result"])
            break
        if prior.data["draft"] != data["draft"]:
            return dict(data["initial"], refused=True, check="draft_mismatch",
                        error="A draft and a ready request are different. Nothing was changed.")
        if end is None:
            return actions.claimed(prior)
        if end.data["outcome"] == "unknown":
            return dict(end.data["result"])
        if end.data["outcome"] == "done":
            receipt = end.data["result"]
            replay = Publication(prior, histories[prior.stream])
            replay.number = receipt["change_id"]
            return {**receipt, "draft": replay.result["draft"]} if replay.look() == "done" else replay.result
        break
    return None


def _publish_command(stream: str, data: dict[str, Any], caller: Caller) -> dict[str, Any]:
    if not data["initial"]["refused"]:
        for q in questions(ledger.read(stream)).values():
            if q.end or q.asked.data["kind"] != "publish":
                continue
            proposal = q.asked.data["publication"]
            if same_publish(proposal, data):
                return decide(q.asked.stream, q.asked.id, "publish", "", q.asked.data["digest"], caller, command=data)
            if (proposal["repo"], proposal["head"]) == (data["repo"], data["head"]):
                raise Conflict(f"Answer the open publication question {q.asked.id} first.")
    return decide(stream, "", "publish", "", terms_digest(data), caller, command=data)


def publish(data: dict[str, Any], caller: Caller | None, session: str | None = None) -> dict[str, Any]:
    """The board lock covers admission and execution, including a concurrent dispatcher turn."""
    from ..config.config import in_worker_context, resolve_publish_policy
    from ..repos import Publication

    if caller and (caller.worker is not False or in_worker_context()):
        raise PermissionError("Workers cannot authorize publication.")
    initial = data["initial"]
    stream = data["workstream"] or data.get("verified_stream") or f"repo:{data['slug']}"  # where the change belongs, also unnamed
    try:
        ledger.events.check_stream(stream)
    except ValueError:
        stream = "factory"
    if (not initial["refused"] or initial.get("check") == "missing_branch") and (prior := _resume(data)) is not None:
        return prior
    if caller and command_owner(caller):
        return _publish_command(stream, data, caller)
    if not initial["refused"] and (caller or data["agent"]):
        policy = resolve_publish_policy(repo_slug=data["slug"])
        if data["agent"] and policy != data["consent"]["publish_policy"]:
            return dict(initial, refused=True, check="publish_policy", error="Publication policy changed.")
        data.update(agent=True, consent={"publish_policy": policy, "approval": "none"})
        if policy == "ask":
            data["workstream"] = data["workstream"] or data.get("verified_stream")
            if not data["workstream"]:
                raise ValueError("Give the Workstream whose verified change should be published.")
            proposal = Publication(New("action.requested", "orchestrator", data), [])
            if proposal.look() not in ("push", "create"):
                return dict(proposal.result, refused=True, waiting_for_owner=False)
            return ask(data["workstream"], "publish", data, session)
    action = New("action.requested", "system" if caller else "orchestrator", data)
    request = ledger.append(stream, lambda _: _requests(action))[0]
    return initial if initial["refused"] else actions.claimed(request)


def confirmation(stream: str, question: str, option: str, note: str, digest: str) -> Terms:
    return Terms(question, 1, digest, option, {"stream": stream, "note": note}, "cli")


def _check_terms(q: Question | None, data: dict[str, Any], digest: str, question: str, option: str) -> None:
    if q:
        if terms_digest(bound_terms(data)) != digest or data["digest"] != digest or data["kind"] not in _KINDS:
            raise Conflict("The question changed since it was shown. Review it again.")
    elif data["kind"] in command_questions.KINDS and not question and digest == terms_digest(data):
        return
    elif question or option != "publish" or data["kind"] != option or digest != terms_digest(data):
        raise Conflict("The command changed.")


def command_owner(caller: Caller) -> bool:
    return caller_verdict(caller, host.support()).allowed if caller.surface == "cli" else confirmed_desktop(caller)


def _owner(caller: Caller, command: dict[str, Any] | None, typed: str | None, stream: str, question: str,
           option: str, note: str, digest: str) -> bool:
    if command is not None:
        return command_owner(caller)
    if caller.surface == "cli":
        return caller_verdict(caller, host.support()).allowed and typed_prefix_verdict(
            typed, confirmation(stream, question, option, note, digest)).allowed
    return confirmed_desktop(caller)


def _ended(q: Question) -> str:
    if q.end and q.end.type == "decision.made":
        return f"Already answered: {q.option(q.end.data['option'])['label']}. A different answer or note is not recorded."
    return "This question was withdrawn. Nothing was recorded."


def _prepare_answer(stream: str, question: str, digest: str, option: str, note: str) -> tuple[list[Event], dict[str, Any] | None]:
    """Do live checks before the transaction. Inside it, compare the stream or return a standing receipt."""
    if not question:
        return [], None
    snapshot = ledger.read(stream)
    q = _get(snapshot, question)
    if q.end:
        return snapshot, None
    _check_terms(q, q.asked.data, digest, question, option)
    chosen = q.checked_option(option, note)
    try:
        check_note(stream, note, exact=q.asked.data["kind"] in ("plan", "design"))
    except ValueError as exc:
        raise NoteNeeded(str(exc)) from None
    try:
        return snapshot, _KINDS[q.asked.data["kind"]][1](q, chosen, snapshot)
    except (StateUnknown, Conflict):
        # A concurrent answer may itself have changed the plan. Only an answer is replayed: a withdrawal, which this check
        # may just have written, keeps its own reason.
        end = _get(ledger.read(stream), question).end
        if not end or end.type != "decision.made":
            raise
        return snapshot, None


def _requests(action: New) -> list[New]:
    request = action.data
    if request["kind"] == "plan" and "facts" in request:
        return [New("decision.asked", "system", request)]
    if request["kind"] == "tell_session" and not request["session"]:
        return []
    writes = [action]
    if request.get("initial", {}).get("refused"):
        writes.append(New("action.settled", "system", {"outcome": "refused", "result": request["initial"]}, cause=ledger.PREVIOUS))
    return writes


def _receipt(written: list[Event], previous: list[Event], stream: str, command: dict[str, Any] | None,
             result: dict[str, Any], *, desktop: bool) -> dict[str, Any]:
    if command and command["kind"] == "publish":
        if not written:
            raise Conflict("The publication has already been authorized. Check its status.")
        return dict(command["initial"]) if command["initial"]["refused"] else actions.claimed(written[1])
    for effect in written[1:]:
        if effect.type == "action.requested":
            actions.after_commit(effect, desktop=desktop)
    if result and command:
        return result
    return {"decision_id": (written or previous)[0].id, "workstream": stream, "replayed": not written}


# Only the host adapters can attest a direct command, never fields in an answer.
class _Authorized:
    pass


def record_command(stream: str, kind: str, actor: str, facts: dict[str, Any], *, note: str = "",
                   identity: str | None = None, key: str | None = None) -> dict[str, Any]:
    """A direct command under the board or registry lock. No question and no deferred effect."""
    if kind not in ("pause", "resume", "done", "policy"):
        raise ValueError("Unknown command.")
    data = {**facts, "kind": kind}
    digest = terms_digest(data)
    if actor == "owner":
        return decide(stream, "", kind, note, digest, _Authorized(), command=data, identity=identity, key=key)
    if kind not in ("pause", "done") or actor == "worker":
        raise PermissionError("Only the owner can make this decision.")
    event = New("observation.recorded", actor, {**data, "note": note, "digest": digest}, key=key, identity=identity)
    return {"decision_id": ledger.append(stream, lambda _: [event])[0].id}


def decide(stream: str, question: str, option: str, note: str, digest: str, caller: Caller | _Authorized,
           *, typed: str | None = None, command: dict[str, Any] | None = None,
           identity: str | None = None, key: str | None = None) -> dict[str, Any]:
    if not isinstance(caller, _Authorized) and not _owner(caller, command, typed, stream, question, option, note, digest):
        raise PermissionError("Only the owner can confirm this answer.")
    if not is_utf8_text(note) or len(note) > 4000 or "\0" in note:
        raise ValueError("A note can have at most 4000 characters and no NUL.")
    result: dict[str, Any] = {}
    previous: list[Event] = []

    def answer(events: list[Event]) -> list[New]:
        q = _get(events, question) if question else None
        data = q.asked.data if q else command
        assert data is not None
        made = {"kind": data["kind"], "option": option, "note": stored_text(note, "owner"), "digest": digest}
        decision = New("decision.made", "owner", made, cause=question or None, identity=identity, key=key)
        if isinstance(caller, _Authorized):
            made.update(data)
            return [decision]
        _check_terms(q, data, digest, question, option)
        if q and q.end:
            if q.end.type != "decision.made" or any(q.end.data.get(k) != v for k, v in made.items()):
                raise Conflict(_ended(q))
            previous.append(q.end)
            return []
        if q:
            _require_answerable(stream, events == snapshot and prepared is not None)
        request = prepared if q else data
        assert request is not None and caller is not None
        if data["kind"] in command_questions.KINDS:
            effects = command_questions.record(events, q, made, request, caller, command, result)
            if effects is None:
                return []
        else:
            effects = _requests(New("action.requested", "system", request, cause=ledger.PREVIOUS))
            effects.extend(review_follow_up(data, option))
        return [decision, *effects]

    with review_lock(bool(question) and _get(ledger.read(stream), question).asked.data["kind"] == "review_rejected"):
        snapshot, prepared = _prepare_answer(stream, question, digest, option, note) if question else ([], None)
        written = ledger.append(stream, answer)
    return _receipt(written, previous, stream, command, result, desktop=isinstance(caller, Caller) and caller.surface == "desktop")
