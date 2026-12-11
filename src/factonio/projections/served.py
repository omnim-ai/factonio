"""Served free text of the `/v2` read models: one clipped, host-path / barrier-checked line (pure, zero I/O)."""

from __future__ import annotations

from typing import Any, Optional, Sequence

from ..foundation.vocabulary import HOLDOUT_REDACTED, is_host_path_value
from ..metrics.workstream_summary.core import clip_line

TITLE_MAX_CHARS = 200
TEXT_MAX_CHARS = 200


def served_text(value: Any, limit: int = TEXT_MAX_CHARS, roots: Sequence[str] = ()) -> Optional[str]:
    """One served line of free text (whitespace / controls folded, ellipsized above ``limit``), or ``None`` when it
    is not a string, blank, barrier-tainted (or already redacted), names a host path or contains one of the host
    ``roots`` (the active `HERMES_HOME`, registered checkout paths: `workstreams.host_roots`)."""
    if not isinstance(value, str) or is_host_path_value(value) or HOLDOUT_REDACTED in value \
            or any(root in value for root in roots):
        return None
    return clip_line(value, limit)
