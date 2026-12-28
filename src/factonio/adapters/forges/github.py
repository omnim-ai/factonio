"""GitHub (github.com and GitHub Enterprise, optionally ``host:port``) Forge Adapter over the ``gh`` CLI.

Translation only: every call goes through `git_cli.run_gh` (``GH_HOST`` routing, never a shell), and every result
is normalized into `ports` shapes. Merge Gate policy, trail rows and the Information Barrier stay in the core.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import quote

from ...foundation.git_cli import run_gh
from ...foundation.ports import (
    ChangeBase,
    ChangeCheck,
    ChangeCreatedError,
    ChangeId,
    ChangeMerge,
    ChangeState,
    ChangeSummary,
    CloseChangeReq,
    CloseChangeResult,
    CreateChangeReq,
    DoctorCheck,
    ForgeCardSnippets,
    ForgeError,
    IssueSummary,
    LandReq,
    LandResult,
    RepoIdentity,
    RepoMetadata,
    ReviewThread,
)
from ...foundation.registries import infer_forge_from_url_host
from ...foundation.validators import (
    DEFAULT_GITHUB_HOST,
    has_local_owner,
    is_network_remote_url,
    parse_forge_repo_spec,
    require_clean_str,
    validate_branch_field,
    validate_change_id,
    full_sha_or_none,
    validate_full_sha,
)
from .common import (
    close_outcome,
    command_error,
    creation_mismatch,
    cross_source,
    days_around,
    dict_field,
    forge_sha,
    json_list,
    json_object,
    json_output,
    list_field,
    land_refusal,
    require_ok,
    same_repo_path,
    shell_command,
    sole_start,
    text_field,
    validated_close,
    validated_land,
)

_PR_URL_RE = re.compile(r"https?://([^/\s]+)/([^/\s]+/[^/\s]+)/pull/([1-9][0-9]*)$")
_THREADS_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!,$cursor:String){repository(owner:$owner,name:$name){"
    "pullRequest(number:$number){reviewThreads(first:100,after:$cursor){pageInfo{hasNextPage endCursor} "
    "nodes{id isResolved path comments(first:1){nodes{databaseId body author{login __typename}}}}}}}}"
)
# `baseRef.target` is the branch tip right now; the PR's own `baseRefOid` can lag behind it.
_BASE_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){"
    "pullRequest(number:$number){headRefOid baseRefName baseRef{target{oid}}}}}"
)
_HEAD_REF_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){"
    "pullRequest(number:$number){headRef{name}}}}"
)
# Without admin access `branchProtectionRule` is null even on a protected branch; `refUpdateRule` is not.
_HEAD_RULES_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){"
    "pullRequest(number:$number){headRef{branchProtectionRule{id} refUpdateRule{pattern} rules(first:1){totalCount}}}}}"
)
_SOURCE_FIELDS = "headRepository,headRepositoryOwner"
_VIEW_FIELDS = ("number,state,isDraft,headRefOid,headRefName,baseRefName,mergeable,reviewDecision,statusCheckRollup,url,"
                f"isCrossRepository,{_SOURCE_FIELDS}")
_SUMMARY_FIELDS = f"number,headRefName,baseRefName,headRefOid,title,url,isDraft,{_SOURCE_FIELDS}"
_LISTED_FIELDS = f"{_SUMMARY_FIELDS},state,isCrossRepository"
_MERGE_FIELDS = f"number,state,headRefName,headRefOid,baseRefName,isCrossRepository,mergedAt,mergeCommit,url,{_SOURCE_FIELDS}"
_STATES = {"OPEN": "open", "MERGED": "merged", "CLOSED": "closed"}
_MERGEABLE = {"MERGEABLE": True, "CONFLICTING": False}
_REVIEW_DECISIONS = {"APPROVED": True, "CHANGES_REQUESTED": False, "REVIEW_REQUIRED": False}
_RUN_CONCLUSIONS = {"SUCCESS": "pass", "NEUTRAL": "pass", "SKIPPED": "skipped"}
_CONTEXT_STATES = {"SUCCESS": "pass", "FAILURE": "fail", "ERROR": "fail"}
MAX_THREAD_PAGES = 50
MAX_LIST = 1000
_NEXT_CURSOR = re.compile(r'^link:.*[?&](after=[^&>]+)[^>]*>;\s*rel="next"', re.IGNORECASE | re.MULTILINE)


def check_from_rollup(item: Mapping[str, Any]) -> ChangeCheck:
    """One ``statusCheckRollup`` entry (``CheckRun`` or ``StatusContext``) as a normalized `ChangeCheck`."""
    if item.get("__typename") == "StatusContext":
        status = _CONTEXT_STATES.get(text_field(item, "state").upper(), "pending")
        return ChangeCheck(name=text_field(item, "context"), status=status, url=text_field(item, "targetUrl") or None,
                           raw=text_field(item, "state"))
    if text_field(item, "status").upper() != "COMPLETED":
        status = "pending"
    else:
        status = _RUN_CONCLUSIONS.get(text_field(item, "conclusion").upper(), "fail")
    return ChangeCheck(name=text_field(item, "name"), status=status, url=text_field(item, "detailsUrl") or None,
                       raw=text_field(item, "conclusion"))


def thread_from_node(node: Mapping[str, Any]) -> ReviewThread:
    comments = dict_field(node, "comments")
    first = next((c for c in list_field(comments, "nodes") if isinstance(c, dict)), {})
    author = dict_field(first, "author")
    login = text_field(author, "login")
    comment_id = first.get("databaseId")
    return ReviewThread(
        thread_id=text_field(node, "id"), author=login, body=text_field(first, "body"),
        path=text_field(node, "path") or None,
        is_review_bot=author.get("__typename") == "Bot" or login.endswith("[bot]"),
        comment_id=comment_id if isinstance(comment_id, int) and not isinstance(comment_id, bool) else None,
    )


def merge_from_view(data: Mapping[str, Any]) -> ChangeMerge:
    """A `ChangeMerge` from ``gh pr view`` fields: ``mergedAt`` and ``mergeCommit.oid`` stay ``None`` unless the PR is
    MERGED and the forge names them; a non-boolean ``isCrossRepository`` is unknown."""
    state = _STATES.get(text_field(data, "state"))
    if state is None:
        raise ForgeError(f"gh pr view returned an unknown state {data.get('state')!r}")
    merged = state == "merged"
    cross = data.get("isCrossRepository")
    return ChangeMerge(
        change_id=validate_change_id(data.get("number")), state=state, head_branch=text_field(data, "headRefName"),
        base_branch=text_field(data, "baseRefName"), head_sha=full_sha_or_none(data.get("headRefOid")) or "",
        merged_at=(text_field(data, "mergedAt") or None) if merged else None,
        merge_sha=full_sha_or_none(dict_field(data, "mergeCommit").get("oid")) if merged else None,
        is_cross_repository=cross if isinstance(cross, bool) else None, url=text_field(data, "url") or None,
        source_repo=_source_repo(data),
    )


def _source_repo(data: Mapping[str, Any]) -> Optional[str]:
    """The ``owner/name`` GitHub attests for the head's repository; ``None`` when unknown (a deleted fork)."""
    head = dict_field(data, "headRepository")
    owner, name = text_field(dict_field(data, "headRepositoryOwner"), "login"), text_field(head, "name")
    return text_field(head, "nameWithOwner") or (f"{owner}/{name}" if owner and name else None)


def _target_repo(repo: RepoIdentity, url: str, number: Any) -> Optional[str]:
    """The ``owner/name`` in the canonical ``url`` GitHub attests for pull request ``number`` (``gh`` has no base
    repository field); ``None`` unless it is that pull request on ``repo``'s host."""
    found = _PR_URL_RE.fullmatch(url)
    if found is None or found.group(1).lower() != (repo.host or DEFAULT_GITHUB_HOST) or found.group(3) != str(number):
        return None
    return found.group(2)


def _summary(repo: RepoIdentity, data: Mapping[str, Any]) -> ChangeSummary:
    return ChangeSummary(
        change_id=validate_change_id(data.get("number")), head_branch=text_field(data, "headRefName"),
        base_branch=text_field(data, "baseRefName"), head_sha=text_field(data, "headRefOid").lower(),
        title=text_field(data, "title"), draft=data.get("isDraft") is True, url=text_field(data, "url") or None,
        source_repo=_source_repo(data), target_repo=_target_repo(repo, text_field(data, "url"), data.get("number")),
    )


def _listed(repo: RepoIdentity, data: Mapping[str, Any]) -> ChangeSummary:
    """`_summary` plus state and provenance; an unknown state reads ``open`` and a non-boolean
    ``isCrossRepository`` stays unknown (``None``), so neither can make a Change look finished or same-repository."""
    cross = data.get("isCrossRepository")
    return replace(_summary(repo, data), state=_STATES.get(text_field(data, "state"), "open"),
                   is_cross_repository=cross if isinstance(cross, bool) else None)


class GitHubForgeAdapter:
    id = "github"
    default_host: Optional[str] = DEFAULT_GITHUB_HOST
    workflow_globs: tuple[str, ...] = (".github/workflows/*.yml", ".github/workflows/*.yaml")

    # --- identity & URLs -----------------------------------------------------------------------------------
    def parse_spec(self, spec: str, *, host: Optional[str] = None) -> RepoIdentity:
        path, slug, resolved = parse_forge_repo_spec(spec, default_host=self.default_host, host=host, max_segments=2)
        if has_local_owner(path):
            raise ValueError(f"{path!r} is a local repository; register it on the local forge")
        return RepoIdentity(forge=self.id, host=resolved, path=path, slug=slug)

    def repo_url(self, repo: RepoIdentity) -> Optional[str]:
        return f"https://{repo.host or self.default_host}/{repo.path}"

    def change_url(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[str]:
        return f"{self.repo_url(repo)}/pull/{validate_change_id(change_id)}"

    def issue_url(self, repo: RepoIdentity, number: int) -> Optional[str]:
        return f"{self.repo_url(repo)}/issues/{validate_change_id(number, field='issue')}"

    def parse_origin_url(self, url: str) -> Optional[RepoIdentity]:
        if not is_network_remote_url(url):
            return None
        try:
            ident = self.parse_spec(url.strip())
        except ValueError:
            return None
        other = infer_forge_from_url_host(ident.host)
        return None if other not in (None, self.id) else ident

    # --- gh plumbing -----------------------------------------------------------------------------------------
    @staticmethod
    def _repo_arg(repo: RepoIdentity) -> str:
        return f"{repo.host}/{repo.path}" if repo.host else repo.path

    def _gh(self, repo: RepoIdentity, args: list[str], *, timeout: float = 30,
            input_text: Optional[str] = None) -> subprocess.CompletedProcess:
        # A spawn failure or timeout becomes a failed result, so merge / close still read the outcome back.
        return run_gh(args, host=repo.host, input_text=input_text, timeout=timeout, capture_errors=True)

    def _pr_view(self, repo: RepoIdentity, ref: str, fields: str, *, timeout: float = 30) -> dict[str, Any]:
        args = ["pr", "view", ref, "--repo", self._repo_arg(repo), "--json", fields]
        return json_object(self._gh(repo, args, timeout=timeout), "gh pr view")

    # --- repository ----------------------------------------------------------------------------------------
    def inspect_repo(self, repo: RepoIdentity, *, checkout: Optional[Path] = None) -> RepoMetadata:
        args = ["repo", "view", self._repo_arg(repo), "--json", "defaultBranchRef,visibility,url"]
        data = json_object(self._gh(repo, args), "gh repo view")
        ref = dict_field(data, "defaultBranchRef")
        branch = text_field(ref, "name")
        if not branch:
            raise ForgeError(f"gh repo view returned no default branch for {repo.path}")
        return RepoMetadata(
            default_branch=branch, visibility=text_field(data, "visibility").lower() or None,
            url=text_field(data, "url") or None, has_required_checks=self._has_required_checks(repo, branch),
        )

    def _has_required_checks(self, repo: RepoIdentity, branch: str) -> Optional[bool]:
        """Whether a ruleset requires status checks on ``branch``, reading every page; ``None`` when the rules
        cannot all be read."""
        args = ["api", "--paginate", "--slurp", f"repos/{repo.path}/rules/branches/{branch}"]
        try:
            pages = json_output(self._gh(repo, args), "gh api rules")
        except ForgeError:
            return None
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            return None
        return any(isinstance(rule, dict) and rule.get("type") == "required_status_checks"
                   for page in pages for rule in page)

    def clone_repo(self, repo: RepoIdentity, dest: Path) -> None:
        require_ok(self._gh(repo, ["repo", "clone", self._repo_arg(repo), str(dest)], timeout=600), "gh repo clone")

    # --- changes -------------------------------------------------------------------------------------------
    def inspect_change(
        self, repo: RepoIdentity, change_id: ChangeId, *, checkout: Optional[Path] = None,
        base_branch: Optional[str] = None,
    ) -> ChangeState:
        number = validate_change_id(change_id)
        data = self._pr_view(repo, str(number), _VIEW_FIELDS)
        state = _STATES.get(text_field(data, "state"))
        if state is None:
            raise ForgeError(f"gh pr view returned an unknown state {data.get('state')!r}")
        cross = data.get("isCrossRepository")
        return ChangeState(
            forge=self.id, change_id=number, state=state, head_sha=forge_sha(data.get("headRefOid"), "headRefOid"),
            head_branch=text_field(data, "headRefName"), base_branch=text_field(data, "baseRefName"),
            draft=data.get("isDraft") is True, mergeable=_MERGEABLE.get(text_field(data, "mergeable")),
            approved=_REVIEW_DECISIONS.get(text_field(data, "reviewDecision")),
            checks=tuple(check_from_rollup(i) for i in list_field(data, "statusCheckRollup") if isinstance(i, dict)),
            review_threads=self._review_threads(repo, int(number)),
            url=text_field(data, "url") or self.change_url(repo, number),
            is_cross_repository=cross if isinstance(cross, bool) else None, source_repo=_source_repo(data),
            target_repo=_target_repo(repo, text_field(data, "url"), number),
        )

    def inspect_merge(self, repo: RepoIdentity, change_id: ChangeId, *, full: bool = False,
                      timeout: Optional[float] = None) -> ChangeMerge:
        number = validate_change_id(change_id)
        found = merge_from_view(self._pr_view(repo, str(number), _MERGE_FIELDS, timeout=timeout or 30))
        if found.change_id != number:
            raise ForgeError(f"gh pr view returned #{found.change_id}, not #{number}")
        return replace(found, base_sha=self._base_before(repo, found)) if full and found.merge_sha else found

    def _base_before(self, repo: RepoIdentity, merged: ChangeMerge) -> Optional[str]:
        """Where the base branch was right before ``merged``, of the pull requests merged into it, newest first back to that
        day, however many came later; ``None`` when GitHub does not name it there, or a page cannot be read or leads back to
        an earlier one. The pull request's own ``baseRefOid`` can be older."""
        ref = quote(f"refs/heads/{merged.base_branch}", safe="")
        path = f"repos/{repo.path}/activity?ref={ref}&activity_type=pr_merge&per_page=100"
        day_before, cursor = days_around(merged.merged_at)[0], ""
        seen_cursors: set[str] = set()
        while cursor not in seen_cursors:
            seen_cursors.add(cursor)
            try:
                rows, cursor = self._activity_page(repo, path + cursor)
            except ForgeError:
                return None
            starts = [r.get("before") for r in rows if r.get("after") == merged.merge_sha]
            if starts:
                return sole_start(starts)
            if not cursor or all("" < text_field(r, "timestamp")[:10] <= day_before for r in rows):
                return None
        return None

    def _activity_page(self, repo: RepoIdentity, path: str) -> tuple[list[dict[str, Any]], str]:
        """The rows of one page and what to add to the query for the next one (empty: the last). This endpoint ignores
        ``page``: only the ``Link`` header names the next cursor."""
        proc = self._gh(repo, ["api", path, "--include"])
        head, _, body = require_ok(proc, "gh api activity").replace("\r\n", "\n").partition("\n\n")
        link = _NEXT_CURSOR.search(head)
        rows = json_list(subprocess.CompletedProcess(proc.args, 0, body, ""), "gh api activity", strict=True)
        return rows, f"&{link[1]}" if link else ""

    def inspect_change_base(self, repo: RepoIdentity, change_id: ChangeId) -> ChangeBase:
        pull = self._queried_pull(repo, change_id, _BASE_QUERY)
        return ChangeBase(
            base_branch=text_field(pull, "baseRefName"), head_sha=forge_sha(pull.get("headRefOid"), "headRefOid"),
            base_sha=forge_sha(dict_field(dict_field(pull, "baseRef"), "target").get("oid"), "baseRef.target.oid"))

    def source_branch_exists(
        self, repo: RepoIdentity, change_id: ChangeId, *, checkout: Optional[Path] = None,
    ) -> Optional[bool]:
        pull = self._queried_pull(repo, change_id, _HEAD_REF_QUERY)
        return pull["headRef"] is not None if "headRef" in pull else None

    def source_branch_protected(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[bool]:
        pull = self._queried_pull(repo, change_id, _HEAD_RULES_QUERY)
        if pull and "headRef" not in pull:  # it answered for the pull request and reports no rule on its head
            return False
        ref = dict_field(pull, "headRef")
        if ref.get("branchProtectionRule") or ref.get("refUpdateRule"):
            return True
        count = dict_field(ref, "rules").get("totalCount")
        if type(count) is not int or "branchProtectionRule" not in ref or "refUpdateRule" not in ref:
            return None
        return count > 0

    def _queried_pull(self, repo: RepoIdentity, change_id: ChangeId, query: str) -> dict[str, Any]:
        owner, name = repo.path.split("/", 1)
        return self._pull_node(repo, ["api", "graphql", "-f", f"query={query}", "-f", f"owner={owner}",
                                      "-f", f"name={name}", "-F", f"number={validate_change_id(change_id)}"])

    def _review_threads(self, repo: RepoIdentity, number: int) -> tuple[ReviewThread, ...]:
        owner, name = repo.path.split("/", 1)
        threads: list[ReviewThread] = []
        cursor: Optional[str] = None
        for _ in range(MAX_THREAD_PAGES):
            args = ["api", "graphql", "-f", f"query={_THREADS_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}",
                    "-F", f"number={number}", *(["-f", f"cursor={cursor}"] if cursor else [])]
            conn = self._threads_page(repo, args)
            threads += [thread_from_node(n) for n in list_field(conn, "nodes")
                        if isinstance(n, dict) and n.get("isResolved") is False]
            info = dict_field(conn, "pageInfo")
            cursor = text_field(info, "endCursor") if info.get("hasNextPage") is True else None
            if not cursor:
                return tuple(threads)
        raise ForgeError(f"review threads of #{number} exceed {MAX_THREAD_PAGES} pages")

    def _pull_node(self, repo: RepoIdentity, args: list[str]) -> dict[str, Any]:
        payload = json_object(self._gh(repo, args), "gh api graphql")
        if payload.get("errors"):
            raise ForgeError(f"gh api graphql returned errors: {payload['errors']!r}")
        return dict_field(dict_field(dict_field(payload, "data"), "repository"), "pullRequest")

    def _threads_page(self, repo: RepoIdentity, args: list[str]) -> dict[str, Any]:
        node = self._pull_node(repo, args).get("reviewThreads")
        if not isinstance(node, dict):
            raise ForgeError("gh api graphql returned no pull request review threads")
        return node

    def create_change(self, req: CreateChangeReq) -> ChangeSummary:
        head = validate_branch_field(req.head_branch, "head_branch")
        base = validate_branch_field(req.base_branch, "base_branch")
        validate_full_sha(req.head_sha, "head_sha")
        require_clean_str(req.title, "title", non_empty=True)
        require_clean_str(req.body, "body")
        source = cross_source(self, req)
        if source is not None:
            head = f"{self._head_owner(req.repo, source)}:{head}"
        args = ["pr", "create", "--repo", self._repo_arg(req.repo), "--base", base, "--head", head,
                "--title", req.title, "--body-file", "-", *(["--draft"] if req.draft else [])]
        # The body travels on stdin, never in argv (readable by every local process).
        proc = self._gh(req.repo, args, timeout=60, input_text=req.body)
        created = _PR_URL_RE.search(str(proc.stdout or "").strip())
        if created is None:
            require_ok(proc, "gh pr create")
            raise ChangeCreatedError("gh pr create printed no pull request URL to read back")
        url, number = created.group(0), int(created.group(3))
        try:
            # gh prints the URL once the pull request exists, so a failure after that is still a created one.
            require_ok(proc, "gh pr create")
            return self._created_pr(req, source, url, number)
        except (ForgeError, ValueError) as exc:
            raise ChangeCreatedError(f"gh pr create opened {url}, but {exc}", url=url, change_id=number) from exc

    @staticmethod
    def _head_owner(repo: RepoIdentity, source: RepoIdentity) -> str:
        """The owner qualifying a cross-repository ``--head``. GitHub names a fork only by its owner, so a second
        repository of the destination's own owner would silently resolve to the destination: refused."""
        owner = source.path.split("/", 1)[0]
        if owner.lower() == repo.path.split("/", 1)[0].lower():
            raise ForgeError(f"gh cannot address a head in {source.path!r}: it has the same owner as {repo.path!r}")
        return owner

    def _created_pr(self, req: CreateChangeReq, source: Optional[RepoIdentity], url: str, number: int) -> ChangeSummary:
        if not same_repo_path(_target_repo(req.repo, url, number), req.repo.path):
            raise ForgeError(f"it is not on {self.repo_url(req.repo)}")
        summary = _listed(req.repo, self._pr_view(req.repo, str(number), _LISTED_FIELDS))
        problem = creation_mismatch(req, source, summary)
        if problem is None and summary.change_id != number:
            problem = f"pull request #{summary.change_id}, expected #{number}"
        if problem:
            raise ForgeError(f"readback mismatch: {problem}")
        return summary

    def land_change(self, req: LandReq) -> LandResult:
        try:
            number, sha = validated_land(req, self.id)
            url = self.change_url(req.repo, number)
            return self._land(req, int(number), sha, url)
        except (ValueError, ForgeError) as exc:
            return land_refusal(req, req.change_id, str(exc))

    def _land(self, req: LandReq, number: int, sha: str, url: Optional[str]) -> LandResult:
        before = self._pr_view(req.repo, str(number), "state,headRefOid")
        if before.get("state") != "OPEN":
            return land_refusal(req, number, f"#{number} is {text_field(before, 'state').lower()}, not open", url)
        if text_field(before, "headRefOid").lower() != sha:
            return land_refusal(req, number, f"HEAD drift: #{number} is at {before.get('headRefOid')}, not {sha}", url)
        args = ["pr", "merge", str(number), "--repo", self._repo_arg(req.repo), f"--{req.method}",
                "--match-head-commit", sha, *(["--delete-branch"] if req.delete_branch else []),
                *(["--subject", req.commit_title] if req.commit_title else [])]
        proc = self._gh(req.repo, args, timeout=120)
        failure = command_error(proc, "gh pr merge") if proc.returncode != 0 else None
        try:
            after = self._pr_view(req.repo, str(number), "state,mergeCommit,headRefOid")
        except ForgeError as exc:
            prefix = f"{failure}; " if failure else ""
            return land_refusal(req, number, f"{prefix}merge state unverified, check #{number} before retrying: {exc}",
                                url)
        if after.get("state") != "MERGED":
            return land_refusal(req, number, failure or f"gh pr merge readback: #{number} is not merged", url)
        if text_field(after, "headRefOid").lower() != sha:
            return land_refusal(req, number, f"#{number} was merged at {after.get('headRefOid')}, not the requested "
                                             f"{sha}", url)
        # `gh pr merge` merges before it deletes the branch, so a failed command can still have merged.
        commit = dict_field(after, "mergeCommit")
        return LandResult(ok=True, change_id=number, method=req.method, merged=True,
                          landed_sha=text_field(commit, "oid").lower() or None, url=url,
                          error=None if failure is None else f"merged, but {failure}")

    def close_change(self, req: CloseChangeReq) -> CloseChangeResult:
        try:
            number, sha = validated_close(req, self.id)
            return self._close(req, int(number), sha)
        except (ValueError, ForgeError) as exc:
            return CloseChangeResult(ok=False, change_id=req.change_id, closed=False, error=str(exc))

    def _close(self, req: CloseChangeReq, number: int, sha: Optional[str]) -> CloseChangeResult:
        data = self._pr_view(req.repo, str(number), "state,headRefOid")
        head = text_field(data, "headRefOid").lower() or None
        state = data.get("state")
        if state != "OPEN":
            ok = state == "CLOSED"
            error = None if ok else f"#{number} is {text_field(data, 'state').lower()}; nothing to close"
            return CloseChangeResult(ok=ok, change_id=number, closed=False, already_closed=ok, head_sha=head,
                                     error=error)
        if sha is not None and head != sha:
            return CloseChangeResult(ok=False, change_id=number, closed=False, head_sha=head,
                                     error=f"HEAD drift: #{number} is at {head}, not {sha}")
        args = ["pr", "close", str(number), "--repo", self._repo_arg(req.repo),
                *(["--comment", req.comment] if req.comment else []), *(["--delete-branch"] if req.delete_branch else [])]
        proc = self._gh(req.repo, args, timeout=60)
        failure = command_error(proc, "gh pr close") if proc.returncode != 0 else None
        # `gh pr close` closes before it deletes the branch, so read the state back even after a failure.
        try:
            closed = self._pr_view(req.repo, str(number), "state").get("state") == "CLOSED"
        except ForgeError as exc:
            prefix = f"{failure}; " if failure else ""
            return CloseChangeResult(ok=False, change_id=number, closed=False, head_sha=head,
                                     error=f"{prefix}close state unverified, check #{number}: {exc}")
        return close_outcome(number, closed, head, failure, f"gh pr close readback: #{number} is not closed")

    def retarget_change(self, repo: RepoIdentity, change_id: ChangeId, base_branch: str) -> None:
        number = str(validate_change_id(change_id))
        base = validate_branch_field(base_branch, "base_branch")
        require_ok(self._gh(repo, ["pr", "edit", number, "--repo", self._repo_arg(repo), "--base", base]), "gh pr edit")
        if self._pr_view(repo, number, "baseRefName").get("baseRefName") != base:
            raise ForgeError(f"gh pr edit readback: #{number} does not target {base!r}")

    def list_open_changes(
        self, repo: RepoIdentity, *, checkout: Optional[Path] = None, base_branch: Optional[str] = None,
    ) -> tuple[ChangeSummary, ...]:
        base = None if base_branch is None else validate_branch_field(base_branch, "base_branch")
        args = ["pr", "list", "--repo", self._repo_arg(repo), "--state", "open", "--limit", str(MAX_LIST + 1),
                "--json", _SUMMARY_FIELDS, *(["--base", base] if base is not None else [])]
        rows = tuple(_summary(repo, row) for row in json_list(self._gh(repo, args), "gh pr list"))
        if len(rows) > MAX_LIST:
            raise ForgeError(f"gh pr list found more than {MAX_LIST} open pull requests; refusing a partial list")
        if any(not r.base_branch for r in rows):
            raise ForgeError("gh pr list returned a pull request without its base branch; refusing a partial list")
        return rows if base is None else tuple(r for r in rows if r.base_branch == base)

    def list_changes(
        self, repo: RepoIdentity, *, checkout: Optional[Path] = None, head_branch: Optional[str] = None,
        name_sources: bool = False,
    ) -> tuple[ChangeSummary, ...]:
        args = ["pr", "list", "--repo", self._repo_arg(repo), "--state", "all", "--limit", str(MAX_LIST + 1),
                "--json", _LISTED_FIELDS,
                *([] if head_branch is None else ["--head", validate_branch_field(head_branch, "head_branch")])]
        rows = tuple(_listed(repo, row) for row in json_list(self._gh(repo, args), "gh pr list"))
        if len(rows) > MAX_LIST:
            raise ForgeError(f"gh pr list found more than {MAX_LIST} pull requests; refusing a partial list")
        return rows

    def fetch_change_refspec(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[str]:
        number = validate_change_id(change_id)
        return f"+refs/pull/{number}/head:refs/factonio/change/{number}/head"

    def list_open_issues(self, repo: RepoIdentity, *, limit: int = 100) -> tuple[IssueSummary, ...]:
        count = validate_change_id(limit, field="limit")
        args = ["issue", "list", "--repo", self._repo_arg(repo), "--state", "open", "--limit", str(count),
                "--json", "number,title,body,labels,url"]
        return tuple(
            IssueSummary(
                number=int(validate_change_id(row.get("number"), field="issue")), title=text_field(row, "title"),
                body=text_field(row, "body"), url=text_field(row, "url") or None,
                labels=tuple(text_field(lb, "name") for lb in list_field(row, "labels") if isinstance(lb, dict)),
            )
            for row in json_list(self._gh(repo, args), "gh issue list")
        )

    # --- operator surfaces ---------------------------------------------------------------------------------
    def card_snippets(
        self, repo: RepoIdentity, *, change_id: Optional[ChangeId] = None, branch: Optional[str] = None,
        base_branch: Optional[str] = None,
    ) -> ForgeCardSnippets:
        env = {"GH_HOST": repo.host or "github.com"}
        arg = self._repo_arg(repo)
        number = None if change_id is None else str(validate_change_id(change_id))
        create = ""
        if branch is not None and base_branch is not None:
            create = shell_command("gh", ["pr", "create", "--repo", arg, "--base",
                                          validate_branch_field(base_branch, "base_branch"), "--head",
                                          validate_branch_field(branch, "branch"), "--fill"], env)
        return ForgeCardSnippets(
            view_diff=shell_command("gh", ["pr", "diff", number, "--repo", arg], env) if number else "",
            view_file_stats=shell_command("gh", ["pr", "view", number, "--repo", arg, "--json", "changedFiles,files"],
                                          env) if number else "",
            checkout=shell_command("gh", ["pr", "checkout", number, "--repo", arg], env) if number else "",
            create_change=create,
        )

    def doctor_checks(self) -> tuple[DoctorCheck, ...]:
        return (
            DoctorCheck(name="gh", tool="gh", args=("--version",), hint="Install the GitHub CLI: https://cli.github.com"),
            DoctorCheck(name="gh-auth", tool="gh", args=("auth", "status"), hint="Run `gh auth login`."),
        )
