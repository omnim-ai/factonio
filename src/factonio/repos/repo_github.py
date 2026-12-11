"""Read-only GitHub Repository metadata and Rulesets required-checks lookups."""

from __future__ import annotations

import json
import sys
from typing import Any, Optional

from ..foundation.validators import validate_default_branch
from .git_ops import gh_api_args, gh_call_kwargs, gh_repo_arg

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


def _parse_json_object(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return {}


def _gh_json_dict(args: list[str], host: Optional[str] = None) -> Any:
    """Run a `gh` command and parse its JSON stdout; `{}` on failure or empty output."""
    proc = _facade._run_gh(gh_api_args(args, host), **gh_call_kwargs(host))
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    return _parse_json_object(proc.stdout)


def web_url(full_repo: str, host: Optional[str]) -> str:
    return f"https://{host or 'github.com'}/{full_repo}"


def _fetch_repo_metadata(full_repo: str, host: Optional[str] = None) -> tuple[str, str, Optional[bool]]:
    data = _gh_json_dict(["repo", "view", gh_repo_arg(full_repo, host), "--json", "defaultBranchRef,url,isPrivate"], host)
    branch_ref = data.get("defaultBranchRef")
    # The remote name is untrusted: validate it before any `gh api .../branches/<name>/...` call or repos.json write.
    default_branch = validate_default_branch(branch_ref["name"]) \
        if isinstance(branch_ref, dict) and branch_ref.get("name") else "main"
    repo_url = str(data["url"]) if data.get("url") else web_url(full_repo, host)
    is_private = bool(data["isPrivate"]) if "isPrivate" in data else None
    return default_branch, repo_url, is_private


def _context_names(items: Any, key: Optional[str] = None) -> list[str]:
    """Non-empty string names from a list of strings (``key is None``) or of ``{key: name}`` objects."""
    if not isinstance(items, list):
        return []
    values = items if key is None else [item.get(key) for item in items if isinstance(item, dict)]
    return [v for v in values if isinstance(v, str) and v.strip()]


def extract_required_checks(protection_payload: Any, rules_payload: Any) -> list[str]:
    """Required status-check names from legacy branch protection, then Repository Rulesets (deduped, in order).

    ``protection_payload`` is the ``.../protection/required_status_checks`` object; ``rules_payload`` is the
    ``.../rules/branches/<branch>`` list. Any other shape contributes nothing.
    """
    names: list[str] = []
    if isinstance(protection_payload, dict):
        names += _context_names(protection_payload.get("contexts"))
        names += _context_names(protection_payload.get("checks"), "context")
    if isinstance(rules_payload, list):
        for rule in rules_payload:
            if isinstance(rule, dict) and rule.get("type") == "required_status_checks":
                params = rule.get("parameters")
                if isinstance(params, dict):
                    names += _context_names(params.get("required_status_checks"), "context")
    return list(dict.fromkeys(names))


def fetch_required_checks(full_repo: str, default_branch: str, host: Optional[str] = None) -> list[str]:
    pdata = _gh_json_dict(
        ["api", f"repos/{full_repo}/branches/{default_branch}/protection/required_status_checks"], host
    )
    rdata = _gh_json_dict(["api", f"repos/{full_repo}/rules/branches/{default_branch}"], host)
    return extract_required_checks(pdata, rdata)


def inspect_github_repo(full_repo: str, host: Optional[str] = None) -> dict[str, Any]:
    """Query default branch and required status checks via `gh api` (best-effort; ``host`` = GitHub Enterprise)."""
    default_branch, repo_url, is_private = _fetch_repo_metadata(full_repo, host)
    required_checks = fetch_required_checks(full_repo, default_branch, host)
    return {
        "repo": full_repo,
        "url": repo_url,
        "is_private": is_private,
        "default_branch": default_branch,
        "required_checks": required_checks,
        "has_required_checks": bool(required_checks),
    }
