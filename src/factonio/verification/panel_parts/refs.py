"""Stdlib-only Change references (`owner/repo#N`, PR / MR URLs, JSON card fields) and the Unit Retry / closure
key helpers built on them."""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Mapping, Optional


# A Change target keeps its complete repository path (`owner/repo` or a GitLab `group/subgroup/.../repo`); a
# `path#N` / `path!N` reference starts a token, so it never matches the tail of a longer path. It is only searched
# before a token's first `://`, so it never matches inside a URL's path, query or fragment either.
_PR_REF_RE = re.compile(r"(?<![A-Za-z0-9_./-])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)[#!]([1-9][0-9]{0,17})(?![0-9])")
# Structured `published_pr` / `pr_url` values must be exactly one GitHub PR or GitLab MR URL (fullmatch).
_PR_URL_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/([1-9][0-9]{0,17})"),
    re.compile(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?/([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)/-/merge_requests/([1-9][0-9]{0,17})"),
)
# Free text is scanned token by token: a whitespace-delimited token, or a markdown link `[label](target)` that
# starts one. Only a token / link target that, once its outer wrappers are stripped, is exactly one PR URL counts,
# so a PR URL embedded in another URL's path or query string never does.
_TEXT_TOKEN_RE = re.compile(r"(?<!\S)[(<{\"'`*_~]*\[[^\]\n]*\]\(([^\s()]+)\)|\S+")
_TOKEN_WRAPPERS = "()<>[]{}\"'`*_~.,;:!?"
# A handoff's ``repo`` may be spelled as the forge URL of the repository.
_REPO_URL_PARTS_RE = re.compile(r"^https?://[^/]+/|(?:\.git)?/?$")
# The generated Card fields and review titles that name the Card's own Change (`identity_claims`).
_CHANGE_FIELD_RE = re.compile(r"^- (Pull Request|Change|GitHub Issue):(.*)$", re.MULTILINE)
_REVIEW_TITLE_RE = re.compile(r"\[verify:(?:code|diff|behavior|blackbox)\] (\S+)(?: \[panel:[^\]\n]*\])?")
# Necessary substrings of any `_PR_URL_RES` match and of any `_PR_REF_RE` match: text without them holds no reference.
_URL_HINTS: tuple[tuple[str, str], ...] = (("https://github.com/", "/pull/"), ("https://", "/-/merge_requests/"))
_REF_HINT_RE = re.compile(r"/[A-Za-z0-9_.-]+[#!][1-9]")


def parse_json_object_or_none(raw: Any) -> Optional[dict[str, Any]]:
    """``raw`` itself when it is a dict, the object a JSON string decodes to, else ``None`` (any other type, malformed
    JSON or a non-object value)."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def parse_json_dict(raw: Any) -> dict[str, Any]:
    """`parse_json_object_or_none`, reading ``None`` as ``{}``."""
    parsed = parse_json_object_or_none(raw)
    return {} if parsed is None else parsed


def _change_target(repo: str, number: int, url: Optional[str]) -> dict[str, Any]:
    """A numbered Change target; ``url`` only when the card carried a real forge URL (never synthesized here, so a
    non-GitHub target never gets a github.com link; shells resolve it through ``ForgeAdapter.change_url``)."""
    return {"repo": repo, "number": number, "change_id": number, "url": url}


def _change_url_target(text: str) -> Optional[dict[str, Any]]:
    for pattern in _PR_URL_RES:
        m = pattern.fullmatch(text)
        if m:
            return _change_target(m.group(1), int(m.group(2)), m.group(0))
    return None


def _repo_agrees(value: Any, repo: str) -> bool:
    """Whether a recorded repository ``value`` can be ``repo``; a bare name (a registry slug) contradicts no path."""
    path = _REPO_URL_PARTS_RE.sub("", value.strip()).lower() if isinstance(value, str) else ""
    return "/" not in path or "/" not in repo or path == repo.lower()


def _run_claim(meta: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The Change one run's structured handoff names: ``{}`` when it names none readably, ``None`` when its fields
    contradict each other. A number without a repository keeps ``repo`` empty: it identifies no Change alone."""
    urls = [found for key in ("published_pr", "pr_url") if isinstance(meta.get(key), str)
            and (found := _change_url_target(meta[key]))]
    number, repo = meta.get("pr_number"), meta.get("repo")
    if urls:
        numbered = number in (None, "") or str(number).strip().lstrip("#!") == str(urls[0]["number"])
        return agreed_change(urls) if numbered and _repo_agrees(repo, urls[0]["repo"]) else None
    count = positive_int(number)
    return {} if count is None else _change_target(str(repo or ""), count, None)


def recorded_change(runs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The Change the newest run handoff that names one records, from structured metadata only. ``None`` when that
    handoff contradicts itself, or gives only a number that no earlier complete handoff confirms."""
    number: Optional[int] = None
    for run in reversed(runs):
        claim = _run_claim(parse_json_dict(run.get("metadata")))
        if claim is None:
            return None
        if not claim:
            continue
        if number not in (None, claim["number"]):
            return None
        if claim["repo"]:
            return claim
        number = claim["number"]
    return None


def extract_pr_ref(task: dict[str, Any], runs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """`recorded_change`, else any reference in the text. A text mention is no Card's target (`identity_claims`)."""
    return recorded_change(runs) or pr_ref_from_text(task)


def agreed_change(claims: Iterable[Optional[Mapping[str, Any]]]) -> Optional[dict[str, Any]]:
    """The one Change every claim names; ``None`` without a claim, with an unreadable one or when they disagree."""
    found = list(claims)
    named = {(c["repo"].lower(), c["number"]) if c else None for c in found}
    return dict(found[0]) if len(named) == 1 and found[0] else None


def _exact_ref(text: str) -> Optional[dict[str, Any]]:
    m = _PR_REF_RE.fullmatch(text.strip().strip("`"))
    return _change_target(m.group(1), int(m.group(2)), None) if m else None


def _change_fields(task: Mapping[str, Any], phase: str) -> tuple[str, ...]:
    """The generated header fields that name the own Change of a Card in ``phase``."""
    if phase.startswith("verify-"):
        return ("Pull Request", "Change")
    if phase != "build":
        return ()
    legacy = str(task.get("title") or "").lower().startswith("[implement]") \
        or "factonio:implement" in str(task.get("skills") or "").lower()
    return ("GitHub Issue",) if legacy else ("Change",)


def identity_claims(task: Mapping[str, Any], phase: str, header: str) -> list[Optional[dict[str, Any]]]:
    """Each Change a Card's own identity fields name (``None``: an unreadable field), never one its prose mentions:
    the generated ``header`` field (`_change_fields`), else a review Card's generated title or its header lines that are
    nothing but a reference, else a Card of no phase whose whole body is one. A stack parent line names a dependency,
    so it is no claim."""
    stamped = [_exact_ref(m[2]) for m in _CHANGE_FIELD_RE.finditer(header) if m[1] in _change_fields(task, phase)]
    if stamped or phase == "build":
        return stamped
    if not phase.startswith("verify-"):
        named = _exact_ref(str(task.get("body") or ""))
        return [named] if named else []
    title = _REVIEW_TITLE_RE.fullmatch(str(task.get("title") or "").strip())
    named = _exact_ref(title[1]) if title else None
    lines = (_exact_ref(line) or _change_url_target(line.strip()) for line in header.splitlines())
    return [named] if named else [ref for ref in lines if ref]


def of_repository(target: Optional[dict[str, Any]], stamps: Iterable[str]) -> Optional[dict[str, Any]]:
    """``target`` unless a Card's trusted Repository ``stamps`` name another repository."""
    return target if target is not None and all(_repo_agrees(s, target["repo"]) for s in stamps) else None


def _may_hold_url(text: str) -> bool:
    return any(scheme in text and path in text for scheme, path in _URL_HINTS)


def pr_ref_from_text(task: dict[str, Any]) -> Optional[dict[str, Any]]:
    blob = f"{task.get('title') or ''}\n{task.get('body') or ''}\n{task.get('result') or ''}"
    if _may_hold_url(blob):
        for tok in _TEXT_TOKEN_RE.finditer(blob):
            found = _change_url_target((tok.group(1) or tok.group(0)).strip(_TOKEN_WRAPPERS))
            if found:
                return found
    if _REF_HINT_RE.search(blob) is None:
        return None
    for word in blob.split():
        m_ref = _PR_REF_RE.search(word.partition("://")[0])
        if m_ref:
            return _change_target(m_ref.group(1), int(m_ref.group(2)), None)
    return None


# --- Unit, Retry and Workstream closure (pure projections; no new tables) --------------------------


def positive_int(value: Any) -> Optional[int]:
    return value if type(value) is int and value >= 1 else None


def check_unit_retry_budget(existing_unit_entry: Optional[Mapping[str, Any]], max_retries: Optional[int]) -> tuple[bool, str]:
    """May another Build card be spawned for a Unit? ``(allowed, reason)``, fail closed.

    No prior entry (or zero executions) is the initial Build: allowed. Otherwise the new card is retry
    number ``executions``; it needs a positive-int ``max_retries`` and ``executions <= max_retries``.
    """
    if existing_unit_entry is None:
        return True, ""
    executions = existing_unit_entry.get("executions") if isinstance(existing_unit_entry, Mapping) else None
    if type(executions) is not int or executions < 0:
        return False, "Unit retry summary is malformed (executions must be a non-negative integer)."
    if executions == 0:
        return True, ""
    limit = positive_int(max_retries)
    if limit is None:
        return False, (f"Retry budget unknown: max_retries {max_retries!r} is not a positive integer "
                       f"({executions} execution(s) so far).")
    if executions > limit:
        return False, (f"Retry budget exhausted: {executions - 1} of {limit} retries used; "
                       f"another Build would be retry {executions}.")
    return True, ""


def card_status(card: Mapping[str, Any]) -> str:
    return str(card.get("status") or "").strip().lower()


def card_pr_key(card: Mapping[str, Any]) -> Optional[tuple[str, int]]:
    pr = card.get("pr")
    number = positive_int(pr.get("number")) if isinstance(pr, Mapping) else None
    if number is None:
        return None
    repo = pr.get("repo") if isinstance(pr, Mapping) else None
    return (repo.strip().lower() if isinstance(repo, str) else "", number)


def merged_keys(merged_prs: Any) -> tuple[set[tuple[str, int]], set[int]]:
    keyed: set[tuple[str, int]] = set()
    repo_less: set[int] = set()
    for m in merged_prs if isinstance(merged_prs, (list, tuple)) else []:
        number = positive_int(m.get("number")) if isinstance(m, Mapping) else None
        if number is None:
            continue
        repo = m.get("repo")
        if repo is None:
            repo_less.add(number)
        elif isinstance(repo, str) and repo.strip():
            keyed.add((repo.strip().lower(), number))
    return keyed, repo_less


def closure(closed: bool, reason: str, *, units_total: int, merged_units: int, active: int) -> dict[str, Any]:
    return {"closed": closed, "reason": reason if closed else None, "units_total": units_total,
            "merged_units": merged_units, "active_cards": active}
