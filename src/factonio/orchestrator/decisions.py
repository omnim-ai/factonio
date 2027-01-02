"""One owner question, its answer and the work the answer authorizes."""

from __future__ import annotations

import re
import subprocess
from typing import Any, Callable

from .. import ledger
from ..foundation.store_kanban import gate_state, open_board_ro, require_known_state
from ..foundation.validators import valid_session, validate_workstream_slug
from ..foundation.vocabulary import StateUnknown
from ..config.config import in_worker_context
from ..ledger import Event, New
from ..ledger.landings import PriorLand
from ..config.config.settings import private_digest
from ..foundation.private_text import for_record
from ..ledger.events import recorded
from ..ledger.questions import Conflict, NoteNeeded as NoteNeeded, Question, bound_terms, questions
from .question_terms import check_note_length as _check_note, same_review as _same_review, terms as _terms, text as _text
from ..runtime import decision_host as host
from ..verification.decision_host import Caller, Terms, caller_verdict, confirmed_desktop, terms_digest, typed_prefix_verdict
from . import actions, limit_terms, pause_owner, promise_terms, refreshed_repair
from . import command_questions, check_review, review_answer, review_follow_up, review_lock, review_terms
from .common import digest_of, facade, hidden_notice, pinned
from . import delivery_command, delivery_stream, propose_delivery, delivery_same, delivery_policy, delivery_field, related_delivery
from .publish_questions import publish_terms
from .land_questions import land_terms


def finished(stream: str) -> bool:
    """Use the board's archive rule and the same closure rule as Desktop, never a synthetic withdrawal."""
    if stream.startswith("repo:"):
        return False
    with open_board_ro(None) as conn:
        if pause_owner.archived(conn, stream):
            return True
    state, cards, _ = facade()._closure_snapshot(stream, None)
    from ..ledger.plans import governing_plan
    if not state["ok"] or (not cards and not governing_plan(ledger.read(stream)).origin):
        raise StateUnknown("Cannot establish whether this Workstream is finished.", stream)
    return bool(state["closed"])


def offered_plan_change(repository: str, stream: str, version: str) -> str | None:
    from ..verification.plan_review import PlanRefused
    from . import plan_change_effect

    try:
        plan = facade().current_plan(repository, stream)
        return plan_change_effect(plan, finished) if plan.version == version else None
    except (PlanRefused, StateUnknown):
        return None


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
    same_handoff = all(old.get(k) == facts.get(k) for k in ("card_id", "run_id", "block", "lost"))
    if q.asked.data["kind"] == "worker_question":
        same_handoff = same_handoff and old["request_id"] == facts["request_id"] and old.get("terms") == facts["terms"]
    if q.asked.data["kind"] == "merge_only":
        if old["terms"]["change"] != facts["terms"]["change"]:
            return []
        same_handoff = old == facts
        if not same_handoff and not q.end:
            return _withdraw(q, "The Change or its earlier Builds changed.")
    if q.asked.data["kind"] in ("plan", "design"):
        if old["slug"] != facts["slug"]:
            return []
        facts = old if _same_review(q.asked.data["kind"], old, facts) else facts
        same_handoff = old == facts and q.asked.data["kind"] == "design"
    if (not q.end and old == facts) or (q.end and q.end.type == "decision.made" and same_handoff):
        previous.append(q)
    elif not q.end and (old["card_id"] == facts["card_id"] or q.asked.data["kind"] in ("plan", "design")):
        return _withdraw(q, "The terms changed.")
    return []


def _reconcile(history: dict[str, Question], data: dict[str, Any], previous: list[Question], given: dict[str, Any]) -> list[New]:
    writes = []
    for q in (q for q in history.values() if q.asked.data["kind"] == data["kind"]):
        old = q.asked.data
        if "facts" in data:
            writes.extend(_repair_duplicate(q, data["facts"], previous))
            continue
        if data["kind"] not in delivery_same:
            # Withheld questions pin the original request; otherwise the stored terms are the originals.
            if not q.end and (old["original"] == private_digest(given) if "original" in old else q.terms() == _terms(given)):
                previous.append(q)
            continue
        kind = data["kind"]
        field = delivery_field[kind]
        prior, new = old[field], data[field]
        if not related_delivery(kind, prior, new):
            continue
        if delivery_same[kind](prior, new) or (kind == "land" and q.end and prior["head"] == new["head"]):
            if not q.end or q.end.data.get("option") == "not_now":
                previous.append(q)
        elif not q.end:
            if old["session"] == data["session"]:  # it hears of the new question as the answer to its own call
                writes.append(New("decision.withdrawn", "system", {"reason": f"The {field} terms changed."}, cause=q.asked.id))
            else:
                writes.extend(_withdraw(q, "Another session asked with other terms."))
    return writes


def ask(stream: str, kind: str, args: dict[str, Any], session: str | None) -> dict[str, Any]:
    """Ask once per kind and set of terms. A duplicate cannot redirect the answer."""
    prepare, _ = _KINDS[kind]
    from .delivery import recorded_offer
    publishing = kind in delivery_same
    given = args
    args = recorded_offer(args) if publishing else recorded(args)
    fields = prepare(args)
    automatic = kind in ("retry_limit", "promise_change", "plan", "design", "worker_question", "merge_only")
    if session is not None or not (automatic or publishing and args["surface"] == "cli"):
        if not isinstance(session, str) or not valid_session(session) or for_record(session) != session:
            raise ValueError("The asking session is missing or cannot receive an answer.")
    repo = args["slug"] if publishing or automatic else pause_owner.repo_slug(stream)
    if not repo:
        raise ValueError("Unknown Workstream. Ask about a Workstream that has started.")
    data = {**fields, "kind": kind, "session": session or "", "repo": repo}
    if publishing:
        data[delivery_field[kind]] = args
    if automatic:
        data["facts"] = args
    data = pinned(data, given if kind == "question" and given != args else None)  # the other kinds pin it in their facts
    previous: list[Question] = []

    def open_once(events: list[Event]) -> list[New]:
        _require_open(stream)
        writes = _reconcile(questions(events), data, previous, given)
        if not previous:
            writes.append(New("decision.asked", "orchestrator", data))
        return writes

    written = ledger.append(stream, open_once)
    question = previous[-1] if previous else Question(written[-1])
    outcome = "merged" if kind == "land" else "published"
    if question.end:
        return {"ok": False, outcome: False, **question.view()}
    directive = f'::decision{{question="{question.asked.id}"}}'
    if publishing:
        reason = "Landing needs human approval" if kind == "land" else "Publishing needs human approval"
        return {"ok": False, outcome: False, "question_id": question.asked.id, "directive": directive,
                "error": f"{reason} (show this question and wait for the owner)."}
    labels = {"question": "the question", "why": "the reason (why)", "options": "the options", "blocks": "what this blocks"}
    notice = hidden_notice(*((label, given.get(key), args.get(key)) for key, label in labels.items())) if kind == "question" else {}
    return {"ok": True, **question.view(), "directive": directive, **notice}


def _card_fields(q: Question) -> dict[str, Any]:
    data = q.asked.data
    if data["kind"] not in ("worker_question", "merge_only"):
        return {}
    fields = {"card_id": data["facts"]["card_id"]}
    if data["kind"] == "merge_only" and q.end and q.end.type == "decision.made":
        from ..ledger.merges import merge_history
        from ..verification.merge_only import admissions
        rows = merge_history([ledger.read(q.asked.stream)], repo=data["facts"]["repository"],
                             change_id=data["facts"]["terms"]["change"]["change_id"])
        fields["admitted_card_id"] = next((a.card_id for a in admissions(rows) if a.choice_id == q.end.id), None)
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
            from ..projections.worker_wait import still_asked
            if data["kind"] not in _KINDS or terms_digest(bound_terms(data)) != data["digest"] or not still_asked(q):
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


def _check_delivery(q: Question) -> dict[str, Any]:
    from ..repos import Landing, Publication

    kind = q.asked.data["kind"]
    field = delivery_field[kind]
    d = q.asked.data[field]
    if recorded(_KINDS[kind][0](d)) != q.terms() or d["workstream"] != q.asked.stream:
        raise Conflict(f"The {field} no longer matches the question.")
    try:
        (Landing if kind == "land" else Publication).recheck(d)
    except (OSError, subprocess.SubprocessError) as exc:
        raise StateUnknown(f"Cannot check this {field}: {exc}. Try again.", q.asked.stream) from exc
    except ValueError as exc:
        writes = _withdraw(q, str(exc))
        ledger.append(q.asked.stream, lambda current: writes if _get(current, q.asked.id) == q else [])
        raise Conflict(f"{field.capitalize()} withdrawn: {exc}") from exc
    return dict(d)


def _authorize_repair(q: Question, choice: dict[str, str], events: list[Event]) -> dict[str, Any]:
    return _check_repair(q, local=False)


def _review_data(data: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    return pinned(dict(data, **_KINDS[data["kind"]][0](facts), facts=facts))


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
        facts = worker_facts(q.asked.stream, data["facts"]["card_id"], data["facts"]["board_mark"])
        live = _review_data(dict(data, repo=facts["slug"]), facts) if facts else None
        reason = "The Card no longer waits for this answer."
    elif data["kind"] in ("plan", "design"):
        from . import review_facts
        old = data["facts"]
        facts = review_facts(q.asked.stream, data["kind"], old["repository"], old["unit"])
        if (facts and _same_review(data["kind"], old, facts)
                and q.terms() == dict(_KINDS[data["kind"]][0](old), why=data["why"])):
            return {"kind": data["kind"]}
        live = _review_data(data, facts) if facts and facts["card_id"] == old["card_id"] else None
        reason = "The question changed since it was shown."
    else:
        live, reason = refreshed_repair(q, local=local)
        if not local and live and live["facts"].get("submission") != data["facts"].get("submission"):
            # The next turn refreshes the question. A stale press must not queue a withdrawal notice.
            raise Conflict("The plan changed. Review the new repair question on the next turn.")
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
    if q.asked.data["kind"] in delivery_same:
        _check_delivery(q)
    elif q.asked.data["kind"] in command_questions.KINDS:
        command_questions.check(q, local=True)
    elif q.asked.data["kind"] == "review_rejected":
        check_review(q)
    elif "facts" in q.asked.data:
        _check_repair(q, local=True)


# One entry per kind: prepare the options and facts, then recheck them and name the action.
from . import check_note, current_limit, design_terms, merge_terms, plan_terms
from . import worker_facts, worker_terms


def _authorize_delivery(q: Question, choice: dict[str, str], events: list[Event]) -> dict[str, Any]:
    request = _check_delivery(q)
    if choice["id"] == "not_now":
        return _tell_session(q, choice, events)
    request["consent"] = {delivery_policy[request["kind"]]: "ask", "approval": "exact_head"}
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
          "publish": (publish_terms, _authorize_delivery), "land": (land_terms, _authorize_delivery),
          **{kind: (_terms, command_questions.authorize) for kind in command_questions.KINDS}}


def refuse_owner_decision(decision: str) -> None:
    name = decision.strip().lower().replace("-", "_")
    if any(name in (kind, f"approve_{kind}", f"hold_{kind}", f"change_{kind}", f"{kind}_decision",
                    f"request_{kind}_revision", f"{kind}_approved", f"{kind}_revision_requested") for kind in _KINDS):
        raise ValueError("Only the owner can answer this question. Use the Inbox or `hermes factonio decide`.")


def deliver(data: dict[str, Any], caller: Caller | None, session: str | None = None,
            prior_land: PriorLand | None = None) -> dict[str, Any]:
    """All delivery commands arrive under the board lock, including replay."""
    if caller and (caller.worker is not False or in_worker_context()):
        raise PermissionError("Workers cannot authorize delivery.")
    stream, kind, initial = delivery_stream(data), data["kind"], data.get("initial", {})
    if prior_land:
        return actions.resume_land(*prior_land)
    if kind == "publish" and (prior := actions.resume_publish(data)) is not None:
        return prior
    external = initial.get("already_merged")
    if not external and caller and command_owner(caller):
        question, digest = delivery_command(stream, data)
        return decide(stream, question, kind, "", digest, caller, command=data)
    if not external and not initial["refused"] and (caller or data["agent"]):
        if blocked := propose_delivery(data):
            return blocked
        if "ask" in data["consent"].values():
            return ask(data["workstream"], kind, data, session)
    action = New("action.requested", "system" if caller or external else "orchestrator", data)
    request = ledger.append(stream, lambda _: _requests(action))[0]
    return initial if initial["refused"] else actions.claimed(request)


def confirmation(stream: str, question: str, option: str, note: str, digest: str) -> Terms:
    return Terms(question, 1, digest, option, {"stream": stream, "note": private_digest(note) if note else ""}, "cli")


def _check_terms(q: Question | None, data: dict[str, Any], digest: str, question: str, option: str) -> None:
    if q:
        if terms_digest(bound_terms(data)) != digest or data["digest"] != digest or data["kind"] not in _KINDS:
            raise Conflict("The question changed since it was shown. Review it again.")
    elif data["kind"] in command_questions.KINDS and not question and digest == digest_of(data):
        return
    elif question or option not in ("publish", "land") or data["kind"] != option or digest != digest_of(data):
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


def _check_repeat(q: Question | None, made: dict[str, Any], previous: list[Event]) -> None:
    if not q or not q.end:
        return
    if q.end.type != "decision.made":
        raise Conflict("This question was withdrawn. Nothing was recorded.")
    if not ledger.events.same_note(q.end.data, made) or any(q.end.data.get(k) != made[k] for k in ("kind", "option", "digest")):
        raise Conflict(f"Already answered: {q.option(q.end.data['option'])['label']}. A different answer or note is not recorded.")
    previous.append(q.end)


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
        return snapshot, _KINDS[q.asked.data["kind"]][1](q, chosen, snapshot)
    except (StateUnknown, Conflict):
        # A concurrent answer may itself have changed the plan. Only an answer is replayed: a withdrawal, which this check
        # may just have written, keeps its own reason.
        end = _get(ledger.read(stream), question).end
        if not end or end.type != "decision.made":
            raise
        return snapshot, None


def _answer_effects(data: dict[str, Any], option: str, request: dict[str, Any]) -> list[New]:
    from ..ledger.events import Cause
    from ..verification.retry_assessment import decision_effect

    if data["kind"] == "retry_limit" and decision_effect(data["facts"]["mode"], option) == "amendment":
        request = dict(request, requests_plan=True, unit=data["facts"]["unit"],
                       reason="approach" if option == "different_approach" else "spec_conflict")
    effects = _requests(New("action.requested", "system", request, cause=ledger.PREVIOUS))
    effects.extend(review_follow_up(data, option))
    if data["kind"] == "plan" and option == "approve_plan":
        effects.append(New("plan.adopted", "owner", {"version": data["facts"]["version"]}, cause=Cause.DECISION))
    return effects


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
    if command and command["kind"] in ("publish", "land"):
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
    def __init__(self, facts: Callable[[list[Event]], dict[str, Any]] | None) -> None:
        self.facts = facts


def record_command(stream: str, kind: str, actor: str, facts: dict[str, Any] | Callable[[list[Event]], dict[str, Any]], *, note: str = "",
                   identity: str | None = None, key: str | None = None) -> dict[str, Any]:
    """A direct command under the board or registry lock. No question and no deferred effect."""
    if kind not in ("pause", "resume", "done", "policy"):
        raise ValueError("Unknown command.")
    data = {"kind": kind} if callable(facts) else {**facts, "kind": kind}
    prepare = facts if callable(facts) else None
    if kind == "done" and not prepare and "after" not in data:
        history = ledger.read(stream)
        if not history:
            raise ledger.LedgerUnavailable("There is no recorded start for this Workstream.")
        data["after"] = history[-1].id
    digest = digest_of(data)
    if actor == "owner":
        return decide(stream, "", kind, note, digest, _Authorized(prepare), command=data, identity=identity, key=key)
    if kind not in ("pause", "done") or actor == "worker":
        raise PermissionError("Only the owner can make this decision.")
    event = New("observation.recorded", actor, {**data, "note": note, "digest": digest}, key=key, identity=identity)
    return {"decision_id": ledger.append(stream, lambda events: _checked_command(stream, events, event, prepare))[0].id}


def _checked_command(stream: str, events: list[Event], event: New,
                     prepare: Callable[[list[Event]], dict[str, Any]] | None) -> list[New]:
    """A hold cannot race a first Card on another board, even for an automatic pause."""
    if prepare:
        facts = {**prepare(events), "kind": event.data["kind"]}
        event.data.update(facts, digest=digest_of(facts))
    if event.data["kind"] == "done" and (not events or events[-1].id != event.data["after"]):
        raise ledger.LedgerUnavailable("This Workstream changed while checking Done. Please try again.")
    if event.data["kind"] in ("pause", "resume"):
        from .pause_history import check_board_claim
        check_board_claim(stream, events, event.data["board_stamp"])
    return [event]


def decide(stream: str, question: str, option: str, note: str, digest: str, caller: Caller | _Authorized,
           *, typed: str | None = None, command: dict[str, Any] | None = None,
           identity: str | None = None, key: str | None = None, cutoff: ledger.store.Cutoff | None = None) -> dict[str, Any]:
    if not isinstance(caller, _Authorized) and not _owner(caller, command, typed, stream, question, option, note, digest):
        raise PermissionError("Only the owner can confirm this answer.")
    _check_note(note)
    change = not question and command is None and option == "change_plan"
    result: dict[str, Any] = {}
    previous: list[Event] = []

    def answer(events: list[Event]) -> list[New]:
        q = _get(events, question) if question else None
        data = q.asked.data if q else {"kind": "plan"} if change else command
        assert data is not None
        made = dict(kind=data["kind"], option=option, note=shown, digest=digest, **note_mark)
        decision = New("decision.made", "owner", made, cause=question or None, identity=identity, key=key)
        if isinstance(caller, _Authorized) or cutoff is not None:
            made.update(data)
            return _checked_command(stream, events, decision, caller.facts if isinstance(caller, _Authorized) else None)
        if change:
            from . import prepare_plan_change
            prepare_plan_change(stream, events, made, previous, finished)
        else:
            _check_terms(q, data, digest, question, option)
            _check_repeat(q, made, previous)
        if previous:
            return []
        if q:
            _require_answerable(stream, events == snapshot and prepared is not None)
        request = prepared if q else data
        assert request is not None and caller is not None
        if data["kind"] in command_questions.KINDS:
            effects = command_questions.record(stream, events, q, made, request, caller, command, result)
            if effects is None:
                return []
        else:
            effects = _answer_effects(data, option, request)
        return [decision, *effects]

    from ..config.config import plan_approval_lock
    from contextlib import nullcontext

    asked = _get(ledger.read(stream), question) if question else None
    note_mark = {"note_mark": private_digest(note)} if note else {}
    exact = change or bool(asked and not asked.end and asked.asked.data["kind"] in ("plan", "design", "retry_limit"))
    shown = check_note(stream, note, exact=exact)
    if cutoff is not None:
        return cutoff.commit(answer([])[0])
    review = bool(asked and asked.asked.data["kind"] == "review_rejected")
    # Serialize retirement with admission. Delivery takes these locks itself after the commit.
    with review_lock(change or review), plan_approval_lock() if change else nullcontext():
        snapshot, prepared = _prepare_answer(stream, question, digest, option, note) if question else ([], None)
        written = ledger.append(stream, answer)
    receipt = _receipt(written, previous, stream, command, result, desktop=isinstance(caller, Caller) and caller.surface == "desktop")
    receipt.update(hidden_notice(("your note", note, shown)))
    return receipt
