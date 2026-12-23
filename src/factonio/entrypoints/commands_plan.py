"""`hermes factonio plan`: read a Workstream's exact Define result, decide on it, and set whether Builds wait for that.

``status`` and ``policy`` without ``--set`` are read-only anywhere, workers included, and never carry document text.
``review`` and ``policy --set`` are owner-only: a worker, an agent terminal, automation or a caller without an
interactive terminal is refused before the target is looked up. A choice or a setting is recorded only after the owner
types the shown prefix of the digest that binds those exact terms. Under ``--json`` stdout carries only the result.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional, TextIO

from ..foundation.vocabulary import PLAN_APPROVAL_POLICIES, PLAN_CHOICES
from ..verification.decision_host import INTENT_PREFIX_CHARS, Terms, caller_verdict, intent_digest
from .commands_common import emit_error_and_exit, emit_json

if TYPE_CHECKING:  # the domain loads on first use, never at registration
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
    p.add_argument("--set", dest="set_policy", choices=PLAN_APPROVAL_POLICIES, default=None,
                   help="Make Build wait for plan approval (ask) or not (auto), after a typed confirmation (policy).")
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
        emit_error_and_exit("The plan could not be shown completely.", as_json)


def _confirmed(terms: Terms, effect: str, submit: Callable[[str], Any], check: str, display: TextIO,
               as_json: bool) -> Any:
    """``submit(typed)`` after showing ``effect`` and asking for the prefix bound to ``terms``. An interrupt before
    submitting changes nothing; one after it points to ``check``."""
    prefix = intent_digest(terms)[:INTENT_PREFIX_CHARS]
    _show(f"\nChoice: {terms.choice}\nEffect: {effect}\nType {prefix} to confirm exactly this (anything else cancels): ",
          display, as_json)
    try:
        typed = input()
    except (EOFError, KeyboardInterrupt):
        emit_error_and_exit("Cancelled; nothing was recorded.", as_json)
    try:
        return submit(typed)
    except KeyboardInterrupt:
        emit_error_and_exit(f"Interrupted after submitting; it may have been recorded. Check with `{check}`.", as_json)


def _decide(shown: Plan, choice: str, owner: tuple[Any, Any], display: TextIO, as_json: bool) -> tuple[Plan, str]:
    """``(plan now, decision id)`` of the owner's choice; one that already stands is returned without asking."""
    from ..orchestrator.plan_choice import record_plan_choice
    from ..verification.plan_review import CHOICE_EFFECTS, choice_terms, choice_verdict, render_review, standing_choice

    verdict, standing = choice_verdict(shown, choice), standing_choice(shown)
    if verdict.code == "standing" and standing is not None:
        return shown, standing.row_id
    if not verdict.allowed:
        emit_error_and_exit(verdict.reason, as_json)
    _show(render_review(shown, choice), display, as_json)
    caller, support = owner
    now: tuple[Plan, str] = _confirmed(
        choice_terms(shown, choice), CHOICE_EFFECTS[choice],
        lambda typed: record_plan_choice(shown, choice, typed=typed, caller=caller, support=support),
        f"hermes factonio plan status {shown.target.repository} {shown.target.workstream}", display, as_json)
    return now


def _emit(result: dict[str, Any], as_json: bool, text: Optional[str]) -> None:
    if as_json:
        emit_json({"ok": True, **result})
    elif text is not None:
        print(text)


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
    from ..verification.plan_review import plan_status, render_review

    plan = current_plan(args.repo, args.workstream)
    if plan.version is None:
        emit_error_and_exit(f"This plan is not ready for review. {plan_status(plan)['next_step']}", as_json)
    if args.choice is None:
        _show(render_review(plan), display, as_json)
        _emit(plan_status(plan), as_json, None)
        return
    plan, decision_id = _decide(plan, args.choice, owner, display, as_json)
    result = plan_status(plan)
    _emit({**result, "decision_id": decision_id}, as_json, f"Decision {decision_id}: {_status_text(result)}")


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
