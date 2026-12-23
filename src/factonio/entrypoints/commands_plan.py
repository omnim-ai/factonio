"""`hermes factonio plan`: read the current Define result of a Workstream before anything else happens to it.

``status`` is read-only anywhere, workers included, and never carries document text. ``review`` shows the whole plan and
is owner-only: a worker, an agent terminal, automation or a caller without an interactive terminal is refused before the
target is looked up. Neither records anything. Under ``--json`` stdout carries only the result object.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, TextIO

from ..verification.decision_host import caller_verdict
from .commands_common import emit_error_and_exit, emit_json

ACTIONS = ("review", "status")


def build_plan_parser(p: Any) -> Any:
    p.add_argument("action", choices=ACTIONS,
                   help="review: read the exact plan (owner, interactive terminal) | status: its readiness (read-only).")
    p.add_argument("repo", help="Registered Repository (owner/repo or slug).")
    p.add_argument("workstream", help="Workstream id.")
    return p


def _interactive(display: TextIO) -> bool:
    return sys.stdin.isatty() and display.isatty()


def _require_owner(display: TextIO, as_json: bool) -> None:
    from ..runtime import decision_host as dh

    verdict = caller_verdict(dh.cli_caller(interactive=_interactive(display)), dh.support())
    if not verdict.allowed:
        emit_error_and_exit(f"Reading a plan is owner-only. {verdict.reason}", as_json)


def _show(text: str, display: TextIO, as_json: bool) -> None:
    """Write the whole review; a character the terminal cannot encode shows as its escape, never as an error."""
    encoding = getattr(display, "encoding", None) or "utf-8"
    try:
        display.write(text.encode(encoding, "backslashreplace").decode(encoding))
        display.flush()
    except OSError:
        emit_error_and_exit("The plan could not be shown completely.", as_json)


def handle_plan(args: Any, as_json: bool, plugin_dir: Path) -> None:
    display = sys.stderr if as_json else sys.stdout
    if args.action == "review":
        _require_owner(display, as_json)
    from ..orchestrator import current_plan
    from ..verification.plan_review import PlanRefused, plan_status, render_review

    try:
        plan = current_plan(args.repo, args.workstream)
        command = f"hermes factonio plan review {plan.target.repository} {plan.target.workstream}"
        result = plan_status(plan, command)
        if args.action == "review":
            if result["version"] is None:
                emit_error_and_exit(f"This plan is not ready for review. {result['next_step']}", as_json)
            _show(render_review(plan), display, as_json)
    except PlanRefused as exc:
        emit_error_and_exit(exc, as_json)
    if as_json:
        emit_json({"ok": True, **result})
    elif args.action == "status":
        print(f"{result['state']}  version: {result['version'] or 'none'}\n{result['next_step']}")
