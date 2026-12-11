"""Autonomous GitHub Issues intake: read-only triage and deterministic `verify-existing-fix` evaluation.

Issue titles, bodies, labels and comments are untrusted data. Nothing in this module executes,
evaluates, or forwards issue text as instructions: suggested commands come only from the repository's
committed `.factonio/` harness, and issue text is returned in an explicitly quarantined, truncated form.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ..config.config import get_repo
from ..foundation.ports import RepoIdentity
from ..foundation.registries import FORGE_REGISTRY
from .forge import repo_forge_id, repo_identity
from .git_ops import gh_api_args, gh_call_kwargs, is_local_only_repo, local_only_error, repo_host
from ..foundation.git_cli import run_gh
from ..trail import record_transition
from ..foundation.validators import normalize_repo
from ..foundation.vocabulary import FIX_VERDICTS as FIX_VERDICTS  # public re-export
from ..foundation.vocabulary import TRIAGE_ACTIONS as TRIAGE_ACTIONS  # public re-export
from .issue_text import (
    DEFAULT_ALLOWED_ASSOCIATIONS as DEFAULT_ALLOWED_ASSOCIATIONS, DEFAULT_DENY_LABELS as DEFAULT_DENY_LABELS,
    STOP_THE_LINE_LABELS as STOP_THE_LINE_LABELS, check_ownership_allowlist, issue_number_of as _issue_number,
    label_names as _label_names, quarantine_issue_text, same_repo, stop_the_line_labels, str_items as _str_items,
)
from .issue_dedup import (
    DEFAULT_SIMILARITY_THRESHOLD, detect_duplicates_and_linked_prs, issue_workstream as issue_workstream,
)
from .issue_env import translate_issue_environment
from .issue_repro import (
    MIN_REQUIRED_RUNS as MIN_REQUIRED_RUNS, evaluate_existing_fix_verification,
    evaluate_reproduction_runs as evaluate_reproduction_runs, validate_head_sha,
)
# Public names importable from this module before the split.
from ..foundation.git_cli import is_git_repo as is_git_repo, run_git_ro as run_git_ro
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN as KANBAN_WORKSTREAM_COLUMN, open_kanban_ro as open_kanban_ro,
    resolve_kanban_db_path as resolve_kanban_db_path, select_list as select_list,
)
from ..foundation.validators import is_full_sha as is_full_sha, make_workstream as make_workstream
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES as INACTIVE_CARD_STATUSES
from ..harness import (
    HARNESS_DIR_NAME as HARNESS_DIR_NAME, HARNESS_JSON_NAME as HARNESS_JSON_NAME, VERIFY_MD_NAME as VERIFY_MD_NAME,
    detect_repo_profile as detect_repo_profile, discover_harness as discover_harness,
    effective_hooks_and_phases as effective_hooks_and_phases, split_sections as split_sections,
)

_same_repo = same_repo
_validate_head_sha = validate_head_sha

DISPOSITIONS: tuple[str, ...] = (
    "stop_the_line",
    "skip_closed",
    "skip_denied",
    "skip_not_allowed",
    "blocked_dedup_error",
    "in_progress",
    "verify_existing_fix",
    "duplicate",
    "ready",
)

MAX_TRIAGE_LIMIT = 100
_GH_PAGE_SIZE = 100
_MAX_ISSUE_PAGES = 50
_MAX_PR_PAGES = 50
_MAX_CLOSING_REF_PAGES = 20


def _run_gh(
    args: list[str], *, cwd: Optional[Path] = None, timeout: int = 30, host: Optional[str] = None,
) -> subprocess.CompletedProcess[str]:
    """`gh` seam (patched by tests as ``factonio.issues._run_gh``)."""
    return run_gh(args, cwd=cwd, timeout=timeout, host=host)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# GitHub reads (via `gh`, read-only)
# ---------------------------------------------------------------------------


def _gh_json(args: list[str], what: str, host: Optional[str] = None) -> Any:
    proc = _run_gh(gh_api_args(args, host), **gh_call_kwargs(host, timeout=60))
    if proc.returncode != 0:
        raise RuntimeError(f"gh failed to {what}: {(proc.stderr or proc.stdout or '').strip()[:300]}")
    try:
        return json.loads(proc.stdout or "null")
    except ValueError as exc:
        raise RuntimeError(f"gh returned invalid JSON while trying to {what}: {exc}") from None


def fetch_issue(full_repo: str, number: int, *, host: Optional[str] = None) -> dict[str, Any]:
    data = _gh_json(["api", f"repos/{full_repo}/issues/{int(number)}"], f"read issue #{number}", host)
    if not isinstance(data, dict):
        raise RuntimeError(f"gh returned no issue object for #{number}")
    if data.get("pull_request"):
        raise ValueError(f"#{number} is a pull request, not an issue")
    return data


def _fetch_open_issue_pages(
    full_repo: str, *, labels: Optional[Sequence[str]] = None, limit: Optional[int] = None, host: Optional[str] = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Open issues oldest first plus `truncated` (the `_MAX_ISSUE_PAGES` safety cap was hit with more pages
    left). The REST issues endpoint also returns pull requests, so pages are always requested at the maximum
    size and walked until `limit` real issues are collected (all of them when `limit` is None)."""
    wanted = None if limit is None else max(1, int(limit))
    base = f"repos/{full_repo}/issues?state=open&per_page={_GH_PAGE_SIZE}&sort=created&direction=asc"
    names = _str_items(labels)
    if names:
        from urllib.parse import quote

        base += "&labels=" + quote(",".join(names), safe=",")
    out: list[dict[str, Any]] = []
    truncated = False
    for page in range(1, _MAX_ISSUE_PAGES + 1):
        data = _gh_json(["api", f"{base}&page={page}"], "list open issues", host)
        if not isinstance(data, list):
            raise RuntimeError("gh returned no issue list")
        out.extend(i for i in data if isinstance(i, dict) and not i.get("pull_request"))
        if (wanted is not None and len(out) >= wanted) or len(data) < _GH_PAGE_SIZE:
            break
        truncated = page == _MAX_ISSUE_PAGES
    return (out if wanted is None else out[:wanted]), truncated


def fetch_open_issues(
    full_repo: str, *, labels: Optional[Sequence[str]] = None, limit: Optional[int] = None, host: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Up to `limit` open issues (oldest first; every open issue up to the safety cap when `limit` is None)."""
    return _fetch_open_issue_pages(full_repo, labels=labels, limit=limit, host=host)[0]


_CLOSING_REFS_SELECTION = "pageInfo { hasNextPage endCursor } nodes { number url repository { nameWithOwner } }"

_OPEN_PRS_QUERY = """query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 100, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title body url headRefName headRefOid baseRefName isDraft
        closingIssuesReferences(first: 100) { %s }
      }
    }
  }
}""" % _CLOSING_REFS_SELECTION

_PR_CLOSING_REFS_QUERY = """query($owner: String!, $name: String!, $pr: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $pr) {
      closingIssuesReferences(first: 100, after: $cursor) { %s }
    }
  }
}""" % _CLOSING_REFS_SELECTION


def _graphql_repository(data: Any) -> Mapping[str, Any]:
    """`data.repository` of a GraphQL response, or `{}` when any level is missing or not an object."""
    inner = data.get("data") if isinstance(data, Mapping) else None
    repo = inner.get("repository") if isinstance(inner, Mapping) else None
    return repo if isinstance(repo, Mapping) else {}


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _str_if_present(node: Mapping[str, Any], key: str) -> bool:
    return key not in node or isinstance(node[key], str)


def _valid_closing_ref(ref: Any) -> bool:
    """A `closingIssuesReferences` node is an object with a positive integer `number`, a string `url` when
    present, and an object (or null) `repository` whose `nameWithOwner` is a string when present; anything else
    means the reference list cannot be trusted. A null `repository` is tolerated because it can only widen the
    same-repo link match (routing to verify_existing_fix), never hide a link."""
    if not isinstance(ref, Mapping) or not _positive_int(ref.get("number")) or not _str_if_present(ref, "url"):
        return False
    repo = ref.get("repository")
    return repo is None or (isinstance(repo, Mapping) and _str_if_present(repo, "nameWithOwner"))


_OPEN_PR_OPTIONAL_STR_FIELDS = ("url", "headRefName", "headRefOid", "baseRefName")


def _valid_open_pr_node(node: Any) -> bool:
    """An open-PR node is an object with a positive integer `number` and string `title` / `body`.

    GitHub types `PullRequest.title` / `body` as `String!` (`""` when empty), so a null, missing or non-string
    title/body is a malformed response: closing keywords in it could not be checked, and dedup must fail closed.
    The informational `url` / `head*` / `baseRefName` fields must be strings and `isDraft` a boolean when present."""
    if not isinstance(node, dict) or not _positive_int(node.get("number")):
        return False
    if not all(isinstance(node.get(key), str) for key in ("title", "body")):
        return False
    if not all(_str_if_present(node, key) for key in _OPEN_PR_OPTIONAL_STR_FIELDS):
        return False
    return "isDraft" not in node or isinstance(node["isDraft"], bool)


def _closing_refs_page(conn: Any) -> Optional[tuple[list[Mapping[str, Any]], Optional[str]]]:
    """`(nodes, next_cursor)` of one `closingIssuesReferences` page; `next_cursor` is None on the last page.
    None when the page is malformed (missing/non-list nodes, any node that is not a valid reference object,
    missing/malformed `pageInfo`, or `hasNextPage` without an `endCursor`), so callers fail closed instead of trusting a partial reference list."""
    if not isinstance(conn, Mapping) or not isinstance(conn.get("nodes"), list):
        return None
    info = conn.get("pageInfo")
    if not isinstance(info, Mapping) or not isinstance(info.get("hasNextPage"), bool):
        return None
    nodes = conn["nodes"]
    if not all(_valid_closing_ref(r) for r in nodes):
        return None
    if not info["hasNextPage"]:
        return nodes, None
    cursor = info.get("endCursor")
    if not isinstance(cursor, str) or not cursor:
        return None
    return nodes, cursor


def _all_closing_refs(
    full_repo: str, pr: Mapping[str, Any], host: Optional[str] = None,
) -> tuple[list[Mapping[str, Any]], bool]:
    """Every `closingIssuesReferences` entry of one open PR, plus `complete`.

    The first page comes inline with the open-PR query; later pages use per-PR follow-up queries, at most
    `_MAX_CLOSING_REF_PAGES` pages in total. A malformed or failed page, or the page cap, yields
    `complete=False`: a dropped reference could hide an existing fix, so dedup must fail closed."""
    page = _closing_refs_page(pr.get("closingIssuesReferences"))
    number = pr.get("number")
    if page is None or isinstance(number, bool) or not isinstance(number, int):
        return (page[0] if page else []), False
    refs, cursor = list(page[0]), page[1]
    owner, _, name = full_repo.partition("/")
    for _page in range(_MAX_CLOSING_REF_PAGES - 1):
        if cursor is None:
            return refs, True
        args = ["api", "graphql", "-f", f"query={_PR_CLOSING_REFS_QUERY}", "-f", f"owner={owner}",
                "-f", f"name={name}", "-F", f"pr={number}", "-f", f"cursor={cursor}"]
        try:
            data = _gh_json(args, f"list closing issue references of PR #{number}", host)
        except RuntimeError:
            return refs, False
        if not isinstance(data, dict) or data.get("errors"):
            return refs, False
        pull = _graphql_repository(data).get("pullRequest")
        page = _closing_refs_page(pull.get("closingIssuesReferences") if isinstance(pull, Mapping) else None)
        if page is None:
            return refs, False
        refs.extend(page[0])
        cursor = page[1]
    return refs, cursor is None


def _fetch_open_pr_page(owner: str, name: str, cursor: Optional[str], host: Optional[str] = None) -> Mapping[str, Any]:
    """One open-PR GraphQL page's `pullRequests` connection; a failed call or missing `nodes` list raises."""
    args = ["api", "graphql", "-f", f"query={_OPEN_PRS_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}"]
    if cursor:
        args += ["-f", f"cursor={cursor}"]
    data = _gh_json(args, "list open pull requests", host)
    if not isinstance(data, dict) or data.get("errors"):
        raise RuntimeError("gh returned no pull request list" + (f": {data.get('errors')}"[:300] if isinstance(data, dict) else ""))
    conn = _graphql_repository(data).get("pullRequests")
    if not isinstance(conn, Mapping) or not isinstance(conn.get("nodes"), list):
        raise RuntimeError("gh returned no pull request list")
    return conn


def _collect_open_pr_nodes(
    full_repo: str, nodes: list[Any], out: list[dict[str, Any]], partial_refs: list[Any], host: Optional[str] = None,
) -> int:
    """Append each valid node (with its complete closing references) to ``out``; return the malformed count."""
    malformed = 0
    for node in nodes:
        if not _valid_open_pr_node(node):
            malformed += 1
            continue
        refs, complete = _all_closing_refs(full_repo, node, host)
        if not complete:
            partial_refs.append(node.get("number"))
        out.append({**node, "closingIssuesReferences": refs})
    return malformed


def _advance_pr_cursor(conn: Mapping[str, Any], page: int, cap: int) -> tuple[Optional[str], Optional[str], bool]:
    """``(next_cursor, incomplete, stop)`` from one page's `pageInfo`; malformed info stops and fails closed."""
    info = conn.get("pageInfo")
    if not isinstance(info, Mapping) or not isinstance(info.get("hasNextPage"), bool):
        return None, f"open-PR page {page} returned missing or malformed pageInfo.hasNextPage", True
    if not info["hasNextPage"]:
        return None, None, True
    cursor = info.get("endCursor")
    if not isinstance(cursor, str) or not cursor:
        return None, f"open-PR page {page} reported hasNextPage without an endCursor", True
    if page == cap:
        return cursor, f"open-PR enumeration hit its safety cap of {cap} page(s)", True
    return cursor, None, False


def _format_incomplete_prs(incomplete: Optional[str], malformed_nodes: int, partial_refs: list[Any]) -> Optional[str]:
    if malformed_nodes:
        node_problem = f"{malformed_nodes} malformed open pull request node(s) could not be checked for links"
        incomplete = f"{incomplete}; {node_problem}" if incomplete else node_problem
    if partial_refs:
        refs_problem = "closing issue references of open PR(s) " + ", ".join(
            f"#{n}" for n in partial_refs[:10]) + (" ..." if len(partial_refs) > 10 else "") + " could not be enumerated completely"
        incomplete = f"{incomplete}; {refs_problem}" if incomplete else refs_problem
    return incomplete


def _fetch_open_pr_pages(
    full_repo: str, *, max_pages: Optional[int] = None, host: Optional[str] = None,
) -> tuple[list[dict[str, Any]], Optional[str]]:
    """Every open PR via GraphQL cursor pagination, each with its complete `closingIssuesReferences` list, plus
    `incomplete`: None when the walk is complete, else why linked-PR detection cannot be trusted (open-PR page
    cap hit with `hasNextPage` still true, malformed outer `pageInfo`, or a PR whose closing references could not
    be enumerated completely, or a malformed open-PR node). A failed call or a response without a `pullRequests.nodes` list raises."""
    owner, _, name = full_repo.partition("/")
    cap = _MAX_PR_PAGES if max_pages is None else max(1, int(max_pages))
    out: list[dict[str, Any]] = []
    partial_refs: list[Any] = []
    malformed_nodes = 0
    cursor: Optional[str] = None
    incomplete: Optional[str] = None
    for page in range(1, cap + 1):
        conn = _fetch_open_pr_page(owner, name, cursor, host)
        malformed_nodes += _collect_open_pr_nodes(full_repo, conn["nodes"], out, partial_refs, host)
        cursor, incomplete, stop = _advance_pr_cursor(conn, page, cap)
        if stop:
            break
    return out, _format_incomplete_prs(incomplete, malformed_nodes, partial_refs)


def fetch_open_prs(
    full_repo: str, *, max_pages: Optional[int] = None, host: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Every open PR (GraphQL-paginated) with complete closing references; raises when a safety page cap or an
    incomplete closing-reference page would silently drop PRs or linked issues."""
    prs, incomplete = _fetch_open_pr_pages(full_repo, max_pages=max_pages, host=host)
    if incomplete:
        raise RuntimeError(f"open-PR enumeration ({len(prs)} PRs) is incomplete: {incomplete}")
    return prs


# ---------------------------------------------------------------------------
# End-to-end read-only triage
# ---------------------------------------------------------------------------


def _resolve_target(
    repo_spec: str, repo_path: Optional[str | Path],
) -> tuple[str, str, Optional[Path], Optional[str], Optional[RepoIdentity]]:
    """``(full_repo, slug, checkout, host, forge_identity)``; ``forge_identity`` is set for a registered non-GitHub
    forge (read through its `ForgeAdapter`). A local-only repository has no issues to read (``ValueError``)."""
    spec = str(repo_spec or "").strip()
    if not spec:
        raise ValueError("repo is required (registered slug or 'owner/repo')")
    entry = None
    try:
        entry = get_repo(spec)
    except Exception:
        entry = None
    if is_local_only_repo(entry or {"repo": spec}):
        raise ValueError(local_only_error(entry or {"repo": spec}, "GitHub issue intake"))
    ident = repo_identity(entry) if entry is not None and repo_forge_id(entry) != "github" else None
    host = repo_host(entry)
    full, slug = (ident.path, ident.slug) if ident else normalize_repo(str((entry or {}).get("repo") or spec))
    path: Optional[Path] = Path(repo_path).expanduser() if repo_path else None
    if path is None and entry and entry.get("path"):
        path = Path(str(entry["path"])).expanduser()
    if path is not None and not path.is_dir():
        path = None
    return full, slug, path, host, ident


def _forge_issue_reads(
    ident: RepoIdentity, issue_number: Optional[int],
) -> tuple[Optional[list[dict[str, Any]]], list[dict[str, Any]], bool, list[dict[str, Any]], Optional[str]]:
    """``(targets, open_issues, issues_truncated, open_changes, change_dedup_reason)`` of a non-GitHub forge via
    `ForgeAdapter.list_open_issues`. Its open Changes carry no closing references, so linked-Change detection
    is always reported incomplete and no issue is automated (fail closed)."""
    rows = FORGE_REGISTRY.get(ident.forge).list_open_issues(ident, limit=_MAX_ISSUE_PAGES * _GH_PAGE_SIZE)
    issues = [{"number": i.number, "title": i.title, "body": i.body, "labels": list(i.labels), "url": i.url,
               "html_url": i.url, "state": "open"} for i in rows]
    truncated = len(rows) >= _MAX_ISSUE_PAGES * _GH_PAGE_SIZE
    targets = None
    if issue_number is not None:
        targets = [i for i in issues if i["number"] == issue_number]
        if not targets:
            raise ValueError(f"#{issue_number} is not an open issue on {ident.path}")
    reason = f"linked-change detection is not available on the {ident.forge} forge"
    return targets, issues, truncated, [], reason


def _is_closed(issue: Mapping[str, Any]) -> bool:
    return str(issue.get("state") or "open").strip().lower() != "open"


def _dedup_blocker(dedup: Mapping[str, Any]) -> Optional[str]:
    """Why dedup evidence is incomplete (unreadable Kanban DB, truncated issue/PR enumeration), else None."""
    problems: list[str] = []
    if dedup.get("kanban_error"):
        problems.append("active workstreams could not be checked (" + str(dedup["kanban_error"]) + ")")
    if dedup.get("issues_truncated"):
        problems.append("open-issue enumeration hit its safety cap, so duplicate detection is incomplete")
    if dedup.get("pr_dedup_truncated"):
        why = dedup.get("pr_dedup_reason") or "open-PR enumeration hit its safety cap"
        problems.append(f"{why}, so linked-PR detection is incomplete")
    return "; ".join(problems) or None


def _stop_the_line_disposition(allow: Mapping[str, Any], dedup: Mapping[str, Any]) -> tuple[str, str, bool]:
    """Stop-the-line always escalates; any gate, dedup or Kanban blocker still forbids automated work."""
    blockers: list[str] = []
    if not allow["allowed"]:
        blockers.append("the deny-label/author/opt-in gate did not pass")
    incomplete = _dedup_blocker(dedup)
    if incomplete:
        blockers.append(incomplete)
    if dedup["in_progress"]:
        blockers.append(f"workstream `{dedup['workstream']}` already has active cards")
    if dedup["is_duplicate"]:
        blockers.append("it duplicates an older open issue")
    if blockers:
        return "stop_the_line", (
            "STOP THE LINE: escalate to a human owner now. Do not start automated work: "
            + "; ".join(blockers) + "."
        ), False
    if dedup["has_linked_pr"]:
        return "stop_the_line", (
            "STOP THE LINE: escalate to a human owner now, then run verify-existing-fix (2x before / 2x after "
            "at the PR head) on the linked PR; do not write a duplicate fix unless it returns fix_incomplete."
        ), False
    return "stop_the_line", (
        "STOP THE LINE: escalate now and pre-empt other intake; reproduce 2x on fresh state, then "
        "`factonio_start(mode=\"bug\", issue_number=N)`."
    ), True


def _disposition(
    stl: list[str], allow: dict[str, Any], dedup: dict[str, Any], *, closed: bool = False
) -> tuple[str, str, bool]:
    """`(disposition, next_action, automate)`. Stop-the-line escalation is independent of the deny/allowlist
    gate and of dedup; every one of those (and an unreadable Kanban DB) still blocks automated work."""
    if closed:
        return "skip_closed", "Skip: the issue is not open.", False
    if stl:
        return _stop_the_line_disposition(allow, dedup)
    if allow["denied_labels"]:
        return "skip_denied", "Skip: a deny label opts this issue out of automation.", False
    if not allow["allowed"]:
        return "skip_not_allowed", "Skip: ownership/allowlist gate failed (" + "; ".join(allow["reasons"]) + ").", False
    incomplete = _dedup_blocker(dedup)
    if incomplete:
        return "blocked_dedup_error", (
            "Blocked: " + incomplete + "; fix the Kanban database or enumeration and re-run triage before any "
            "automated work."
        ), False
    if dedup["in_progress"]:
        return "in_progress", f"Skip: workstream `{dedup['workstream']}` already has active cards.", False
    if dedup["has_linked_pr"]:
        return "verify_existing_fix", (
            "Run verify-existing-fix on the linked PR (2x before on base, 2x after at exact head_sha); write a "
            "fix only when the verdict is `fix_incomplete`."
        ), True
    if dedup["is_duplicate"]:
        return "duplicate", "Skip: duplicate of an older open issue; comment-link it for a human to close.", False
    return "ready", (
        "Reproduce 2x on independent fresh state via the `.factonio/` commands; only when reproduced, "
        "`factonio_start(mode=\"bug\", issue_number=N)`."
    ), True


def triage_issue(
    issue: Mapping[str, Any],
    *,
    full_repo: str,
    repo_slug: str,
    repo_path: Optional[Path] = None,
    open_issues: Optional[Sequence[Mapping[str, Any]]] = None,
    open_prs: Optional[Sequence[Mapping[str, Any]]] = None,
    kanban_db_path: Optional[str | Path] = None,
    allowed_authors: Optional[Sequence[str]] = None,
    allowed_labels: Optional[Sequence[str]] = None,
    require_opt_in_label: Optional[str] = None,
    deny_labels: Optional[Sequence[str]] = None,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    issues_truncated: bool = False,
    pr_dedup_truncated: bool = False,
    pr_dedup_reason: Optional[str] = None,
) -> dict[str, Any]:
    """Classify one issue (pure apart from the read-only kanban.db lookup and harness read).

    `issues_truncated` / `pr_dedup_truncated` say the open issue / PR pools are incomplete; either one
    blocks automation (fail closed) because a duplicate or linked PR may be missing."""
    number = _issue_number(issue)
    stl = stop_the_line_labels(issue)
    allow = check_ownership_allowlist(
        issue,
        allowed_authors=allowed_authors,
        allowed_labels=allowed_labels,
        require_opt_in_label=require_opt_in_label,
        deny_labels=deny_labels,
    )
    dedup = detect_duplicates_and_linked_prs(
        issue,
        repo_slug=repo_slug,
        full_repo=full_repo,
        open_issues=open_issues,
        open_prs=open_prs,
        kanban_db_path=kanban_db_path,
        similarity_threshold=similarity_threshold,
    )
    dedup["issues_truncated"] = bool(issues_truncated)
    dedup["pr_dedup_truncated"] = bool(pr_dedup_truncated or pr_dedup_reason)
    dedup["pr_dedup_reason"] = pr_dedup_reason if dedup["pr_dedup_truncated"] else None
    disposition, next_action, automate = _disposition(stl, allow, dedup, closed=_is_closed(issue))
    quarantined = quarantine_issue_text(issue)
    environment = None
    if repo_path is not None and not disposition.startswith("skip_"):
        environment = translate_issue_environment(repo_path, issue)
    return {
        "number": number,
        "url": issue.get("html_url") or issue.get("url"),
        "title": quarantined["title_excerpt"],
        "title_trust": "untrusted",
        "labels": _label_names(issue),
        "author": allow["author"],
        "author_association": allow["author_association"],
        "state": str(issue.get("state") or "open").strip().lower(),
        "stop_the_line": bool(stl),
        "stop_the_line_labels": stl,
        "priority": 0 if stl else 1,
        "allowlist": allow,
        "dedup": dedup,
        "environment": environment,
        "untrusted_issue": quarantined,
        "disposition": disposition,
        "automate": automate,
        "next_action": next_action,
        "workstream": dedup["workstream"],
        "required_reproductions": 2,
    }


def triage_repo_issues(
    repo_spec: str,
    *,
    issue_number: Optional[int] = None,
    labels: Optional[Sequence[str]] = None,
    require_opt_in_label: Optional[str] = None,
    allowed_authors: Optional[Sequence[str]] = None,
    allowed_labels: Optional[Sequence[str]] = None,
    deny_labels: Optional[Sequence[str]] = None,
    limit: int = 30,
    repo_path: Optional[str | Path] = None,
    kanban_db_path: Optional[str | Path] = None,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    record_trail: bool = True,
    workstream: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: Optional[str] = None,
) -> dict[str, Any]:
    """Read-only end-to-end intake: stop-the-line -> allowlist -> dedup/linked PRs -> `.factonio/` translation.

    Every open issue and open PR (with every PR's closing references) is enumerated (paginated, up to a safety
    cap) before anything is limited. `limit` is a total budget in which stop-the-line issues are never dropped:
    every stop-the-line issue in the repo is triaged first, even when there are more than `limit` of them or
    they fall outside `labels`, and only the remaining `max(0, limit - stop_the_line_count)` slots are filled
    with the oldest non-urgent issues matching `labels`. The dedup pool is always the unfiltered open-issue
    set. When a cap or an incomplete closing-reference page truncates either enumeration,
    `issues_truncated` / `pr_dedup_truncated` are set and no issue is automated.

    Never mutates GitHub, Kanban, or the repository; the only write is one `issue_intake_triage` row in
    `trail.db` (issue numbers and counts only, never issue text) when `record_trail` is true.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer")
    limit = min(limit, MAX_TRIAGE_LIMIT)
    if issue_number is not None and (
        isinstance(issue_number, bool) or not isinstance(issue_number, int) or issue_number <= 0
    ):
        raise ValueError("issue_number must be a positive integer")
    full, slug, path, host, ident = _resolve_target(repo_spec, repo_path)

    wanted_labels = _str_items(labels)
    stl_outside_filter: list[int] = []
    if ident is not None:
        forge_targets, open_issues, issues_truncated, open_prs, pr_dedup_reason = _forge_issue_reads(ident, issue_number)
        targets = forge_targets or []
    else:
        if issue_number is not None:
            targets = [fetch_issue(full, int(issue_number), host=host)]
        open_issues, issues_truncated = _fetch_open_issue_pages(full, host=host)
        open_prs, pr_dedup_reason = _fetch_open_pr_pages(full, host=host)
    pr_dedup_truncated = pr_dedup_reason is not None
    if issue_number is None:
        wanted = {w.casefold() for w in wanted_labels}
        urgent = [i for i in open_issues if stop_the_line_labels(i)]
        backlog = [
            i for i in open_issues
            if not stop_the_line_labels(i) and wanted <= {n.casefold() for n in _label_names(i)}
        ]
        targets = urgent + backlog[: max(0, limit - len(urgent))]
        stl_outside_filter = sorted(
            _issue_number(i) for i in urgent if not wanted <= {n.casefold() for n in _label_names(i)}
        )

    results = [
        triage_issue(
            issue,
            full_repo=full,
            repo_slug=slug,
            repo_path=path,
            open_issues=open_issues,
            open_prs=open_prs,
            kanban_db_path=kanban_db_path,
            allowed_authors=allowed_authors,
            allowed_labels=allowed_labels,
            require_opt_in_label=require_opt_in_label,
            deny_labels=deny_labels,
            similarity_threshold=similarity_threshold,
            issues_truncated=issues_truncated,
            pr_dedup_truncated=pr_dedup_truncated,
            pr_dedup_reason=pr_dedup_reason,
        )
        for issue in targets
    ]
    results.sort(key=lambda r: (r["priority"], r["number"]))
    by_disposition: dict[str, list[int]] = {d: [] for d in DISPOSITIONS}
    for r in results:
        by_disposition[r["disposition"]].append(r["number"])
    summary: dict[str, Any] = {
        "total": len(results),
        "counts": {d: len(v) for d, v in by_disposition.items()},
        "by_disposition": by_disposition,
        "stop_the_line": by_disposition["stop_the_line"],
        "actionable": [r["number"] for r in results if r["automate"]],
        "stop_the_line_outside_filter": stl_outside_filter,
        "open_issues_scanned": len(open_issues),
        "open_prs_scanned": len(open_prs),
        "issues_truncated": issues_truncated,
        "pr_dedup_truncated": pr_dedup_truncated,
        "pr_dedup_reason": pr_dedup_reason,
    }
    payload: dict[str, Any] = {
        "ok": True,
        "action": "triage",
        "read_only": True,
        "repo": full,
        "slug": slug,
        "repo_path": str(path) if path else None,
        "generated_at": _now_iso(),
        "filters": {
            "issue_number": issue_number,
            "labels": _str_items(labels),
            "require_opt_in_label": require_opt_in_label or None,
            "allowed_authors": _str_items(allowed_authors),
            "allowed_labels": _str_items(allowed_labels),
            "limit": limit,
        },
        "issues_truncated": issues_truncated,
        "pr_dedup_truncated": pr_dedup_truncated,
        "pr_dedup_reason": pr_dedup_reason,
        "issues": results,
        "summary": summary,
        "trail_decision_id": None,
    }
    if record_trail:
        row = record_transition(
            "issue_intake_triage",
            workstream=workstream or "",
            repo_slug=slug,
            phase="intake",
            card_id=card_id,
            actor=actor,
            why=(
                f"Read-only issue intake triage of {len(results)} issue(s): "
                f"{len(summary['stop_the_line'])} stop-the-line, {len(summary['actionable'])} actionable."
            ),
            evidence={
                "repo": full,
                "issue_numbers": [r["number"] for r in results],
                "counts": summary["counts"],
                "stop_the_line": summary["stop_the_line"],
                "actionable": summary["actionable"],
                "verify_existing_fix": by_disposition["verify_existing_fix"],
                "issues_truncated": issues_truncated,
                "pr_dedup_truncated": pr_dedup_truncated,
                "command": "hermes factonio issues " + full + (f" --issue {issue_number}" if issue_number else ""),
            },
            result="stop_the_line" if summary["stop_the_line"] else ("actionable" if summary["actionable"] else "no_action"),
        )
        payload["trail_decision_id"] = (row or {}).get("id")
    return payload


def verify_existing_fix(
    before_runs: Sequence[Any],
    after_runs: Sequence[Any],
    *,
    pr_number: int,
    head_sha: str,
    required_runs: int = 2,
    base_sha: Optional[str] = None,
    repo: Optional[str] = None,
    issue_number: Optional[int] = None,
    record_trail: bool = True,
    workstream: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: Optional[str] = None,
) -> dict[str, Any]:
    """`evaluate_existing_fix_verification` plus an `issue_intake_verify_fix` trail row."""
    res = evaluate_existing_fix_verification(
        before_runs, after_runs, pr_number=pr_number, head_sha=head_sha, required_runs=required_runs, base_sha=base_sha
    )
    out: dict[str, Any] = {"ok": True, "action": "verify_existing_fix", "issue_number": issue_number, **res}
    out["trail_decision_id"] = None
    if record_trail:
        slug = None
        if repo:
            try:
                slug = normalize_repo(str(repo))[1]
            except ValueError:
                slug = None  # never record an unvalidated repository name
        row = record_transition(
            "issue_intake_verify_fix",
            workstream=workstream or "",
            repo_slug=slug,
            phase="intake",
            card_id=card_id,
            actor=actor,
            why=f"verify-existing-fix on PR #{res['pr_number']} at {res['head_sha'][:12]}: {res['verdict']}.",
            evidence={
                "pr_number": res["pr_number"],
                "head_sha": res["head_sha"],
                "base_sha": res["base_sha"],
                "base_sha_source": res["base_sha_source"],
                "issue_number": issue_number,
                "verdict": res["verdict"],
                "before": {k: res["before"][k] for k in ("reproduced_count", "not_reproduced_count", "independent_runs")},
                "after": {k: res["after"][k] for k in ("reproduced_count", "not_reproduced_count", "independent_runs")},
            },
            result=res["verdict"],
        )
        out["trail_decision_id"] = (row or {}).get("id")
    return out
