"""Locate a registered checkout for local reads."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Optional


def checkout_path(entry: Mapping[str, Any]) -> Optional[Path]:
    raw = entry.get("path")
    return Path(raw).expanduser() if isinstance(raw, str) and raw.strip() else None
