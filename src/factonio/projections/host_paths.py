"""Host-path redaction of the text an owner reviews, one policy for the `/v2/repos*` and `/v2/policy` views and the
`harness approve` text: the locations to mask (Hermes homes, registered checkouts) and the masking itself (pure)."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Optional

from ..config import config
from ..foundation.vocabulary import is_host_path_value

REDACTED_PATH = "<path>"
_TOKEN_RE = re.compile(r"\S+")
# A `file:` URI, or any URI whose path starts at a home / host directory (`vocabulary` misses ``file:///home/...``).
_URI_HOST_PATH_RE = re.compile(
    r"(?:^|[^\w+.-])(?:file:/|[A-Za-z][\w+.-]*:/*(?:/(?:home|Users|root|tmp|var|private|opt|mnt|srv|Volumes)/|~/))",
    re.IGNORECASE,
)


def redact_host_paths(text: str, aliases: Iterable[str] = ()) -> str:
    """``text`` with every alias (a Hermes home or checkout location) and every whitespace token that
    `vocabulary.is_host_path_value` flags or that embeds a host-path URI (``file:///home/u``) replaced by
    `REDACTED_PATH`."""
    for alias in sorted({a.rstrip("/") for a in aliases if isinstance(a, str)}, key=len, reverse=True):
        if len(alias) > 1:
            text = text.replace(alias, REDACTED_PATH)
    return _TOKEN_RE.sub(lambda m: REDACTED_PATH if _is_host_path_token(m.group(0)) else m.group(0), text)


def _is_host_path_token(token: str) -> bool:
    return is_host_path_value(token) or _URI_HOST_PATH_RE.search(token) is not None


def public_tree(value: Any, aliases: Iterable[str]) -> Any:
    """``value`` with `redact_host_paths` applied to every string at any depth (keys and shape preserved), except
    `actions` descriptors, whose ``/v2/...`` endpoints are built from a validated slug (`actions.py`)."""
    if isinstance(value, str):
        return redact_host_paths(value, aliases)
    if isinstance(value, Mapping):
        return {k: v if k == "actions" else public_tree(v, aliases) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [public_tree(v, aliases) for v in value]
    return value


def checkout_path(entry: Mapping[str, Any]) -> Optional[Path]:
    raw = entry.get("path")
    return Path(raw).expanduser() if isinstance(raw, str) and raw.strip() else None


def home_aliases() -> tuple[str, ...]:
    return tuple(str(p) for p in {config.get_hermes_home_path(), config.get_root_hermes_home_path()})


def entry_aliases(entry: Mapping[str, Any]) -> tuple[str, ...]:
    root = checkout_path(entry)
    return (*home_aliases(), *((str(root), os.path.realpath(root)) if root is not None else ()))


def registry_aliases(registry: Mapping[str, Mapping[str, Any]]) -> set[str]:
    return {*home_aliases(), *(a for entry in registry.values() for a in entry_aliases(entry))}
