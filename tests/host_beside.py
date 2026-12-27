"""Two disposable plugins for the ``observers`` suite of `check_sdk_host`; the directory each is installed in names it.

``before`` and ``later`` subscribe to the examined hooks, natively, on either side of Factonio: Hermes loads plugins by
name. They note that they were called, and refuse a turn whose message asks them to.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

NAME = Path(__file__).parent.name
HOOKS = ("pre_llm_call", "post_compaction", "post_api_request")
NOTES = "trial-notes.jsonl"
VETO, BLANK = "refused by {}", "blank refusal by {}"


def called(**kwargs: Any) -> dict[str, str] | None:
    with open(Path(os.environ["HERMES_HOME"]) / NOTES, "a", encoding="utf-8") as notes:
        notes.write(json.dumps({"event": "called", "pid": os.getpid(), "parent_pid": os.getppid(), "plugin": NAME}) + "\n")
    answers = {VETO.format(NAME): f"synthetic veto by {NAME}", BLANK.format(NAME): " "}
    message = answers.get(str(kwargs.get("user_message")))
    return None if message is None else {"action": "block", "message": message}


def register(ctx: Any) -> None:
    for hook in HOOKS:
        ctx.register_hook(hook, called)
