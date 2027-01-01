"""`hermes factonio decision-host`: the installation's decision support report and the owner's disposable probe.

``status`` and ``show`` are read-only anywhere. ``open`` and ``decide`` are owner-only: refused for a worker, an
agent terminal or automation (process-chain markers) and without an interactive terminal, before anything is read.
``decide`` records a choice only after the owner types the shown prefix of that choice's binding digest.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any, Callable, NoReturn, Optional, TextIO

from ..verification.decision_host import PROBE_CHOICES, caller_verdict, typed_prefix_verdict
from .commands_common import emit_error_and_exit, emit_json

ACTIONS = ("status", "show", "open", "decide")


def build_decision_host_parser(p: Any) -> Any:
    p.add_argument("action", choices=ACTIONS, help="status | show <probe> | open [--session KEY | --desktop] | decide <probe>.")
    p.add_argument("probe_id", nargs="?", default=None, help="The probe id (show, decide).")
    p.add_argument("--choice", choices=PROBE_CHOICES, default=None, help="The owner's choice (decide).")
    p.add_argument("--session", dest="driver_session", default=None,
                   help="Session key that receives one fixed notice after the choice (open).")
    p.add_argument("--desktop", dest="desktop_test", action="store_true",
                   help="Open a harmless test that only Hermes Desktop can answer; takes no session (open).")
    return p


def _interactive(as_json: bool) -> bool:
    return sys.stdin.isatty() and (sys.stderr if as_json else sys.stdout).isatty()


def cli_caller(as_json: bool) -> Any:
    from ..runtime import decision_host as dh

    return dh.cli_caller(interactive=_interactive(as_json))


def _owner_caller(as_json: bool, *, anyone: bool = False, what: str = "This command") -> Any:
    """The owner at their own terminal, else an exit. ``anyone``: the command is not only the owner's, so say who calls."""
    from ..runtime import decision_host as dh

    from ..foundation.vocabulary import StateUnknown

    caller = cli_caller(as_json)
    try:
        verdict = caller_verdict(caller, dh.support())
    except (OSError, StateUnknown):
        if anyone:
            return "worker" if caller.worker else "system"
        emit_error_and_exit("Cannot check owner access. Please try again.", as_json)
    if not verdict.allowed:
        if anyone:
            return "worker" if caller.worker else "orchestrator" if caller.automation else "system"
        emit_error_and_exit(f"{what} is owner-only. {verdict.reason} Nothing was recorded.", as_json)
    return "owner" if anyone else caller


owner_caller = _owner_caller


def _print_probe(view: dict[str, Any], out: Optional[TextIO] = None) -> None:
    out = out or sys.stdout
    print(f"Probe {view['id']} ({view['state']}): {view['question']}", file=out)
    print(f"  Effect: {view['effect']}", file=out)
    print(f"  Terms: {view['terms_digest']}  expires {view['expires_at']}  continuation: {view['continuation']}",
          file=out)
    if view.get("reserved") and not view["receipt"]:
        print("  Attempt: reserved, no choice recorded. This test is read-only.", file=out)
    if view["receipt"]:
        print(f"  Receipt {view['receipt']['id']}: {view['receipt']['choice']} via {view['receipt']['surface']}",
              file=out)


def _already_decided(view: dict[str, Any], as_json: bool) -> NoReturn:
    """A decided probe accepts no further choice: report the standing receipt, never prompt or submit."""
    receipt = view["receipt"]
    message = (f"This probe already has an owner choice: {receipt['choice']} (receipt {receipt['id']}) via "
               f"{receipt['surface']} at {receipt['recorded_at']}. Nothing new was recorded.")
    if not as_json:
        emit_error_and_exit(message, as_json)
    emit_json({"ok": False, "error": message, "request": view, "receipt": receipt})
    sys.exit(1)


def _decide(args: Any, as_json: bool) -> dict[str, Any]:
    from ..runtime import decision_host as dh

    caller = _owner_caller(as_json)
    if args.probe_id is None or args.choice is None:
        emit_error_and_exit("decide needs a probe id and --choice; nothing was recorded.", as_json)
    out = sys.stderr if as_json else sys.stdout  # under --json, stdout carries only the result object
    view = dh.probe_view(args.probe_id, "cli")
    _print_probe(view, out)
    if view["receipt"] is not None:
        _already_decided(view, as_json)
    intent = next((c["intent"] for c in view["choices"] if c["id"] == args.choice), "")
    prefix = intent[: view["intent_prefix_chars"]]
    typed = ""
    if prefix:
        print(f"Type {prefix} to record '{args.choice}' on these terms (anything else cancels): ", end="", file=out,
              flush=True)
        typed = input()
    try:
        result: dict[str, Any] = dh.decide(args.probe_id, caller, choice=args.choice, version=view["version"],
                                           idempotency_key=f"cli-{uuid.uuid4().hex}",
                                           confirm=lambda terms: typed_prefix_verdict(typed, terms))
    except KeyboardInterrupt:  # past the prompt the choice may already be committed
        emit_error_and_exit(f"Interrupted after submitting; the choice may have been recorded. Check it with "
                            f"`hermes factonio decision-host show {args.probe_id}`.", as_json)
    return result


def _open(args: Any, as_json: bool) -> dict[str, Any]:
    from ..runtime import decision_host as dh

    caller = _owner_caller(as_json)
    try:
        return {"request": dh.open_probe(caller, driver_session=args.driver_session,
                                         desktop_test=getattr(args, "desktop_test", False))}
    except KeyboardInterrupt:  # the probe row may already be appended
        emit_error_and_exit("Interrupted while opening; a probe may have been created (unused, it expires in 30 "
                            "minutes).", as_json)


def _actions() -> dict[str, Callable[[Any, bool], dict[str, Any]]]:
    from ..runtime import decision_host as dh

    return {
        "status": lambda args, as_json: {"decision_support": dh.support()},
        "show": lambda args, as_json: {"request": dh.probe_view(str(args.probe_id), "cli")},
        "open": _open,
        "decide": _decide,
    }


def _print(action: str, res: dict[str, Any]) -> None:
    if action == "status":
        for surface, entry in res["decision_support"].items():
            print(f"{surface:9} {entry['state']:11} {entry['reason'] or ''}")
        return
    _print_probe(res["request"])
    if action == "open" and res["request"].get("desktop_test"):
        print(f"  Review it in Hermes Desktop: Settings > Plugins > Factonio > Desktop test, test ID {res['request']['id']}")
    elif action == "open":
        print(f"  Review it in the Dashboard: in the tab `hermes dashboard` signed in, open "
              f"/factonio?probe={res['request']['id']}")
    if "replayed" in res:
        print("Recorded." if not res["replayed"] else "Already recorded (same receipt).")


def handle_decision_host(args: Any, as_json: bool, plugin_dir: Path) -> None:
    from ..runtime import decision_host as dh

    if getattr(args, "desktop_test", False) and args.action != "open":
        emit_error_and_exit("--desktop applies to open only; nothing was recorded.", as_json)
    try:
        res = _actions()[args.action](args, as_json)
    except dh.DecisionRefused as exc:
        emit_error_and_exit(f"{exc.message} ({exc.code})", as_json)
    except (EOFError, KeyboardInterrupt):
        emit_error_and_exit("Cancelled; nothing was recorded.", as_json)
    if as_json:
        emit_json({"ok": True, **res})
    else:
        _print(args.action, res)

