"""Publish-remote decisions (pure), shared by the live publication and the `/v2` read models: whether the exact remote
base is ``present``, ``missing`` or ``unknown``, how long an observation counts, the public sentences, and whether a
remote Unit branch may be removed after a failed Change creation. Consent stays with `land_gate.publish_authorization`;
this is a later operational precondition. No Git, storage or clock reads; no raw command output in any sentence.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Optional

from ..foundation.validators import FULL_SHA_RE
from ..trail import PENDING_TTL_S, TERMINAL_TTL_S

PRESENT, MISSING, UNKNOWN = "present", "missing", "unknown"
LOCAL_ONLY = "local_only"  # never observed: the Repository has no remote to publish to
# The Merge Gate refresh cadence: an observation is re-checked once older than the first, and never served past the second.
REFRESH_AFTER_MS, VALID_FOR_MS = 1000 * PENDING_TTL_S, 1000 * TERMINAL_TTL_S

# Push ownership of the Unit branch, from this push's own `--porcelain` receipt.
NEW, EXISTING, UNPROVEN = "new", "existing", "unproven"
DELETED, RETAINED, FAILED = "deleted", "retained", "failed"
_UNCONFIRMED = "a Change may exist for it"

# ``(badge, tone, status line)`` of a verified Unit whose Publish is unavailable.
UNAVAILABLE_WORDS: Mapping[str, tuple[str, str, str]] = {
    MISSING: ("Blocked", "warn", "Verified locally · Base branch missing"),
    UNKNOWN: ("Checking", "info", "Verified locally · Base branch not yet confirmed"),
    LOCAL_ONLY: ("Held", "muted", "Verified locally · Local-only Repository"),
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
    if state == LOCAL_ONLY:
        return f"{repo} is a local-only Repository: it has no remote to publish to."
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


_EXISTING_CHANGE_RE = re.compile(r"already\s+exists|/pull/\d+|/merge_requests/\d+|(?<!\w)!\d+", re.IGNORECASE)
# A failure as `gh` / `glab` report it: on its own line, after at most their own "... failed: " prefixes. Nothing they echo
# (a progress line, a branch, a title) starts a line this way.
_FAILURE = r"^[^\w\n]*(?:[\w ]+: )*"
# `glab` wraps its lines, inside the request URL too.
_HTTP_STATUS_RE = re.compile(
    _FAILURE + r"(?:HTTP |[A-Z]+ https?://\S+(?:\s*\n\s*\S+){0,9}?:\s+)(\d{3})\b", re.MULTILINE)
_GRAPHQL_ERROR_RE = re.compile(_FAILURE + r"GraphQL: .*$", re.MULTILINE)
# Refused on the mutation itself, or on a lookup `gh` makes before it: once `gh` has sent the mutation, it reports every
# error as "pull request create failed: ".
_NOT_CREATED_RE = re.compile(
    r"\(createPullRequest\)$|^(?:error checking for existing pull request: )?GraphQL: .*\(repository(?:\.[\w.]+)?\)$")
_NOT_STARTED_RE = re.compile(_FAILURE + r"\[Errno (?:2|13)\] ", re.MULTILINE)  # `run_command`: no such command, or not executable
_COMPARED_RE = re.compile(r"\bbetween \S+ and \S+")  # "No commits between <base> and <head>"
_AMBIGUOUS_RE = re.compile(
    r"time[d -]*out|deadline|cancell?ed|connection|network|gateway|unavailable|internal|something went wrong|try again|"
    r"createPullRequest\.",  # an error below the mutation's own result: the Change itself was created
    re.IGNORECASE)


def creation_refused(returncode: int, output: str, names: Iterable[str]) -> bool:
    """Whether a failed create command proves that no Change can exist: the forge answered with an HTTP 4xx (but 408) or
    a GraphQL error on ``createPullRequest`` itself or on a lookup before it, or the command never started. Everything
    else is uncertain: a signal, a lost or unreadable answer, any sign of an existing Change. ``names`` (Repository,
    base, branch) may be echoed and decide nothing; only a name with a ``/`` is dropped, which no sign of uncertainty
    contains."""
    if returncode < 0:
        return False
    for name in names:
        if "/" in name:
            output = re.sub(rf"(?<![\w./-]){re.escape(name)}(?![\w/-])", "", output)
    if _EXISTING_CHANGE_RE.search(output):
        return False
    statuses, errors = _HTTP_STATUS_RE.findall(output), [e.rstrip() for e in _GRAPHQL_ERROR_RE.findall(output)]
    if any(s[0] != "4" or s == "408" for s in statuses) \
            or any(not _NOT_CREATED_RE.search(e) or _AMBIGUOUS_RE.search(_COMPARED_RE.sub("", e)) for e in errors):
        return False
    return bool(statuses or errors or _NOT_STARTED_RE.search(output))


def retained_reason(ownership: str, creation_certain: bool) -> Optional[str]:
    """Why the pushed branch must stay, else ``None``: it may be removed only when this push created it and no Change
    can exist."""
    if not creation_certain:
        return _UNCONFIRMED
    if ownership == EXISTING:
        return "it existed before this attempt"
    return None if ownership == NEW else "this push could not be shown to have created it"


def may_have_change(result: Any, evidence: Mapping[str, Any]) -> bool:
    """Whether a recorded ``publish_change`` attempt opened a Change or could not rule one out."""
    gate, rollback = evidence.get("gate"), evidence.get("rollback")
    return result == "published" or (isinstance(gate, Mapping) and bool(gate.get("created"))) \
        or (isinstance(rollback, Mapping) and rollback.get("reason") == _UNCONFIRMED)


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
