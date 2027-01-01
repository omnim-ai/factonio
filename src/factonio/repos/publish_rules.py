"""Publish-remote decisions (pure), shared by the live publication and the `/v2` read models: whether the exact remote
base is ``present``, ``missing`` or ``unknown``, how long an observation counts, and the public sentences, the reason a
Change could not be opened included. Consent stays with `land_gate.publish_authorization`; this is a later operational
precondition. No Git, storage or clock reads; no raw command output in any sentence.
"""

from __future__ import annotations

import re
import subprocess
from typing import Any, Mapping, Optional

from ..foundation.validators import MISSING, PRESENT, UNKNOWN, lookup_state as lookup_state
from ..foundation.vocabulary import contains_holdout_reference
from ..trail import PENDING_TTL_S, TERMINAL_TTL_S

LOCAL_ONLY = "local_only"  # never observed: the Repository has no remote to publish to
# The Merge Gate refresh cadence: an observation is re-checked once older than the first, and never served past the second.
REFRESH_AFTER_MS, VALID_FOR_MS = 1000 * PENDING_TTL_S, 1000 * TERMINAL_TTL_S

# ``(badge, tone, status line)`` of a verified Unit whose Publish is unavailable.
UNAVAILABLE_WORDS: Mapping[str, tuple[str, str, str]] = {
    MISSING: ("Blocked", "warn", "Verified locally · Base branch missing"),
    UNKNOWN: ("Checking", "info", "Verified locally · Base branch not yet confirmed"),
    LOCAL_ONLY: ("Held", "muted", "Verified locally · Local-only Repository"),
}


# --- remote base ----------------------------------------------------------------------------------------------------


def observed_state(observation: Optional[Mapping[str, Any]], now_ms: int) -> str:
    """The state a stored observation (``{state, started_ms}``) still proves at ``now_ms``: expired or future-dated
    evidence, like none at all, is ``unknown``."""
    if observation is None or not 0 <= now_ms - observation["started_ms"] < VALID_FOR_MS:
        return UNKNOWN
    return str(observation["state"])


def is_due(observation: Optional[Mapping[str, Any]], now_ms: int) -> bool:
    return observation is None or not 0 <= now_ms - observation["started_ms"] < REFRESH_AFTER_MS


def _name(value: str, instead: str) -> str:
    """``value``, or ``instead`` when the public scrubber would redact it and the whole sentence around it."""
    return instead if contains_holdout_reference(value) else value


def missing_error(base: str, repo: str) -> str:
    named = _name(f"Base branch '{base}'", "The base branch")
    return f"{named} does not exist on {_name(repo, 'the Repository')}"


def base_missing_error(base: str, repo: str) -> str:
    return f"{missing_error(base, repo)}. Nothing was pushed."


def check_failed_error(base: str, repo: str) -> str:
    """Also true after a crash, when an earlier push may have arrived."""
    named = _name(f"base branch '{base}'", "the base branch")
    return f"Could not check {named} on {_name(repo, 'the Repository')}, so nothing was sent this time."


def unavailable_reason(state: str, base: Optional[str], repo: str) -> Optional[str]:
    """Why Publish is unavailable while the verified ``base`` (``None``: verification names no single one) is in
    ``state``; ``None`` only for a named base that is ``present``."""
    if state == LOCAL_ONLY:
        return f"{_name(repo, 'This')} is a local-only Repository: it has no remote to publish to."
    where = _name(repo, "the Repository")
    if base is None:
        return f"The verified base branch for {where} has not yet been confirmed."
    if state == PRESENT:
        return None
    if state == MISSING:
        return missing_error(base, repo)
    named = _name(f"Base branch '{base}'", "The base branch")
    return f"{named} has not yet been confirmed on {where}."


# --- failed creation ------------------------------------------------------------------------------------------------

_CHECK_FIRST = " It is not confirmed whether the {change} was opened: check {forge} before trying again."
_NOT_OPENED = "The {change} was not opened because "
_COULD_NOT = "{forge} could not open the {change} because "
# Why opening a Change failed: a code -> its public sentence.
CREATE_CAUSES: Mapping[str, str] = {
    "timeout": "{forge} timed out before confirming whether the {change} was opened. Check {forge} before trying again.",
    "interrupted": "{tool} was stopped before it reported a result." + _CHECK_FIRST,
    "unreachable": "{tool} could not complete its connection to {forge}." + _CHECK_FIRST,
    "server_error": "{forge} answered with an error (HTTP {status})." + _CHECK_FIRST,
    "incomplete": "{forge} reported an error while returning the {change}." + _CHECK_FIRST,
    "unreadable": "{tool} returned a response that could not be read." + _CHECK_FIRST,
    "unknown": "{tool} failed (exit {status}) without a recognized reason." + _CHECK_FIRST,
    "not_installed": _NOT_OPENED + "{tool} is not installed.",
    "not_started": _NOT_OPENED + "{tool} could not be started.",
    "not_prepared": _NOT_OPENED + "its request could not be prepared.",
    "signed_out": _COULD_NOT + "{tool} is not signed in.",
    "rate_limited": _COULD_NOT + "its rate limit was reached. Try again later.",
    "existing": "A {change} from {branch} to {base} already exists on {repo}.",
    "missing_ref": _COULD_NOT + "it did not find both {base} and {branch} on {repo}.",
    "no_commits": _COULD_NOT + "there are no commits between {base} and {branch}.",
    "denied": "{forge} denied permission to open a {change} on {repo}.",
    "not_found": _COULD_NOT + "it did not find {repo}, or this account cannot see it.",
    "rejected": "{forge} rejected the {change} (HTTP {status}).",
    "no_drafts": _COULD_NOT + "{repo} does not support drafts.",
    "too_long": _COULD_NOT + "its title or description is too long.",
}
# The causes that prove that no Change was opened. After any other the request may have arrived, or may still.
NOT_OPENED = frozenset({
    "not_installed", "not_started", "not_prepared", "signed_out", "rate_limited", "existing", "missing_ref", "no_commits",
    "denied", "not_found", "rejected", "no_drafts", "too_long",
})
Cause = tuple[str, Optional[int]]  # a `CREATE_CAUSES` code and its HTTP status or exit code


def push_refused(code: int, output: str) -> bool:
    """A per-ref rejection or an access failure, not a connection lost during delivery."""
    status = re.search(r"^\s*! .*\[(?:remote )?rejected\](.*)$", output, re.MULTILINE)
    if status:
        return not re.search("stale info|already exists", status[1], re.I)
    return (code > 0 and not re.search(r"timed out|connection |hung up|disconnect|broken pipe|\beof\b|remote failure|failed to report", output, re.I)
            and bool(re.search(r"authentication failed|permission denied|repository not found|returned error: 4(?!08)\d\d", output, re.I)))

_GH_SIGNED_OUT = 4  # `gh help exit-codes`
_SPAWN_FAILED = 128  # `git_cli.run_command` with ``capture_errors``: its own error text, which may repeat the command
_HTTP_STATUS_RE = re.compile(r"(?:\bHTTP|\S:) ([45]\d\d)\b")
_STATUS_CAUSES = {401: "signed_out", 403: "denied", 404: "not_found", 429: "rate_limited"}


def _said(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


# First match wins, answers that leave the outcome open before refusals. Every phrase holds a space or punctuation no
# branch or Repository name can, because the CLIs echo those names.
_OPEN_PHRASES = (
    (_said(r"\(createPullRequest\."), "incomplete"),  # an error below the mutation's result: the Change may exist
    (_said(r"timed out|i/o timeout|handshake timeout|net/http: timeout|deadline exceeded"), "timeout"),
    (_said(r"error connecting to|connection re(?:set|fused)|no such host|network is unreachable|unexpected EOF|: EOF"),
     "unreachable"),
    (_said(r"invalid character '|unexpected end of JSON|failed to parse"), "unreadable"),
)
_REFUSAL_PHRASES = (
    (_said(r"\brate limit"), "rate_limited"),
    (_said(r"\b(?:a|another)(?: open)? (?:pull|merge) request (?:for .{1,700}? )?already exists"), "existing"),
    (_said(r"\b(?:head|base) (?:ref must be a branch|sha can't be blank)"), "missing_ref"),
    (_said(r"\bno commits between "), "no_commits"),
    (_said(r"resource not accessible|correct permissions to execute|must be a collaborator|SAML enforcement"), "denied"),
    (_said(r"could not resolve to a repository"), "not_found"),
)


def _phrase_cause(text: str, phrases: tuple[tuple[re.Pattern[str], str], ...]) -> Optional[Cause]:
    return next(((cause, None) for pattern, cause in phrases if pattern.search(text)), None)


def failed_cause(returncode: int, output: str) -> Cause:
    """Why a ``gh`` / ``glab`` create command that exited non-zero with ``output`` opened no confirmed Change. The output
    only selects a sentence; what it does not clearly say stays ``unknown``."""
    text = " ".join(output.split())  # `glab` wraps its lines
    if returncode < 0:
        return "interrupted", None
    if returncode == _GH_SIGNED_OUT:
        return "signed_out", None
    if returncode == _SPAWN_FAILED:
        if re.search(r" timed out after [\d.]+ seconds$", text):
            return "timeout", None
        if text.startswith("[Errno "):
            return "not_installed" if text.startswith("[Errno 2]") else "not_started", None
    statuses = [int(s) for s in _HTTP_STATUS_RE.findall(text)]
    broken = next((s for s in statuses if s >= 500 or s == 408), None)
    if broken is not None:
        return "server_error", broken
    said = _phrase_cause(text, _OPEN_PHRASES) or _phrase_cause(text, _REFUSAL_PHRASES)
    if said is not None:
        return said
    return (_STATUS_CAUSES.get(statuses[0], "rejected"), statuses[0]) if statuses else ("unknown", returncode)


def merge_failure(code: int, reply: str) -> str:
    """A lost reply or an error below the mutation cannot tell us whether the merge ran."""
    cause, _ = failed_cause(code, reply)
    if not reply.strip() or code < 0 or cause in ("timeout", "unreachable", "server_error", "incomplete", "unreadable"):
        return "uncertain"
    reply = re.sub(r"""[\w./-]*#\d+|"[^"\n]*"|'[^'\n]*'|`[^`\n]*`""", "", reply)  # a repository, a PR or a check says nothing about the network by its name
    if re.search(r"\(mergePullRequest\.|\b(?:timeout|timed out|network|connection|dns|tls|eof|broken pipe|disconnect\w*|"
                 r"dial tcp|no route to host|could not resolve host|temporary failure|server error|something went wrong|bad gateway|service unavailable|"
                 r"status(?: code)?:? *(?:408|5\d\d))\b", reply, re.I):
        return "uncertain"
    if re.search(r"\b(?:rate[ -]?limit\w*|too many requests|429)\b", reply, re.I):
        return "rate_limited"
    return cause


def github_failure(returncode: int, stderr: str, stdout: str) -> Cause:
    if returncode == 1 and not stdout.strip():
        prefix = r"(?:pull request create failed: )?(?:GraphQL: )?"
        if re.fullmatch(prefix + r"Draft pull requests are not supported in this repository\. \(createPullRequest\)", stderr.strip()):
            return "no_drafts", None
        if re.fullmatch(prefix + r"(?:Title|Body) is too long \(maximum is \d+ characters\) \(createPullRequest\)", stderr.strip()):
            return "too_long", None
    return failed_cause(returncode, f"{stderr}\n{stdout}".strip())


def raised_cause(exc: BaseException) -> Cause:
    """`failed_cause` of a create call that raised ``exc`` instead of returning a result."""
    if isinstance(exc.__cause__, subprocess.CalledProcessError):
        failed = exc.__cause__
        return failed_cause(failed.returncode, f"{failed.stderr or ''}\n{failed.stdout or ''}".strip())
    if isinstance(exc, subprocess.TimeoutExpired):
        return "timeout", None
    if isinstance(exc, OSError):
        return "not_installed" if isinstance(exc, FileNotFoundError) else "not_started", None
    # Any other ``ValueError`` is a request refused before it was sent.
    return "not_prepared" if isinstance(exc, ValueError) and not isinstance(exc, UnicodeDecodeError) else "unreadable", None


def create_failed_error(cause: Cause, *, github: bool, repo: str, base: str, remote: str, branch: str) -> str:
    """The whole explanation of a pushed branch without a Change: the branch that stays, then ``cause``. A name the public
    scrubber would redact is described instead, so the explanation around it survives."""
    forge, tool, change = ("GitHub", "gh", "pull request") if github else ("GitLab", "glab", "merge request")
    code, status = cause
    why = CREATE_CAUSES[code].format(
        forge=forge, tool=tool, change=change, status=status, repo=_name(repo, "the Repository"),
        base=_name(base, "the base branch"), branch=_name(branch, "the pushed branch"))
    return f"Kept {_name(f'{remote}/{branch}', 'the pushed branch')}. {why}"
