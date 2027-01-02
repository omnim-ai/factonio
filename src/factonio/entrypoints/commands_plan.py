"""`hermes factonio plan`: read a Workstream's exact Define result, decide on it, and set whether Designs and
Builds wait for that.

``status`` and ``policy`` without ``--set`` are read-only anywhere, workers included, and never carry document text.
``review``, ``change`` and ``policy --set`` are owner-only: a worker, an agent terminal, automation or a caller without an
interactive terminal is refused before the target is looked up. A choice or a setting is recorded only after the owner
types the shown prefix of the digest that binds those exact terms. A request for changes is recorded, then delivered as
one new Define Card; repeating it only finishes a delivery that failed. Under ``--json`` stdout carries only the result.

"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, Optional, TextIO

from ..foundation.vocabulary import PLAN_APPROVAL_POLICIES
from ..verification.decision_host import INTENT_PREFIX_CHARS, Terms, intent_digest
from .commands_common import emit_error_and_exit, emit_json

ACTIONS = ("review", "status", "change", "policy")


def build_plan_parser(p: Any) -> Any:
    p.add_argument("action", choices=ACTIONS,
                   help="review: read the exact plan and its question | change: send the plan in force back to Define "
                        "(owner, interactive terminal) | status: its state (read-only) | policy: whether Design and Build wait for approval.")
    p.add_argument("repo", help="Registered Repository (owner/repo or slug).")
    p.add_argument("workstream", nargs="?", default=None, help="Workstream id (review, status, change).")
    p.add_argument("--note", help="What Define should change (required for change).")
    p.add_argument("--set", dest="set_policy", choices=PLAN_APPROVAL_POLICIES, default=None,
                   help="Make Design and Build wait for plan approval (ask) or not (auto), after a typed confirmation (policy).")
    return p


def _require_owner(what: str, as_json: bool) -> tuple[Any, Any]:
    """The owner's ``(caller, support)`` facts; anyone else is refused here."""
    from ..runtime import decision_host as dh
    from .commands_decision_host import owner_caller

    return owner_caller(as_json, what=what), dh.support()


def _show(text: str, display: TextIO, as_json: bool) -> None:
    """Write the whole text; a character the terminal cannot encode shows as its escape, never as an error."""
    encoding = getattr(display, "encoding", None) or "utf-8"
    try:
        display.write(text.encode(encoding, "backslashreplace").decode(encoding))
        display.flush()
    except OSError:
        emit_error_and_exit("It could not be shown completely.", as_json)


def _confirmed(terms: Terms, effect: str, submit: Callable[[str], Any], check: str, display: TextIO,
               as_json: bool, *, why: str | None = None) -> Any:
    """``submit(typed)`` after showing any feedback, ``effect`` and the prefix bound to ``terms`` it asks for. An
    interrupt before submitting changes nothing; one after it points to ``check``."""
    prefix = intent_digest(terms)[:INTENT_PREFIX_CHARS]
    feedback = "" if why is None else "Feedback:\n" + "".join(f"| {line}\n" for line in why.split("\n"))
    _show(f"\nChoice: {terms.choice}\n{feedback}Effect: {effect}\n"
          f"Type {prefix} to confirm exactly this (anything else cancels): ", display, as_json)
    try:
        typed = input()
    except (EOFError, KeyboardInterrupt):
        emit_error_and_exit("Cancelled; nothing was recorded.", as_json)
    try:
        return submit(typed)
    except KeyboardInterrupt:
        emit_error_and_exit(f"Interrupted after submitting; it may have been recorded. Check with `{check}`.", as_json)


def handle_ledger(args: Any, as_json: bool, plugin_dir: Path) -> None:
    from .. import ledger
    from ..config.config import in_worker_context
    from ..ledger.cutoff import backup_file
    from ..verification.decision_host import typed_prefix_verdict

    if in_worker_context() is not False:
        emit_error_and_exit("Ledger backup and restore are owner-only. Run outside a worker.", as_json)
    if (args.file is not None) != (args.action == "restore"):
        emit_error_and_exit("Give a file only with ledger restore. Backup takes no file.", as_json)
    if args.action == "backup":
        backup = ledger.back_up()
        _emit({"backup": str(backup)}, as_json, f"Ledger backup: {backup}")
        return

    display = sys.stderr if as_json else sys.stdout
    if args.action in ("switch", "switch-back"):
        from ..orchestrator.cutoff import checked, preview, describe
        from ..orchestrator.decisions import confirmation, decide
        from ..verification.decision_host import terms_digest

        caller, _ = _require_owner("Switching the ledger", as_json)
        switch_terms = preview(args.action)
        fields = ("factory", "", args.action, "", terms_digest(switch_terms))
        intent = confirmation(*fields)

        def switch(typed: str) -> dict[str, Any]:
            if not typed_prefix_verdict(typed, intent).allowed:
                emit_error_and_exit("Only the owner can confirm with the exact code shown. Nothing changed.", as_json)
            with checked(args.action, switch_terms) as state:
                return decide(*fields, caller, typed=typed, command=switch_terms, cutoff=state, identity=switch_terms.get("destination"))

        result = _confirmed(intent, describe(switch_terms), switch, "hermes factonio doctor", display, as_json)
        _emit(result, as_json, "\n".join(f"{name.title()}: {value}" for name, value in result.items()))
        return
    _require_owner("Restoring the ledger", as_json)
    path = backup_file(args.file)
    shown = ledger.preview_restore(path)
    terms = Terms("ledger", 1, shown.digest, "restore", {"file": str(path), "lost": shown.lost, "at": shown.at}, "cli")
    loss = ("The current ledger cannot be read. The events that will be lost cannot be counted."
            if shown.lost is None else f"This removes {shown.lost} events from the current ledger.")
    effect = f"Restore {str(path)!r} from {shown.at}. {loss} Session messages may be repeated."

    def submit(typed: str) -> Path:
        verdict = typed_prefix_verdict(typed, terms)
        if not verdict.allowed:
            emit_error_and_exit(verdict.reason, as_json)
        try:
            return ledger.restore(path, expected=shown)
        except ledger.LedgerUnavailable as exc:
            raise ledger.LedgerUnavailable(f"{exc} Check the ledger and backup, then review the restore again.") from exc

    saved = _confirmed(terms, effect, submit, "hermes factonio doctor", display, as_json)
    kept = str(saved) if shown.present else None
    _emit({"restored": str(path), "replaced": kept, "lost": shown.lost}, as_json,
          "Ledger restored." + (f" Previous ledger kept at {kept}" if kept else ""))


def _render_question(row: dict[str, Any]) -> str:
    why = "\n".join(repr(line) for line in row["why"].split("\n"))
    lines = [f"{row['workstream']} · {row['question_id']}", f"Question: {row['question']!r}", f"Why: {why}"]
    if row["blocks"]:
        lines.append(f"Blocked: {row['blocks']!r}")
    for item in row["options"]:
        recommended = " (recommended)" if item["id"] == row["recommended"] else ""
        note = " (needs --note)" if item.get("needs_note") else ""
        lines.append(f"  {item['id']}{recommended}: {item['label']!r} — {item['consequence']!r}{note}")
    return "\n".join(lines) + "\n"


def handle_questions(args: Any, as_json: bool, plugin_dir: Path) -> None:
    from ..ledger.questions import all_questions
    from ..orchestrator.decisions import finished
    from ..projections.worker_wait import still_asked

    open_questions = [q for q in all_questions() if not q.end]
    waiting = {stream for stream in {q.asked.stream for q in open_questions} if not finished(stream)}
    rows = [q.view() for q in open_questions if q.asked.stream in waiting and still_asked(q)]
    if as_json:
        emit_json({"ok": True, "questions": rows})
    else:
        _show("\n".join(map(_render_question, rows)) or "No open questions.\n", sys.stdout, as_json)


def _present_answer(q: Any, args: Any, display: TextIO, as_json: bool) -> tuple[str, str | None]:
    from ..orchestrator import check_note, current_plan
    from ..verification.plan_review import CHOICE_NOTES, render_review

    chosen = q.checked_option(args.option, args.note)
    kind = q.asked.data["kind"]
    try:
        shown = check_note(q.asked.stream, args.note, exact=kind in ("plan", "design", "retry_limit"))
    except ValueError as exc:
        emit_error_and_exit(f"{exc} Nothing was recorded.", as_json)
    if kind == "plan" and not q.end:
        plan = current_plan(q.asked.data["facts"]["repository"], q.asked.stream)
        if plan.version != q.asked.data["facts"]["version"]:
            emit_error_and_exit("The plan changed. Review it again. Nothing was recorded.", as_json)
        _show(render_review(plan, chosen["label"]), display, as_json)
    _show(_render_question(q.view()), display, as_json)
    if kind in ("plan", "design"):
        return str(chosen["consequence"]) + CHOICE_NOTES.get(args.option, ""), shown
    if kind == "worker_question":
        return f"Send {chosen['label']!r} with note {shown!r} and resume only this Card.", None
    return f"Record {chosen['label']!r} with note {shown!r} and tell the session that asked.", None


def handle_decide(args: Any, as_json: bool, plugin_dir: Path) -> None:
    from ..ledger.questions import all_questions
    from ..orchestrator.decisions import confirmation, decide, finished

    display = sys.stderr if as_json else sys.stdout
    caller, _ = _require_owner("Answering a question", as_json)
    q = next((q for q in all_questions() if q.asked.id == args.question), None)
    if q is None:
        emit_error_and_exit("Unknown question. Check `hermes factonio questions`.", as_json)
    if not q.end and finished(q.asked.stream):
        emit_error_and_exit("This Workstream is finished. No answer is needed.", as_json)
    from .. import ledger
    from ..foundation.vocabulary import StateUnknown
    from ..verification.plan_review import PlanUnavailable
    try:
        fields = (q.asked.stream, q.asked.id, args.option, args.note, q.asked.data["digest"])
        effect, why = _present_answer(q, args, display, as_json)
        result = _confirmed(confirmation(*fields), effect, lambda typed: decide(*fields, caller, typed=typed),
                            "hermes factonio questions", display, as_json, why=why)
    except ledger.LedgerUnavailable:
        emit_error_and_exit("Your answer could not be confirmed as recorded. Check `hermes factonio questions` or plan status.", as_json)
    except PermissionError:
        emit_error_and_exit("The answer could not be confirmed. The code does not match or this is not an owner terminal. "
                            "Nothing was recorded.", as_json)
    except (StateUnknown, OSError, PlanUnavailable):
        emit_error_and_exit("The question could not be checked. This attempt recorded nothing.", as_json)
    except ValueError as exc:
        emit_error_and_exit(exc, as_json)
    text = None
    if q.asked.data["kind"] == "plan":
        text = _plan_receipt(result, q.asked.data["facts"], args.option)
    elif not as_json:
        from ..orchestrator.actions import receipt
        delivery = receipt(q.asked.stream, result["decision_id"], result["replayed"])
        text = f"{delivery['message']} Decision: {result['decision_id']}"
    _emit(result, as_json, text)


def _plan_receipt(result: dict[str, Any], facts: dict[str, Any], option: str) -> str:
    """The answer, its delivery and a fresh status are three separate facts."""
    from .. import ledger, orchestrator
    from ..foundation.vocabulary import StateUnknown
    from ..verification.plan_review import PlanRefused, plan_status

    stream, repo, decision = result["workstream"], facts["repository"], result["decision_id"]
    result.update(recorded=True, refreshed=False)
    text = f"Decision {decision} recorded."
    if option == "change_plan":
        try:
            events = ledger.read(stream)
            requests = {e.id for e in events if e.cause == decision and e.type == "action.requested" and e.data["kind"] == "plan"}
            card = next((e.data["result"]["card_id"] for e in events if e.cause in requests
                         and e.type == "action.settled" and e.data["outcome"] == "done"), None)
        except (StateUnknown, KeyboardInterrupt):
            card = None
        if card:
            result["revision_card_id"] = card
            text += f" Define Card {card} delivers your request."
        else:
            text += " Delivery to Define has not been confirmed."
            result["delivery"] = "unconfirmed"
    try:
        result.update(plan_status(orchestrator.current_plan(repo, stream)), refreshed=True)
        if result.get("delivery") == "unconfirmed":
            from ..foundation.store_kanban import gate_state, open_board_ro
            with open_board_ro() as conn:
                if gate_state(conn, stream):
                    result["next_step"] = f"Delivery waits during the pause. Resume with `hermes factonio resume {stream}`."
    except (KeyboardInterrupt, PlanRefused, ValueError, StateUnknown, OSError):
        result["next_step"] = f"Status could not be refreshed. Check `hermes factonio plan status {repo} {stream}`."
    return f"{text}\n{result['next_step']}"


def _emit(result: dict[str, Any], as_json: bool, text: Optional[str]) -> None:
    if as_json:
        emit_json({"ok": True, **result})
    elif text is not None:
        print(text)
        if result.get("message"):
            print(result["message"])


def _change(args: Any, as_json: bool, display: TextIO) -> None:
    from ..foundation.vocabulary import StateUnknown
    from ..orchestrator import check_plan_note, current_plan, plan_change_effect
    from ..orchestrator.decisions import confirmation, decide, finished
    from ..verification.plan_review import render_review

    caller, _ = _require_owner("Changing a plan", as_json)
    stream, note = args.workstream, args.note or ""
    try:
        plan = current_plan(args.repo, stream)
        effect = plan_change_effect(plan, finished)
        if not effect or not plan.version:
            from ..verification.plan_review import build_refusal
            emit_error_and_exit(build_refusal(plan) or "This plan cannot be changed here. Check `hermes factonio plan status`.", as_json)
        why = check_plan_note(stream, note)
        _show(render_review(plan, "Change plan"), display, as_json)
        fields = (stream, "", "change_plan", note, plan.version)
        result = _confirmed(confirmation(*fields), effect, lambda typed: decide(*fields, caller, typed=typed),
                            f"hermes factonio plan status {args.repo} {stream}", display, as_json, why=why)
    except PermissionError:
        emit_error_and_exit("The code does not match or this is not an owner terminal. Nothing was recorded.", as_json)
    except (StateUnknown, OSError):
        emit_error_and_exit("The request could not be confirmed as recorded. Check plan status before trying again.", as_json)
    except ValueError as exc:
        emit_error_and_exit(exc, as_json)
    _emit(result, as_json, _plan_receipt(result, {"repository": plan.target.repository}, "change_plan"))


def _status(args: Any, as_json: bool, display: TextIO) -> None:
    from .. import ledger
    from ..ledger.questions import questions
    from ..orchestrator import current_plan
    from ..verification.plan_review import plan_status, render_review

    review = args.action == "review"
    if review:
        _require_owner("Reading a plan", as_json)
        plan = current_plan(args.repo, args.workstream)
    else:
        from ..orchestrator.plan_review import recorded_plan
        plan = recorded_plan(args.repo, args.workstream)
    result = plan_status(plan)
    if review:
        if not plan.version:
            emit_error_and_exit(result["next_step"], as_json)
        _show(render_review(plan), display, as_json)
    for q in questions(ledger.read(args.workstream)).values():
        if not q.end and q.asked.data["kind"] == "plan":
            facts = q.asked.data["facts"]
            if (facts["version"], facts["period"]) == (plan.version, plan.checkpoint.period):
                result["question"] = q.view()
                if review or not as_json:
                    _show(_render_question(q.view()), display, as_json)
    _emit(result, as_json, None if review else f"{result['state']}\n{result['next_step']}")


def _policy(args: Any, as_json: bool, display: TextIO) -> None:
    from ..repos.plan_policy import plan_policy, read_plan_setting, set_plan_policy
    from ..verification.plan_review import POLICY_EFFECTS, PlanRefused, policy_terms

    stored = ""
    if args.set_policy is not None:
        caller, support = _require_owner("Changing plan approval", as_json)
        name, shown = read_plan_setting(args.repo)
        if shown.policy != args.set_policy or (shown.policy == "ask" and shown.period is None):
            _show(f"Repository: {name}\nPlan approval now: {shown.policy}\n", display, as_json)
            _confirmed(policy_terms(name, shown.policy, shown.period, args.set_policy), POLICY_EFFECTS[args.set_policy],
                       lambda typed: set_plan_policy(args.repo, args.set_policy, shown=shown, typed=typed,
                                                     caller=caller, support=support),
                       f"hermes factonio plan policy {name}", display, as_json)
            stored = f"Plan approval was set to {args.set_policy}. "
    try:
        result = plan_policy(args.repo)
    except PlanRefused as exc:
        raise PlanRefused(f"{stored}{exc}") from None
    _emit(dict(result), as_json,
          f"Plan approval: {result['plan_approval']}\nDesign approval: {result['design_approval']}")


def _misused(args: Any) -> Optional[str]:
    if args.note is not None and args.action != "change":
        return "--note belongs to change."
    if args.action == "policy":
        return "policy takes a Repository and optionally --set." if args.workstream else None
    if args.set_policy is not None:
        return "--set belongs to policy."
    return "Name the Workstream." if args.workstream is None else None


def _refuse_misuse(args: Any, as_json: bool) -> None:
    problem = _misused(args)
    if problem:
        emit_error_and_exit(f"{problem} Nothing was recorded.", as_json)


def handle_plan(args: Any, as_json: bool, plugin_dir: Path) -> None:
    display = sys.stderr if as_json else sys.stdout
    _refuse_misuse(args, as_json)
    from ..verification.plan_review import PlanRefused

    try:
        {"review": _status, "status": _status, "policy": _policy, "change": _change}[args.action](args, as_json, display)
    except PlanRefused as exc:
        emit_error_and_exit(exc, as_json)
