"""`hermes factonio plan`: read a Workstream's exact Define result, decide on it, and set whether Designs and
Builds wait for that.

``status`` and ``policy`` without ``--set`` are read-only anywhere, workers included, and never carry document text.
``review`` and ``policy --set`` are owner-only: a worker, an agent terminal, automation or a caller without an
interactive terminal is refused before the target is looked up. A choice or a setting is recorded only after the owner
types the shown prefix of the digest that binds those exact terms. A request for changes is recorded, then delivered as
one new Define Card; repeating it only finishes a delivery that failed. Under ``--json`` stdout carries only the result.

`hermes factonio merge-only-limit` asks the owner about one more merge-only Build through the same boundary.
"""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional, TextIO

from ..foundation.vocabulary import PLAN_APPROVAL_POLICIES, PLAN_CHOICES
from ..verification.decision_host import INTENT_PREFIX_CHARS, Terms, caller_verdict, intent_digest
from .commands_common import emit_error_and_exit, emit_json

if TYPE_CHECKING:  # the domain loads on first use, never at registration
    from ..orchestrator.plan_choice import Receipt
    from ..verification.plan_review import Plan

ACTIONS = ("review", "status", "policy")


def build_plan_parser(p: Any) -> Any:
    p.add_argument("action", choices=ACTIONS,
                   help="review: read the exact plan and optionally decide on it (owner, interactive terminal) | status: "
                        "its state (read-only) | policy: whether Design and Build wait for plan approval (--set: owner).")
    p.add_argument("repo", help="Registered Repository (owner/repo or slug).")
    p.add_argument("workstream", nargs="?", default=None, help="Workstream id (review, status).")
    p.add_argument("--choice", choices=PLAN_CHOICES, default=None,
                   help="Decide on the reviewed plan after a typed confirmation (review).")
    p.add_argument("--why", default=None, metavar="TEXT",
                   help="The feedback Define gets with --choice request-changes, exactly as given (review).")
    p.add_argument("--set", dest="set_policy", choices=PLAN_APPROVAL_POLICIES, default=None,
                   help="Make Design and Build wait for plan approval (ask) or not (auto), after a typed confirmation (policy).")
    return p


def _interactive(display: TextIO) -> bool:
    return sys.stdin.isatty() and display.isatty()


def _require_owner(what: str, display: TextIO, as_json: bool) -> tuple[Any, Any]:
    """The owner's ``(caller, support)`` facts; anyone else is refused here."""
    from ..runtime import decision_host as dh

    caller, support = dh.cli_caller(interactive=_interactive(display)), dh.support()
    verdict = caller_verdict(caller, support)
    if not verdict.allowed:
        emit_error_and_exit(f"{what} is owner-only. {verdict.reason}", as_json)
    return caller, support


def _show(text: str, display: TextIO, as_json: bool) -> None:
    """Write the whole text; a character the terminal cannot encode shows as its escape, never as an error."""
    encoding = getattr(display, "encoding", None) or "utf-8"
    try:
        display.write(text.encode(encoding, "backslashreplace").decode(encoding))
        display.flush()
    except OSError:
        emit_error_and_exit("It could not be shown completely.", as_json)


def _confirmed(terms: Terms, effect: str, submit: Callable[[str], Any], check: str, display: TextIO,
               as_json: bool) -> Any:
    """``submit(typed)`` after showing any feedback, ``effect`` and the prefix bound to ``terms`` it asks for. An
    interrupt before submitting changes nothing; one after it points to ``check``."""
    prefix = intent_digest(terms)[:INTENT_PREFIX_CHARS]
    why = terms.inputs.get("why")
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
    _require_owner("Restoring the ledger", display, as_json)
    path = args.file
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
    lines = [f"{row['workstream']} · {row['question_id']}", f"Question: {row['question']!r}", f"Why: {row['why']!r}"]
    if row["blocks"]:
        lines.append(f"Blocked: {row['blocks']!r}")
    for item in row["options"]:
        recommended = " (recommended)" if item["id"] == row["recommended"] else ""
        lines.append(f"  {item['id']}{recommended}: {item['label']!r} — {item['consequence']!r}")
    return "\n".join(lines) + "\n"


def handle_questions(args: Any, as_json: bool, plugin_dir: Path) -> None:
    from ..ledger.questions import all_questions
    from ..orchestrator.decisions import finished

    open_questions = [q for q in all_questions() if not q.end]
    waiting = {stream for stream in {q.asked.stream for q in open_questions} if not finished(stream)}
    rows = [q.view() for q in open_questions if q.asked.stream in waiting]
    if as_json:
        emit_json({"ok": True, "questions": rows})
    else:
        _show("\n".join(map(_render_question, rows)) or "No open questions.\n", sys.stdout, as_json)


def handle_decide(args: Any, as_json: bool, plugin_dir: Path) -> None:
    from ..ledger.questions import all_questions
    from ..orchestrator.decisions import confirmation, decide, finished

    display = sys.stderr if as_json else sys.stdout
    caller, _ = _require_owner("Answering a question", display, as_json)
    q = next((q for q in all_questions() if q.asked.id == args.question), None)
    if q is None:
        emit_error_and_exit("Unknown question. Check `hermes factonio questions`.", as_json)
    if not q.end and finished(q.asked.stream):
        emit_error_and_exit("This Workstream is finished. No answer is needed.", as_json)
    try:
        chosen = q.option(args.option)
        fields = (q.asked.stream, q.asked.id, args.option, args.note, q.asked.data["digest"])
        _show(_render_question(q.view()), display, as_json)
        effect = f"Record {chosen['label']!r} with note {args.note!r} and tell the session that asked."
        result = _confirmed(confirmation(*fields), effect, lambda typed: decide(*fields, caller, typed=typed),
                            "hermes factonio questions", display, as_json)
    except (ValueError, PermissionError) as exc:
        emit_error_and_exit(exc, as_json)
    if as_json:
        emit_json({"ok": True, **result})
    else:
        print(f"Answer recorded: {result['decision_id']}")


def _status_command(plan: Plan) -> str:
    return f"hermes factonio plan status {plan.target.repository} {plan.target.workstream}"


def _recorded(shown: Plan, receipt: Receipt, **ids: str) -> dict[str, Any]:
    """The result of a recorded choice: with the plan's status now or, when that could not be read, without any."""
    from ..verification.plan_review import plan_status

    if receipt.plan is not None:
        return {**plan_status(receipt.plan), "decision_id": receipt.decision_id, **ids}
    return {"recorded": True, "decision_id": receipt.decision_id, **ids, "refreshed": False,
            "next_step": f"The plan's status could not be refreshed. Check it with `{_status_command(shown)}`; do not "
                         "choose again to refresh it."}


def _decide(shown: Plan, choice: str, why: Optional[str], owner: tuple[Any, Any], display: TextIO,
            as_json: bool) -> Receipt:
    """The receipt of the owner's choice; one that already stands is returned without asking."""
    from ..orchestrator.plan_choice import Receipt, before_recording, record_plan_choice
    from ..orchestrator.plan_revision import original_brief
    from ..verification.plan_review import (
        CHOICE_EFFECTS, CHOICE_NOTES, choice_terms, choice_verdict, render_review, standing_choice,
    )

    verdict, standing = choice_verdict(shown, choice, why), standing_choice(shown)
    if verdict.code == "standing" and standing is not None:
        return Receipt(shown, standing.row_id)
    if not verdict.allowed:
        emit_error_and_exit(verdict.reason, as_json)
    if why is not None:
        with before_recording():
            original_brief(shown)  # a request that could never be delivered is refused before it is recorded
    _show(render_review(shown, choice), display, as_json)
    caller, support = owner
    receipt: Receipt = _confirmed(
        choice_terms(shown, choice, why), CHOICE_EFFECTS[choice] + CHOICE_NOTES.get(choice, ""),
        lambda typed: record_plan_choice(shown, choice, typed=typed, caller=caller, support=support, why=why),
        _status_command(shown), display, as_json)
    return receipt


def _request_changes(plan: Plan, why: str, owner: tuple[Any, Any], display: TextIO, as_json: bool) -> dict[str, Any]:
    """The result of the owner's request for changes: recorded once, then delivered as one Define Card."""
    from ..orchestrator.plan_choice import refreshed_plan
    from ..orchestrator.plan_revision import deliver_revision
    from ..verification.plan_review import PlanRefused, delivered_request, plan_status

    delivered = delivered_request(plan, why)
    if delivered is not None:
        return {**plan_status(plan), "decision_id": delivered.decision_id, "revision_card_id": delivered.card_id}
    _require_ready(plan, as_json)
    receipt = _decide(plan, "request-changes", why, owner, display, as_json)
    decision_id = receipt.decision_id
    unfinished = (f"Your request is recorded (decision {decision_id}); repeat the same command with the same feedback to "
                  "finish its delivery.")
    try:
        card_id = deliver_revision(plan, decision_id, caller=owner[0], support=owner[1])
    except PlanRefused as exc:
        emit_error_and_exit(exc, as_json, recorded=True, decision_id=decision_id)
    except KeyboardInterrupt:
        emit_error_and_exit(f"Interrupted. {unfinished}", as_json, recorded=True, decision_id=decision_id)
    except Exception as exc:  # a host programming error escapes, but not without the receipt
        exc.add_note(unfinished)
        raise
    return _recorded(plan, receipt._replace(plan=refreshed_plan(plan.target)), revision_card_id=card_id)


def _require_ready(plan: Plan, as_json: bool) -> None:
    from ..verification.plan_review import plan_status

    if plan.version is None:
        emit_error_and_exit(f"This plan is not ready for review. {plan_status(plan)['next_step']}", as_json)


def _emit(result: dict[str, Any], as_json: bool, text: Optional[str]) -> None:
    if as_json:
        emit_json({"ok": True, **result})
    elif text is not None:
        print(text)


def _choice_text(result: dict[str, Any]) -> str:
    card_id = result.get("revision_card_id")
    delivery = "" if card_id is None else f"Define Card {card_id} revises the plan. "
    if "state" not in result:
        return f"Decision {result['decision_id']} recorded. {delivery}{result['next_step']}"
    return f"Decision {result['decision_id']}: {delivery}{_status_text(result)}"


def _status_text(result: dict[str, Any]) -> str:
    return f"{result['state']}  version: {result['version'] or 'none'}\n{result['next_step']}"


def _status(args: Any, as_json: bool, display: TextIO) -> None:
    from ..orchestrator import current_plan
    from ..verification.plan_review import plan_status

    result = plan_status(current_plan(args.repo, args.workstream))
    _emit(result, as_json, _status_text(result))


def _review(args: Any, as_json: bool, display: TextIO) -> None:
    owner = _require_owner("Reading a plan", display, as_json)
    from ..orchestrator import current_plan
    from ..orchestrator.plan_choice import before_recording
    from ..orchestrator.plan_feedback import require_feedback
    from ..verification.plan_review import plan_status, render_review

    if args.why is not None:
        require_feedback(args.workstream, args.why)
    with before_recording() if args.choice is not None else contextlib.nullcontext():
        plan = current_plan(args.repo, args.workstream)
    if args.why is not None:
        result = _request_changes(plan, args.why, owner, display, as_json)
        _emit(result, as_json, _choice_text(result))
        return
    _require_ready(plan, as_json)
    if args.choice is None:
        _show(render_review(plan), display, as_json)
        _emit(plan_status(plan), as_json, None)
        return
    result = _recorded(plan, _decide(plan, args.choice, None, owner, display, as_json))
    _emit(result, as_json, _choice_text(result))


def _policy(args: Any, as_json: bool, display: TextIO) -> None:
    from ..repos.plan_policy import plan_policy, read_plan_setting, set_plan_policy
    from ..verification.plan_review import POLICY_EFFECTS, PlanRefused, policy_terms

    stored = ""
    if args.set_policy is not None:
        caller, support = _require_owner("Changing plan approval", display, as_json)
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
    if (args.choice == "request-changes") != (args.why is not None):
        return "--choice request-changes and --why TEXT belong together."
    if args.action == "policy":
        return "policy takes a Repository and optionally --set." if args.workstream or args.choice else None
    if args.set_policy is not None or (args.choice is not None and args.action != "review"):
        return "--choice belongs to review and --set to policy."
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
        {"review": _review, "status": _status, "policy": _policy}[args.action](args, as_json, display)
    except PlanRefused as exc:
        emit_error_and_exit(exc, as_json)


# --- merge-only Builds past their cap ----------------------------------------------------------------------------


def build_merge_only_limit_parser(p: Any) -> Any:
    p.add_argument("request_id", help="The request_id a refused merge_only Build returned.")
    p.add_argument("--choice", choices=("grant", "decline"), default=None,
                   help="Answer it once after a typed confirmation (owner, interactive terminal). Without it: read only.")
    return p


def _choose_limit(args: Any, as_json: bool, display: TextIO) -> Optional[str]:
    """The decision id of the owner's answer, ``None`` for a plain read. The owner check precedes any lookup."""
    if args.choice is None:
        return None
    caller, support = _require_owner("Deciding on a merge-only Build", display, as_json)
    from ..orchestrator import read_limit_request, record_limit_choice, recorded_choice
    from ..verification.merge_only import choice_terms, render_question

    shown, view = read_limit_request(args.request_id)
    standing = recorded_choice(args.request_id, args.choice)
    if standing is not None:
        return standing
    _show(render_question(view), display, as_json)
    decision_id: str = _confirmed(
        choice_terms(shown, args.choice), view["choices"][args.choice],
        lambda typed: record_limit_choice(shown, args.choice, typed=typed, caller=caller, support=support),
        f"hermes factonio merge-only-limit {args.request_id}", display, as_json)
    return decision_id


def handle_merge_only_limit(args: Any, as_json: bool, plugin_dir: Path) -> None:
    from ..verification.merge_only import MergeOnlyRefused, render_question

    try:
        decision_id = _choose_limit(args, as_json, sys.stderr if as_json else sys.stdout)
        from ..orchestrator import read_limit_request

        view = read_limit_request(args.request_id)[1]
    except MergeOnlyRefused as exc:
        emit_error_and_exit(exc, as_json)
    recorded = {} if decision_id is None else {"decision_id": decision_id}
    _emit({**view, **recorded}, as_json,
          render_question(view) if decision_id is None else f"Decision {decision_id}: {args.choice}")
