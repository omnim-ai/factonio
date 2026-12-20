"""`hermes factonio decision-host`: the installation's decision support report and the owner's disposable probe.

``status`` and ``show`` are read-only anywhere. ``open`` and ``decide`` are owner-only: refused for a worker, an
agent terminal or automation (process-chain markers) and without an interactive terminal, before anything is read.
``decide`` records a choice only after the owner types the shown prefix of that choice's binding digest. Owner-only
``enroll <platform>:<user id>`` (``--revoke``) names the private messaging chat whose ``/factonio-probe`` may open a
probe, after the owner types that chat again.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any, Callable, Optional, TextIO

from ..runtime import decision_host as dh
from ..verification.decision_host import caller_verdict, typed_prefix_verdict
from .commands_common import emit_error_and_exit, emit_json

ACTIONS = ("status", "show", "open", "decide", "enroll")


def build_decision_host_parser(p: Any) -> Any:
    p.add_argument("action", choices=ACTIONS,
                   help="status | show <probe> | open [--session KEY] | decide <probe> | enroll <platform>:<user id>.")
    p.add_argument("probe_id", nargs="?", default=None,
                   help="The probe id (show, decide), or the owner's private chat as <platform>:<user id> (enroll).")
    p.add_argument("--choice", choices=dh.PROBE_CHOICES, default=None, help="The owner's choice (decide).")
    p.add_argument("--session", dest="driver_session", default=None,
                   help="Session key that receives one fixed notice after the choice (open).")
    p.add_argument("--revoke", action="store_true", help="Revoke the named owner chat instead (enroll).")
    return p


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _owner_caller(as_json: bool) -> Any:
    caller = dh.cli_caller(interactive=_interactive())
    verdict = caller_verdict(caller, dh.support())
    if not verdict.allowed:
        emit_error_and_exit(f"{verdict.reason} Nothing was recorded.", as_json)
    return caller


def _print_probe(view: dict[str, Any], out: Optional[TextIO] = None) -> None:
    out = out or sys.stdout
    print(f"Probe {view['id']} ({view['state']}): {view['question']}", file=out)
    print(f"  Effect: {view['effect']}", file=out)
    print(f"  Terms: {view['terms_digest']}  expires {view['expires_at']}  continuation: {view['continuation']}",
          file=out)
    if view["receipt"]:
        print(f"  Receipt {view['receipt']['id']}: {view['receipt']['choice']} via {view['receipt']['surface']}",
              file=out)


def _decide(args: Any, as_json: bool) -> dict[str, Any]:
    caller = _owner_caller(as_json)
    if args.probe_id is None or args.choice is None:
        emit_error_and_exit("decide needs a probe id and --choice; nothing was recorded.", as_json)
    out = sys.stderr if as_json else sys.stdout  # under --json, stdout carries only the result object
    view = dh.probe_view(args.probe_id, "cli")
    _print_probe(view, out)
    intent = next((c["intent"] for c in view["choices"] if c["id"] == args.choice), "")
    prefix = intent[: view["intent_prefix_chars"]]
    typed = ""
    if prefix:
        print(f"Type {prefix} to record '{args.choice}' on these terms (anything else cancels): ", end="", file=out,
              flush=True)
        typed = input()
    result: dict[str, Any] = dh.decide(args.probe_id, caller, choice=args.choice, version=view["version"],
                                       idempotency_key=f"cli-{uuid.uuid4().hex}",
                                       confirm=lambda terms: typed_prefix_verdict(typed, terms))
    return result


def _enroll(args: Any, as_json: bool) -> dict[str, Any]:
    caller = _owner_caller(as_json)
    out = sys.stderr if as_json else sys.stdout
    verb = "revoke" if getattr(args, "revoke", False) else "enroll"

    def confirm(chat: str) -> bool:
        print(f"Type {chat} again to {verb} it as your private owner chat (anything else cancels): ", end="", file=out,
              flush=True)
        return input().strip() == chat

    return dh.enroll_owner_chat(caller, args.probe_id, enrolled=verb == "enroll", confirm=confirm)


def _actions() -> dict[str, Callable[[Any, bool], dict[str, Any]]]:
    return {
        "status": lambda args, as_json: {"decision_support": dh.support()},
        "show": lambda args, as_json: {"request": dh.probe_view(str(args.probe_id), "cli")},
        "open": lambda args, as_json: {"request": dh.open_probe(_owner_caller(as_json),
                                                                driver_session=args.driver_session)},
        "decide": _decide,
        "enroll": _enroll,
    }


def _print(action: str, res: dict[str, Any]) -> None:
    if action == "status":
        for surface, entry in res["decision_support"].items():
            print(f"{surface:9} {entry['state']:11} {entry['reason'] or ''}")
        return
    if action == "enroll":
        print(f"{'Enrolled' if res['enrolled'] else 'Revoked'} {res['chat']} as a private owner chat.")
        return
    _print_probe(res["request"])
    if "replayed" in res:
        print("Recorded." if not res["replayed"] else "Already recorded (same receipt).")


def handle_decision_host(args: Any, as_json: bool, plugin_dir: Path) -> None:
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


def register_probe_command(ctx: Any) -> None:
    """`/factonio-probe`: open a harmless probe from the owner's enrolled private messaging chat and post its summary
    there (skipped on a host without slash commands or async conversation messages). The host's ``source`` is the
    only chat identity read; a command without one is refused."""
    register, post = getattr(ctx, "register_command", None), getattr(ctx, "apost_message", None)
    if not callable(register) or not callable(post):
        return

    async def handler(raw_args: str, session_key: str = "", source: Any = None) -> str:
        return await dh.open_from_chat(session_key=session_key, source=source, post=post)

    register("factonio-probe", handler, description="Open a harmless Factonio decision-host probe in this chat.")
