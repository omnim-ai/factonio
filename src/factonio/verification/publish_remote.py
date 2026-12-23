"""Publish-remote decisions (pure), shared by the live publication and the `/v2` read models: whether the exact remote
base is ``present``, ``missing`` or ``unknown``, how long an observation counts, the public sentences, and whether a
remote Unit branch may be removed after a failed Change creation. Consent stays with `land_gate.publish_authorization`;
this is a later operational precondition. No Git, storage or clock reads; no raw command output in any sentence.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from ..foundation.validators import FULL_SHA_RE
from ..trail import PENDING_TTL_S, TERMINAL_TTL_S

PRESENT, MISSING, UNKNOWN = "present", "missing", "unknown"
# The Merge Gate refresh cadence: an observation is re-checked once older than the first, and never served past the second.
REFRESH_AFTER_MS, VALID_FOR_MS = 1000 * PENDING_TTL_S, 1000 * TERMINAL_TTL_S

# Push ownership of the Unit branch, from this push's own `--porcelain` receipt.
NEW, EXISTING, UNPROVEN = "new", "existing", "unproven"
DELETED, RETAINED, FAILED = "deleted", "retained", "failed"

# ``(badge, tone, status line)`` of a verified Unit whose Publish is unavailable.
UNAVAILABLE_WORDS: Mapping[str, tuple[str, str, str]] = {
    MISSING: ("Blocked", "warn", "Verified locally · Base branch missing"),
    UNKNOWN: ("Checking", "info", "Verified locally · Base branch not yet confirmed"),
}


# --- remote base ----------------------------------------------------------------------------------------------------


def lookup_state(returncode: int, stdout: str, ref: str) -> str:
    """The state one ``git ls-remote --exit-code <remote> <ref>`` proves: ``present`` only for exactly one row naming
    ``ref`` with a full object id, ``missing`` only for exit 2 without output; anything else is ``unknown``."""
    if returncode == 2 and not stdout.strip():
        return MISSING
    rows = [line.split("\t") for line in stdout.splitlines()]
    if returncode != 0 or any(len(row) != 2 or not FULL_SHA_RE.fullmatch(row[0]) for row in rows):
        return UNKNOWN
    return PRESENT if [name for _, name in rows].count(ref) == 1 else UNKNOWN


def observed_state(observation: Optional[Mapping[str, Any]], now_ms: int) -> str:
    """The state a stored observation (``{state, started_ms}``) still proves at ``now_ms``: expired or future-dated
    evidence, like none at all, is ``unknown``."""
    if observation is None or not 0 <= now_ms - observation["started_ms"] < VALID_FOR_MS:
        return UNKNOWN
    return str(observation["state"])


def is_due(observation: Optional[Mapping[str, Any]], now_ms: int) -> bool:
    return observation is None or not 0 <= now_ms - observation["started_ms"] < REFRESH_AFTER_MS


def missing_error(base: str, repo: str) -> str:
    return f"Base branch '{base}' does not exist on {repo}"


def check_failed_error(base: str, repo: str) -> str:
    return f"Could not check base branch '{base}' on {repo}. Nothing was pushed."


def unavailable_reason(state: str, base: Optional[str], repo: str) -> Optional[str]:
    """Why Publish is unavailable while the verified ``base`` (``None``: verification names no single one) is in
    ``state``; ``None`` only for a named base that is ``present``."""
    if base is None:
        return f"The verified base branch for {repo} has not yet been confirmed."
    if state == PRESENT:
        return None
    return missing_error(base, repo) if state == MISSING else f"Base branch '{base}' has not yet been confirmed on {repo}."


# --- cleanup after a failed creation --------------------------------------------------------------------------------


def _ref_flags(stdout: str, spec: str) -> list[str]:
    """The flag of every ``git push --porcelain`` row whose ``<from>:<to>`` field is ``spec``."""
    rows = (line.split("\t") for line in stdout.splitlines())
    return [row[0] for row in rows if len(row) == 3 and row[1] == spec]


def push_ownership(stdout: str, sha: str, branch: str) -> str:
    """Whether this push created ``branch``: ``new`` only for one unambiguous new-ref row of exactly ``sha``."""
    flags = _ref_flags(stdout, f"{sha}:refs/heads/{branch}")
    if len(flags) != 1:
        return UNPROVEN
    return {"*": NEW, "=": EXISTING, " ": EXISTING}.get(flags[0], UNPROVEN)


def deletion_confirmed(returncode: int, stdout: str, branch: str) -> bool:
    return returncode == 0 and _ref_flags(stdout, f":refs/heads/{branch}") == ["-"]


_CHANGE_REFERENCE_RE = re.compile(r"/pull/\d+|/merge_requests/\d+|(?<!\w)!\d+")
_AMBIGUOUS_RE = re.compile(
    r"time[d -]*out|deadline|cancell?ed|\beof\b|connect|network|broken pipe|reset by|\btls\b|handshake|dial tcp|"
    r"no such host|gateway|unavailable|internal server|something went wrong|try again|(?:http |: )(?:5\d\d|408)\b",
    re.IGNORECASE)
_REJECTED_RE = re.compile(
    r"(?:http |: )4\d\d\b|graphql:|already exists|no commits between|validation failed|unprocessable|forbidden|"
    r"unauthorized|permission|denied|not (?:found|accessible|allowed|authorized|logged)|must be|could not resolve to|"
    r"auth login|authenticat|invalid|rejected|does not exist|unknown (?:flag|command)|required|"
    r"no such file or directory", re.IGNORECASE)


def creation_refused(output: str) -> bool:
    """Whether a failed create command's ``output`` shows the forge refused it (or that the command never ran), so no
    Change can exist: a recognized refusal without any sign of a lost response or of an existing Change. Everything else stays uncertain."""
    return bool(_REJECTED_RE.search(output)) and not _AMBIGUOUS_RE.search(output) \
        and not _CHANGE_REFERENCE_RE.search(output)


def retained_reason(ownership: str, creation_certain: bool) -> Optional[str]:
    """Why the pushed branch must stay, else ``None``: it may be removed only when this push created it and no Change
    can exist."""
    if not creation_certain:
        return "a Change may exist for it"
    if ownership == EXISTING:
        return "it existed before this attempt"
    return None if ownership == NEW else "this push could not be shown to have created it"


def create_failed_error(*, tool: str, repo: str, base: str, remote: str, branch: str, creation_certain: bool,
                        rollback: Mapping[str, str]) -> str:
    """The whole explanation of a pushed branch without a Change: the failure, then the branch's actual disposition."""
    ref = f"{remote}/{branch}"
    cause = f"Pushed {ref}, but could not create a Change against '{base}' on {repo}. {tool} failed." \
        if creation_certain else \
        f"Pushed {ref}, but creation of a Change against '{base}' on {repo} could not be confirmed."
    done = {DELETED: "was deleted", RETAINED: "was retained", FAILED: "could not be confirmed as deleted"}
    tail = "" if rollback["status"] == DELETED else f" Inspect {ref}."
    return f"{cause} The remote branch {ref} {done[rollback['status']]}: {rollback['reason']}.{tail}"
