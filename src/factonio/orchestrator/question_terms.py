"""Validate the question and choices offered by an orchestrator."""

from __future__ import annotations

import re
from typing import Any

from ..foundation.vocabulary import is_utf8_text
from ..ledger import Event
from ..ledger.questions import FIELDS, Conflict, Question, questions


def get_question(events: list[Event], identity: str) -> Question:
    if not isinstance(identity, str) or not (q := questions(events).get(identity)):
        raise Conflict("This question is no longer available. Review the open questions.")
    return q


def check_note_length(note: str) -> None:
    if not is_utf8_text(note) or len(note) > 4000 or "\0" in note:
        raise ValueError("A note can have at most 4000 characters and no NUL.")


def text(value: Any, field: str) -> str:
    if not is_utf8_text(value) or not value.strip() or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value):
        raise ValueError(f"{field} needs nonempty text without control characters.")
    return str(value.strip())


# A question is about records, commits and digests. These fields only show them: the version pins the excerpt, the file
# set every name, the request or report its words, and the two digests a promise. A later filter can hide other words.
_DISPLAY = {"plan": ("excerpt",), "design": ("names",), "worker_question": ("headline", "why", "options", "recommendation"),
            "retry_limit": ("why", "recommendation"), "promise_change": ("before", "promise")}


def same_facts(kind: str, old: dict[str, Any], live: dict[str, Any]) -> bool:
    """Whether both name the same originals. The text shown to the owner never decides it."""
    dropped = {k for k in _DISPLAY.get(kind, ()) if k in old and k in live}
    if kind == "retry_limit" and "evidence" not in old:
        dropped |= {"context", "evidence"}  # the older digest covered shown text, and `review` pins the round that was decided on
    return {k: v for k, v in old.items() if k not in dropped} == {k: v for k, v in live.items() if k not in dropped}


def terms(args: dict[str, Any]) -> dict[str, Any]:
    if args.keys() - {"workstream", *FIELDS}:
        raise ValueError("Give only the Workstream and the terms of the question.")
    options = args.get("options")
    if not isinstance(options, list) or len(options) < 2:
        raise ValueError("Give at least two options.")
    offered, ids = [], set()
    for item in options:
        if not isinstance(item, dict) or item.keys() != {"id", "label", "consequence"}:
            raise ValueError("Options need an id, label and consequence.")
        option = {k: text(v, f"options: {k}") for k, v in item.items()}
        key = option["id"]
        if key != item["id"] or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", key) or key in ids:
            raise ValueError("Options need distinct, short ids made of letters, digits, dots, underscores or hyphens.")
        ids.add(key)
        offered.append(option)
    if not isinstance(args.get("recommended"), str) or args["recommended"] not in ids:
        raise ValueError("Recommended must be one of the offered option ids.")
    return {"question": text(args.get("question"), "question"), "why": text(args.get("why"), "why"),
            "options": offered, "recommended": args["recommended"],
            "blocks": text(args["blocks"], "blocks") if "blocks" in args else ""}
