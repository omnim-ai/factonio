"""Bound the length of already projected prose without cutting through a replacement."""

from typing import Collection

from ..foundation.private_text import HIDDEN, for_reader, names_a_scenario_path
from ..foundation.vocabulary import HOLDOUT_REDACTED, WITHHELD_BARRIER, WITHHELD_SENSITIVE


def excerpt(text: str, names: Collection[str] | None, limit: int | None) -> str:
    shown: str = for_reader(text, names=names)
    return shown if limit is None else clip(shown, limit)


def references_scenario(text: str, names: Collection[str] | None) -> bool:
    return names is None or bool(names_a_scenario_path(text, names))  # asked directly: what a reader sees has more than one reason


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    end = max(0, limit)
    for marker in (HIDDEN, WITHHELD_SENSITIVE, WITHHELD_BARRIER, HOLDOUT_REDACTED):
        start = text.rfind(marker, max(0, end - len(marker) + 1), end + len(marker) - 1)
        if start >= 0 and start < end < start + len(marker):
            end = start
    return text[:end]
