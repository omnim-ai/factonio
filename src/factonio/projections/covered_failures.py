"""Read only the blocking findings the owner may see, not hidden Behavior Check evidence."""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..foundation.private_text import review_text
from ..foundation.vocabulary import WITHHELD_BARRIER, hidden_names
from ..verification.findings_ledger import recorded_severity
from .served import served_text

FINDING_MAX_CHARS = 280
# A recorded finding's own statement, by what recorded it; a Behavior Check serves only its symptom fields.
_BEHAVIOR_FIELDS = (("observed", "Observed"), ("expected", "Expected"))
_TEXT_FIELDS = ("issue", "message", "rule")
def _statement(item: Any, behavior: bool) -> Optional[str]:
    if not isinstance(item, Mapping):
        return item if isinstance(item, str) and not behavior else None
    if behavior:
        said = [f"{label}: {item[k].strip()}" for k, label in _BEHAVIOR_FIELDS
                if isinstance(item.get(k), str) and item[k].strip()]
        return " ".join(s if s.endswith((".", "!", "?")) else f"{s}." for s in said) or None
    return next((item[k] for k in _TEXT_FIELDS if isinstance(item.get(k), str) and item[k].strip()), None)


def finding_texts(items: Any, roots: Sequence[str], *, behavior: bool = False) -> list[str]:
    """Each blocking finding (`recorded_severity`) as one scrubbed line; one that states nothing readable or is withheld
    is left out."""
    out = []
    for item in items if isinstance(items, (list, tuple)) else ():
        if recorded_severity(item) != "blocking":
            continue
        said = _statement(item, behavior)
        safe = review_text(said, hidden_names(item, ())) if said else WITHHELD_BARRIER
        line = None if safe == WITHHELD_BARRIER else served_text(safe, FINDING_MAX_CHARS, roots)
        if line is not None:
            out.append(line)
    return out
