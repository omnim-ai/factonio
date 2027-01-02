"""GitLab (gitlab.com and self-managed, optionally ``host:port``) Forge Adapter over the ``glab`` CLI.

Supports nested subgroup paths (``group/subgroup/.../repo``, URL-encoded for ``glab api projects/<id>``).
Translation only: every call goes through `git_cli.run_glab` (``GITLAB_HOST`` routing, never a shell) and every
result is normalized into `ports` shapes; policy, trail rows and the Information Barrier stay in the core.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import quote, urlencode

from ...foundation.git_cli import run_glab
from .common import outgoing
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
    has_local_owner,
    is_network_remote_url,
    parse_forge_repo_spec,
    require_clean_str,
    validate_branch_field,
    validate_change_id,
    full_sha_or_none,
    validate_full_sha,
)
from ...foundation.vocabulary import duration_or_none
from .common import (
    close_outcome,
    command_error,
    creation_mismatch,
    cross_source,
    dict_field,
    forge_sha,
    json_list,
    json_object,
    land_refusal,
    list_field,
    require_ok,
    same_repo_path,
    shell_command,
    text_field,
    validated_close,
    validated_land,
)

DEFAULT_GITLAB_HOST = "gitlab.com"
PAGE_SIZE = 100
MAX_PAGES = 50
_MR_STATES = {"opened": "open", "merged": "merged", "closed": "closed", "locked": "closed"}
_LISTED_MR_STATES = {"opened": "open", "merged": "merged", "closed": "closed"}
# `detailed_merge_status` values with a definite answer; every other value (checking, ci_must_pass, ...) is unknown.
_MERGE_STATUSES = {"mergeable": True, "conflict": False, "need_rebase": False, "broken_status": False}
# `detailed_merge_status` values GitLab gives only once it knows whether the merge request has conflicts.
_SETTLED_MERGE_STATUSES = frozenset({
    "mergeable", "ci_must_pass", "ci_still_running", "discussions_not_resolved", "draft_status", "jira_association_missing",
    "locked_lfs_files", "locked_paths", "merge_request_blocked", "merge_time", "not_approved", "requested_changes",
    "security_policy_pipeline_check", "security_policy_violations", "status_checks_must_pass", "title_regex"})
_JOB_STATUSES = {"success": "pass", "failed": "fail", "canceled": "fail", "skipped": "skipped"}
# Aggregate `head_pipeline.status`es that are green; any other (failed, running, manual, ...) blocks the change.
_GREEN_PIPELINE_STATUSES = ("success", "skipped")
# Project `merge_method`s whose merge endpoint lands a linear history with no merge commit (`rebase_merge`,
# "semi-linear", still adds a merge commit, so it cannot honour a `rebase` landing).
_LINEAR_MERGE_METHODS = ("ff",)
_MR_URL_RE = re.compile(r"https?://\S+/-/merge_requests/\d+")
_MR_WEB_URL_RE = re.compile(r"https?://[^/\s]+/(\S+)/-/merge_requests/([1-9][0-9]*)")
_DRAFT_TITLE_RE = re.compile(r"\s*(\[draft\]|\(draft\)|draft:)", re.IGNORECASE)


def _is_head(value: Any, head_sha: str) -> bool:
    """Whether ``value`` is a full commit SHA equal (case-insensitively) to the validated lowercase ``head_sha``."""
    try:
        return validate_full_sha(value, "sha") == head_sha
    except ValueError:
        return False


def check_from_job(job: Mapping[str, Any], head_sha: str) -> ChangeCheck:
    """One pipeline job as a `ChangeCheck`; an allowed-to-fail job's failure is ``skipped``, never ``fail``, and a
    manual job is ``pending`` (it blocks the pipeline) unless it is explicitly allowed to fail. A job whose
    ``commit.id`` is present but is not ``head_sha`` is evidence for another commit, so it is ``pending``."""
    optional = job.get("allow_failure") is True
    status = _JOB_STATUSES.get(text_field(job, "status"), "pending")
    if optional and (status == "fail" or text_field(job, "status") == "manual"):
        status = "skipped"
    commit_id = dict_field(job, "commit").get("id")
    if commit_id is not None and not _is_head(commit_id, head_sha):
        status = "pending"
    return ChangeCheck(name=text_field(job, "name"), status=status, url=text_field(job, "web_url") or None,
                       optional=optional, duration_s=duration_or_none(job.get("duration")), raw=text_field(job, "status"),
                       confirmed=status == "fail")


def pipeline_check(pipeline: Mapping[str, Any], checks: tuple[ChangeCheck, ...]) -> Optional[ChangeCheck]:
    """A synthetic ``pipeline`` check when the aggregate ``head_pipeline.status`` blocks (failed, canceled, running,
    manual, ...) but no job check already carries that state, e.g. a failed bridge / downstream trigger job."""
    raw = text_field(pipeline, "status")
    if not raw or raw in _GREEN_PIPELINE_STATUSES:
        return None
    status = "fail" if _JOB_STATUSES.get(raw) == "fail" else "pending"
    if any(c.status in (status, "fail") for c in checks):
        return None
    return ChangeCheck(name="pipeline", status=status, url=text_field(pipeline, "web_url") or None, raw=raw)


def had_previous_passing_pipeline(pipelines: list[Any], head_sha: str) -> bool:
    """Whether a merge request pipeline for a commit other than the lowercase ``head_sha`` succeeded (a flake
    signal); malformed rows are never evidence."""
    for row in pipelines:
        if not isinstance(row, dict) or row.get("status") != "success":
            continue
        try:
            sha = validate_full_sha(row.get("sha"), "sha")
        except ValueError:
            continue
        if sha != head_sha:
            return True
    return False


def threads_from_discussion(discussion: Mapping[str, Any]) -> list[ReviewThread]:
    """The discussion's first unresolved resolvable note as a `ReviewThread` (``[]`` when it is resolved)."""
    for note in list_field(discussion, "notes"):
        if isinstance(note, dict) and note.get("resolvable") is True and note.get("resolved") is not True:
            author = dict_field(note, "author")
            position = dict_field(note, "position")
            note_id = note.get("id")
            return [ReviewThread(
                thread_id=text_field(discussion, "id"), author=text_field(author, "username"),
                body=text_field(note, "body"), path=text_field(position, "new_path") or None,
                is_review_bot=author.get("bot") is True,
                comment_id=note_id if isinstance(note_id, int) and not isinstance(note_id, bool) else None,
                confirmed=note.get("resolved") is False,
            )]
    return []


def _project_id(value: Any) -> Optional[int]:
    """A GitLab project id (a positive integer, never coerced), else ``None``."""
    return value if type(value) is int and value > 0 else None


def _mr_target_path(mr: Mapping[str, Any]) -> Optional[str]:
    """The target project path GitLab attests for this MR: ``references.full`` (``group/project!iid``), else its
    ``web_url``; ``None`` when neither names this MR's ``iid``."""
    path, bang, iid = text_field(dict_field(mr, "references"), "full").rpartition("!")
    if not bang:
        found = _MR_WEB_URL_RE.fullmatch(text_field(mr, "web_url"))
        path, iid = found.groups() if found else ("", "")
    return path if path and iid == str(mr.get("iid")) else None


def _mr_summary(mr: Mapping[str, Any]) -> ChangeSummary:
    """An MR names its source project only by id, so a cross-project ``source_repo`` stays unknown here."""
    target = _mr_target_path(mr)
    return ChangeSummary(
        change_id=validate_change_id(mr.get("iid"), forge="gitlab"), head_branch=text_field(mr, "source_branch"),
        base_branch=text_field(mr, "target_branch"), head_sha=text_field(mr, "sha").lower(),
        title=text_field(mr, "title"), draft=mr.get("draft") is True or mr.get("work_in_progress") is True,
        description=mr.get("description"),
        url=text_field(mr, "web_url") or None, source_repo=None if _mr_cross_project(mr) else target, target_repo=target,
        source_project_id=_project_id(mr.get("source_project_id")),
        target_project_id=_project_id(mr.get("target_project_id")),
    )


def _listed_mr(mr: Mapping[str, Any]) -> ChangeSummary:
    """`_mr_summary` plus state and provenance, fail closed: an unknown state (``locked``: a merge in flight) reads
    ``open``; ``head_sha`` is ``""`` unless ``sha`` / ``diff_refs.head_sha`` name one full SHA; and the MR is
    cross-repository unless its source and target project ids are the same positive integer."""
    heads = {v for v in (mr.get("sha"), dict_field(mr, "diff_refs").get("head_sha")) if v is not None}
    head = heads.pop() if len(heads) == 1 else None
    try:
        sha = validate_full_sha(head, "sha")
    except ValueError:
        sha = ""
    return replace(_mr_summary(mr), head_sha=sha, state=_LISTED_MR_STATES.get(text_field(mr, "state"), "open"),
                   description=mr.get("description") if text_field(mr, "state") in _LISTED_MR_STATES and
                   type(mr.get("draft", mr.get("work_in_progress"))) is bool else None,
                   is_cross_repository=_mr_cross_project(mr))


def merge_from_mr(mr: Mapping[str, Any]) -> ChangeMerge:
    """A `ChangeMerge` from one merge request: the commit the merge put on the target branch is its
    ``merge_commit_sha``, else its ``squash_commit_sha`` (never the source ``sha``: a fast-forward attests none)."""
    state = _MR_STATES.get(text_field(mr, "state"))
    if state is None:
        raise ForgeError(f"glab api returned an unknown merge request state {mr.get('state')!r}")
    merged = state == "merged"
    summary = _mr_summary(mr)
    landed = _attested_commit(mr)
    return ChangeMerge(
        change_id=summary.change_id, state=state, head_branch=summary.head_branch, base_branch=summary.base_branch,
        head_sha=full_sha_or_none(mr.get("sha")) or "", merged_at=(text_field(mr, "merged_at") or None) if merged
        else None, merge_sha=landed if merged else None, is_cross_repository=_mr_cross_project(mr), url=summary.url,
    )


def _attested_commit(mr: Mapping[str, Any]) -> Optional[str]:
    """The full commit a merged MR put on its target branch: ``merge_commit_sha``, else ``squash_commit_sha``."""
    return full_sha_or_none(mr.get("merge_commit_sha")) or full_sha_or_none(mr.get("squash_commit_sha"))


def _mr_cross_project(mr: Mapping[str, Any]) -> bool:
    """Fail closed: cross-project (a fork) unless source and target project ids are the same positive integer."""
    source = _project_id(mr.get("source_project_id"))
    return source is None or source != _project_id(mr.get("target_project_id"))


def _fits_base(mr: Mapping[str, Any]) -> Optional[bool]:
    """`ChangeState.fits_base`: GitLab reports one merge status at a time, so ``has_conflicts`` is read beside it.
    A missing or unknown value of either proves nothing."""
    status = text_field(mr, "detailed_merge_status")
    if mr.get("has_conflicts") is True or _MERGE_STATUSES.get(status) is False:
        return False
    return True if mr.get("has_conflicts") is False and status in _SETTLED_MERGE_STATUSES else None


def _source_branch_path(mr: Mapping[str, Any], iid: int) -> str:
    """``projects/<source_project_id>/repository/branches/<source_branch>``: the MR's source branch lives in the
    *source* project (a fork for cross-project MRs), never in the target project; read before anything mutates."""
    project = mr.get("source_project_id")
    branch = text_field(mr, "source_branch")
    if not isinstance(project, int) or isinstance(project, bool) or project <= 0 or not branch:
        raise ForgeError(f"!{iid} has no valid source_project_id / source_branch; refusing to delete its branch")
    return f"projects/{project}/repository/branches/{quote(branch, safe='')}"


class GitLabForgeAdapter:
    id = "gitlab"
    default_host: Optional[str] = DEFAULT_GITLAB_HOST
    workflow_globs: tuple[str, ...] = (".gitlab-ci.yml",)

    # --- identity & URLs -----------------------------------------------------------------------------------
    def parse_spec(self, spec: str, *, host: Optional[str] = None) -> RepoIdentity:
        path, slug, resolved = parse_forge_repo_spec(spec, default_host=self.default_host, host=host)
        if has_local_owner(path):
            raise ValueError(f"{path!r} is a local repository; register it on the local forge")
        return RepoIdentity(forge=self.id, host=resolved, path=path, slug=slug)

    def repo_url(self, repo: RepoIdentity) -> Optional[str]:
        return f"https://{repo.host or self.default_host}/{repo.path}"

    def change_url(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[str]:
        return f"{self.repo_url(repo)}/-/merge_requests/{validate_change_id(change_id, forge=self.id)}"

    def issue_url(self, repo: RepoIdentity, number: int) -> Optional[str]:
        return f"{self.repo_url(repo)}/-/issues/{validate_change_id(number, forge=self.id, field='issue')}"

    def parse_origin_url(self, url: str) -> Optional[RepoIdentity]:
        if not is_network_remote_url(url):
            return None
        try:
            ident = self.parse_spec(url.strip())
        except ValueError:
            return None
        return None if infer_forge_from_url_host(ident.host) not in (None, self.id) else ident

    # --- glab plumbing ---------------------------------------------------------------------------------------
    def _glab(self, repo: RepoIdentity, args: list[str], *, timeout: float = 30,
              input_text: Optional[str] = None) -> subprocess.CompletedProcess:
        # A spawn failure or timeout becomes a failed result, so merge / close still read the outcome back.
        from .common import check_forge
        check_forge(repo, args)
        return run_glab(args, host=repo.host, input_text=input_text, timeout=timeout, capture_errors=True)

    @staticmethod
    def _project(repo: RepoIdentity) -> str:
        return f"projects/{quote(repo.path, safe='')}"

    def _api(self, repo: RepoIdentity, path: str, *fields: str, method: str = "GET",
             project: Optional[str] = None, timeout: float = 60) -> subprocess.CompletedProcess:
        endpoint = f"{project or self._project(repo)}{path}"
        return self._glab(repo, ["api", "--method", method, endpoint, *fields], timeout=timeout)

    def _paged(self, repo: RepoIdentity, path: str, query: Mapping[str, str], *, limit: int = 0,
               project: Optional[str] = None) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            params = urlencode({**query, "per_page": str(PAGE_SIZE), "page": str(page)})
            batch = json_list(self._api(repo, f"{path}?{params}", project=project), f"glab api {path}")
            rows += batch
            if len(batch) < PAGE_SIZE or (limit and len(rows) >= limit):
                return rows[:limit] if limit else rows
        raise ForgeError(f"glab api {path} exceeds {MAX_PAGES} pages")

    def _mr(self, repo: RepoIdentity, iid: int, *, timeout: float = 60) -> dict[str, Any]:
        return json_object(self._api(repo, f"/merge_requests/{iid}", timeout=timeout), "glab api merge_requests")

    def _iid(self, change_id: ChangeId) -> int:
        return int(validate_change_id(change_id, forge=self.id))

    # --- repository ----------------------------------------------------------------------------------------
    def inspect_repo(self, repo: RepoIdentity, *, checkout: Optional[Path] = None) -> RepoMetadata:
        data = json_object(self._api(repo, ""), "glab api projects")
        branch = text_field(data, "default_branch")
        if not branch:
            raise ForgeError(f"glab api returned no default branch for {repo.path}")
        gated = data.get("only_allow_merge_if_pipeline_succeeds")
        return RepoMetadata(
            default_branch=branch, visibility=text_field(data, "visibility") or None,
            url=text_field(data, "web_url") or None, has_required_checks=gated if isinstance(gated, bool) else None,
            merge_method=text_field(data, "merge_method") or None,
        )

    def clone_repo(self, repo: RepoIdentity, dest: Path) -> None:
        require_ok(self._glab(repo, ["repo", "clone", repo.path, str(dest)], timeout=600), "glab repo clone")

    # --- changes -------------------------------------------------------------------------------------------
    def inspect_change(
        self, repo: RepoIdentity, change_id: ChangeId, *, checkout: Optional[Path] = None,
        base_branch: Optional[str] = None,
    ) -> ChangeState:
        iid = self._iid(change_id)
        mr = self._mr(repo, iid)
        state = _MR_STATES.get(text_field(mr, "state"))
        if state is None:
            raise ForgeError(f"glab api returned an unknown merge request state {mr.get('state')!r}")
        head_sha = forge_sha(mr.get("sha"), "sha")
        summary, refs = _mr_summary(mr), dict_field(mr, "diff_refs")
        return ChangeState(
            forge=self.id, change_id=iid, state=state, head_sha=head_sha, head_branch=summary.head_branch,
            base_branch=summary.base_branch, draft=summary.draft,
            mergeable=_MERGE_STATUSES.get(text_field(mr, "detailed_merge_status")),
            approved=self._approved(repo, iid), checks=self._pipeline_checks(repo, mr.get("head_pipeline"), head_sha),
            review_threads=tuple(t for d in self._paged(repo, f"/merge_requests/{iid}/discussions", {})
                                 for t in threads_from_discussion(d)),
            url=summary.url or self.change_url(repo, iid),
            had_previous_passing_ci=self._had_previous_passing_ci(repo, iid, head_sha),
            is_cross_repository=_mr_cross_project(mr),
            source_repo=summary.source_repo or self._project_path(repo, summary.source_project_id),
            target_repo=summary.target_repo, source_project_id=summary.source_project_id,
            target_project_id=summary.target_project_id, fits_base=_fits_base(mr),
            diff_base_sha=full_sha_or_none(refs.get("base_sha")) if refs.get("head_sha") == mr.get("sha") else None,
        )

    def _project_path(self, repo: RepoIdentity, project_id: Optional[int]) -> Optional[str]:
        """The path of project ``project_id`` on ``repo``'s host; ``None`` when it cannot be read (a private or deleted
        fork), which leaves the source unknown instead of hiding the rest of the Change."""
        if project_id is None:
            return None
        try:
            data = json_object(self._api(repo, "", project=f"projects/{project_id}"), "glab api projects")
        except ForgeError:
            return None
        return (text_field(data, "path_with_namespace") or None) if data.get("id") == project_id else None

    def _resolve_project(self, repo: RepoIdentity) -> int:
        """The numeric id of exactly ``repo``; a path that redirects to another project is refused."""
        data = json_object(self._api(repo, ""), "glab api projects")
        project_id, path = _project_id(data.get("id")), text_field(data, "path_with_namespace")
        if project_id is None or not same_repo_path(path, repo.path):
            raise ForgeError(f"glab api projects did not resolve {repo.path!r} (id {data.get('id')!r}, path {path!r})")
        return project_id

    def inspect_merge(self, repo: RepoIdentity, change_id: ChangeId, *, timeout: Optional[float] = None) -> ChangeMerge:
        iid = self._iid(change_id)
        found = merge_from_mr(self._mr(repo, iid, timeout=timeout or 60))
        if found.change_id != iid:
            raise ForgeError(f"glab api returned !{found.change_id}, not !{iid}")
        return found

    def inspect_landing(self, repo: RepoIdentity, change_id: ChangeId) -> ChangeMerge:
        """Only a pending landing needs the train lookup. Ordinary inspect_merge stays one command."""
        iid = self._iid(change_id)
        mr = self._mr(repo, iid)
        if mr.get("iid") != iid or mr.get("state") == "locked":
            raise ForgeError("Cannot confirm the merge request. Check again later.")
        found = merge_from_mr(mr)
        return replace(found, queued=self._queued(repo, mr)) if found.state == "open" else found

    def _queued(self, repo: RepoIdentity, mr: Mapping[str, Any]) -> bool | None:
        auto = mr.get("merge_when_pipeline_succeeds")
        if auto is True:
            return True
        if auto is not False or not _project_id(mr.get("iid")):
            return None
        try:
            train = self._paged(repo, "/merge_trains", {"scope": "active"})
        except ForgeError:
            return None
        numbers = [_project_id(dict_field(car, "merge_request").get("iid")) for car in train]
        if mr["iid"] in numbers:
            return True
        return None if None in numbers else False

    def inspect_change_base(self, repo: RepoIdentity, change_id: ChangeId) -> ChangeBase:
        iid = self._iid(change_id)
        mr = self._mr(repo, iid)
        refs, base, head = dict_field(mr, "diff_refs"), text_field(mr, "target_branch"), forge_sha(mr.get("sha"), "sha")
        if refs.get("head_sha") != mr.get("sha"):
            raise ForgeError(f"the stored diff of !{iid} is not at its head yet")
        path = f"/repository/branches/{quote(base, safe='')}"
        branch = json_object(self._api(repo, path), "glab api branches")
        return ChangeBase(
            base_branch=base, base_sha=forge_sha(dict_field(branch, "commit").get("id"), "target branch commit.id"),
            head_sha=head, diff_base_sha=forge_sha(refs.get("base_sha"), "diff_refs.base_sha"))

    def _had_previous_passing_ci(self, repo: RepoIdentity, iid: int, head_sha: str) -> bool:
        """The advisory flake signal; an unreadable pipelines list degrades to ``False`` instead of failing."""
        try:
            return had_previous_passing_pipeline(self._paged(repo, f"/merge_requests/{iid}/pipelines", {}), head_sha)
        except ForgeError:
            return False

    def _pipeline_checks(self, repo: RepoIdentity, pipeline: Any, head_sha: str) -> tuple[ChangeCheck, ...]:
        pipeline_id = pipeline.get("id") if isinstance(pipeline, dict) else None
        if not isinstance(pipeline_id, int) or isinstance(pipeline_id, bool):
            return ()
        if not _is_head(pipeline.get("sha"), head_sha):
            # A head_pipeline not proven to run on the MR head (stale, missing or malformed sha) is never evidence
            # for it: its jobs are not read and the change stays blocked until a pipeline for head_sha exists.
            return (ChangeCheck(name="pipeline", status="pending", url=text_field(pipeline, "web_url") or None),)
        project = self._pipeline_project(repo, pipeline.get("project_id"))
        jobs = self._paged(repo, f"/pipelines/{pipeline_id}/jobs", {}, project=project)
        checks = tuple(check_from_job(job, head_sha) for job in jobs)
        aggregate = pipeline_check(pipeline, checks)
        return checks if aggregate is None else (*checks, aggregate)

    def _pipeline_project(self, repo: RepoIdentity, project_id: Any) -> str:
        """The project owning ``head_pipeline`` (a fork MR's pipeline runs in the fork): ``project_id`` when given,
        else the target project; anything but a positive integer is refused rather than guessed."""
        if project_id is None:
            return self._project(repo)
        if type(project_id) is not int or project_id <= 0:
            raise ForgeError(f"glab api returned an invalid head_pipeline.project_id {project_id!r}")
        return f"projects/{project_id}"

    def _approved(self, repo: RepoIdentity, iid: int) -> Optional[bool]:
        data = json_object(self._api(repo, f"/merge_requests/{iid}/approvals"), "glab api approvals")
        approved = data.get("approved")
        return approved if isinstance(approved, bool) else None

    def create_change(self, req: CreateChangeReq) -> ChangeSummary:
        head = validate_branch_field(req.head_branch, "head_branch")
        base = validate_branch_field(req.base_branch, "base_branch")
        validate_full_sha(req.head_sha, "head_sha")
        require_clean_str(req.title, "title", non_empty=True)
        require_clean_str(req.body, "body")
        source = cross_source(self, req)
        if source is not None:
            return self._create_cross_project(req, source)
        title, body = outgoing([req.title, req.body])
        args = ["mr", "create", "--repo", str(self.repo_url(req.repo)), "--source-branch", head, "--target-branch", base,
                "--title", title, "--description-file", "-", "--yes", *(["--draft"] if req.draft else [])]
        # The body travels on stdin, never in argv (readable by every local process).
        out = require_ok(self._glab(req.repo, args, timeout=60, input_text=body), "glab mr create")
        try:
            return self._created_mr(req)
        except (ForgeError, ValueError) as exc:
            url = _MR_URL_RE.search(out)
            raise ChangeCreatedError(f"glab mr create succeeded, but {exc}",
                                     url=url.group(0) if url else None) from exc

    def _created_mr(self, req: CreateChangeReq) -> ChangeSummary:
        rows = self._paged(req.repo, "/merge_requests", {"state": "opened", "source_branch": req.head_branch,
                                                         "target_branch": req.base_branch})
        if len(rows) != 1:
            raise ForgeError(f"glab mr create readback found {len(rows)} open merge requests for "
                             f"{req.head_branch!r} -> {req.base_branch!r}")
        summary = _listed_mr(rows[0])
        problem = creation_mismatch(req, None, summary)
        if problem:
            raise ForgeError(f"glab mr create readback mismatch: {problem}")
        return summary

    def _create_cross_project(self, req: CreateChangeReq, source: RepoIdentity) -> ChangeSummary:
        """Open the MR from ``source``: GitLab takes a cross-project MR on the source project, naming the target by its
        numeric id, and numbers it on the target."""
        ids = self._resolve_project(source), self._resolve_project(req.repo)
        if ids[0] == ids[1]:
            raise ForgeError(f"{source.path!r} and {req.repo.path!r} are the same GitLab project {ids[0]}")
        title = f"Draft: {req.title}" if req.draft and not _DRAFT_TITLE_RE.match(req.title) else req.title
        from .common import check_forge
        check_forge(req.repo, [req.head_branch, req.base_branch, req.head_sha])
        title, body = outgoing([title, req.body])
        payload = {"source_branch": req.head_branch, "target_project_id": ids[1], "target_branch": req.base_branch,
                   "title": title, "description": body}
        # Like `glab mr create`, the body travels on stdin, never in argv.
        proc = self._glab(req.repo, ["api", "--method", "POST", f"projects/{ids[0]}/merge_requests", "--header",
                                     "Content-Type: application/json", "--input", "-"],
                          timeout=60, input_text=json.dumps(payload))
        require_ok(proc, "glab api merge_requests")
        url: Optional[str] = None
        iid: Optional[int] = None
        try:
            created = json_object(proc, "glab api merge_requests")
            url = text_field(created, "web_url") or None
            iid = int(validate_change_id(created.get("iid"), forge=self.id))
            return self._created_cross_mr(req, source, ids, iid)
        except (ForgeError, ValueError) as exc:
            raise ChangeCreatedError(f"glab api created the merge request, but {exc}", url=url, change_id=iid) from exc

    def _created_cross_mr(self, req: CreateChangeReq, source: RepoIdentity, ids: tuple[int, int],
                          iid: int) -> ChangeSummary:
        found = _listed_mr(self._mr(req.repo, iid))
        if (found.change_id, found.source_project_id, found.target_project_id) != (iid, *ids):
            raise ForgeError(f"readback mismatch: !{found.change_id} from project {found.source_project_id} into "
                             f"{found.target_project_id}, expected !{iid} from {ids[0]} into {ids[1]}")
        # The source id is the one `_resolve_project` read for this path.
        found = replace(found, source_repo=source.path)
        problem = creation_mismatch(req, source, found)
        if problem:
            raise ForgeError(f"readback mismatch: {problem}")
        return found

    def land_change(self, req: LandReq) -> LandResult:
        try:
            iid, sha = validated_land(req, self.id)
            return self._land(req, int(iid), sha, self.change_url(req.repo, iid))
        except ForgeError:
            return LandResult(False, req.change_id, req.method, False, unconfirmed=True, error="Cannot check the merge request now.")
        except ValueError as exc:
            return land_refusal(req, req.change_id, str(exc))

    def _land_precheck(self, req: LandReq, iid: int, sha: str) -> Optional[str]:
        mr = self._mr(req.repo, iid)
        if mr.get("iid") != iid or not full_sha_or_none(mr.get("sha")) or mr.get("state") not in _LISTED_MR_STATES:
            raise ForgeError("Cannot confirm the merge request.")
        if mr.get("state") != "opened":
            return f"!{iid} is {text_field(mr, 'state')}, not open"
        if text_field(mr, "sha").lower() != sha:
            return f"HEAD drift: !{iid} is at {mr.get('sha')}, not {sha}"
        if req.method == "rebase":
            merge_method = self.inspect_repo(req.repo).merge_method
            if merge_method not in (*_LINEAR_MERGE_METHODS, "merge", "rebase_merge"):
                raise ForgeError("Cannot confirm the project's merge method.")
            if merge_method not in _LINEAR_MERGE_METHODS:
                return (f"project merge method {merge_method!r} cannot land a rebase; configure fast-forward "
                        "merges, or land with merge / squash")
        return None

    def _land(self, req: LandReq, iid: int, sha: str, url: Optional[str]) -> LandResult:
        refusal = self._land_precheck(req, iid, sha)
        if refusal:
            return land_refusal(req, iid, refusal, url)
        squash = req.method == "squash"
        message_key = "squash_commit_message" if squash else "merge_commit_message"
        fields = ["-f", f"sha={sha}", "-F", f"squash={str(squash).lower()}",
                  "-F", f"should_remove_source_branch={str(req.delete_branch).lower()}",
                  *(["-f", f"{message_key}={outgoing(req.commit_title)}"] if req.commit_title else [])]
        proc = self._api(req.repo, f"/merge_requests/{iid}/merge", *fields, method="PUT")
        failure = command_error(proc, "glab api merge") if proc.returncode != 0 else None
        # A failed or timed-out merge request can still have merged, so always read the state back.
        try:
            after = self._mr(req.repo, iid)
        except ForgeError as exc:
            prefix = f"{failure}; " if failure else ""
            return LandResult(False, iid, req.method, False, url=url, unconfirmed=True,
                              error=f"{prefix}merge state unverified, check !{iid} before retrying: {exc}")
        if after.get("iid") != iid or not full_sha_or_none(after.get("sha")):
            return LandResult(False, iid, req.method, False, url=url, unconfirmed=True, error="Cannot confirm the merge request.")
        if after.get("state") != "merged":
            if after.get("state") == "closed":
                return land_refusal(req, iid, "The merge request closed without landing. Check it before trying again.", url)
            if after.get("state") == "opened" and after["sha"].lower() == sha and self._queued(req.repo, after):
                return LandResult(True, iid, req.method, False, url=url)
            return LandResult(False, iid, req.method, False, url=url, unconfirmed=True,
                              error=failure or f"glab api merge readback: !{iid} is not merged")
        if text_field(after, "sha").lower() != sha:
            return land_refusal(req, iid, f"!{iid} was merged at {after.get('sha')}, not the requested {sha}", url)
        landed = text_field(after, "merge_commit_sha") or text_field(after, "squash_commit_sha") or sha
        attested = _attested_commit(after)
        return LandResult(ok=True, change_id=iid, method=req.method, merged=True, landed_sha=landed.lower(), url=url,
                          error=None if failure is None else f"merged, but {failure}",
                          merged_at=text_field(after, "merged_at") or None,
                          merged_base_branch=text_field(after, "target_branch") or None, merge_commit_sha=attested)

    def close_change(self, req: CloseChangeReq) -> CloseChangeResult:
        try:
            iid, sha = validated_close(req, self.id)
            return self._close(req, int(iid), sha)
        except (ValueError, ForgeError) as exc:
            return CloseChangeResult(ok=False, change_id=req.change_id, closed=False, error=str(exc))

    def _close(self, req: CloseChangeReq, iid: int, sha: Optional[str]) -> CloseChangeResult:
        mr = self._mr(req.repo, iid)
        head = text_field(mr, "sha").lower() or None
        if mr.get("state") == "closed":
            failure = self._closed_branch_refusal(req.repo, mr, iid) if req.delete_branch else None
            return CloseChangeResult(ok=True, change_id=iid, closed=False, already_closed=True, head_sha=head,
                                     error=None if failure is None else f"already closed, but {failure}",
                                     head_branch=text_field(mr, "source_branch") or None,
                                     is_cross_repository=_mr_cross_project(mr))
        if mr.get("state") != "opened":
            return CloseChangeResult(ok=False, change_id=iid, closed=False, head_sha=head,
                                     error=f"!{iid} is {text_field(mr, 'state') or 'unknown'}; nothing to close")
        if sha is not None and head != sha:
            return CloseChangeResult(ok=False, change_id=iid, closed=False, head_sha=head,
                                     error=f"HEAD drift: !{iid} is at {head}, not {sha}")
        source_branch = _source_branch_path(mr, iid) if req.delete_branch else None
        if req.comment:
            require_ok(self._api(req.repo, f"/merge_requests/{iid}/notes", "-f", f"body={outgoing(req.comment)}",
                                 method="POST"), "glab api notes")
        proc = self._api(req.repo, f"/merge_requests/{iid}", "-f", "state_event=close", method="PUT")
        failure = command_error(proc, "glab api close") if proc.returncode != 0 else None
        if failure is None and source_branch is not None:
            failure = self._delete_branch(req.repo, source_branch)
        return self._close_readback(req, iid, head, failure)

    def _closed_branch_refusal(self, repo: RepoIdentity, mr: Mapping[str, Any], iid: int) -> Optional[str]:
        """An already-closed MR's branch is never deleted: GitLab's branch DELETE has no expected-SHA pin, so it
        could remove a recreated replacement. ``None`` only when the branch is already gone (``HTTP 404``)."""
        try:
            branch_path = _source_branch_path(mr, iid)
        except ForgeError as exc:
            return str(exc)
        proc = self._glab(repo, ["api", "--method", "GET", branch_path], timeout=30)
        branch = text_field(mr, "source_branch")
        if proc.returncode == 0:
            return (f"cannot safely delete branch {branch!r} on an already-closed MR without an atomic head-SHA "
                    "pin; delete it manually or retry with delete_branch=False")
        failure = command_error(proc, "glab api branch")
        return None if "HTTP 404" in failure else f"cannot confirm branch {branch!r} is gone: {failure}"

    def _delete_branch(self, repo: RepoIdentity, branch_path: str) -> Optional[str]:
        """``None`` once the branch is gone (an already-deleted one, ``HTTP 404``, counts), else the failure."""
        proc = self._glab(repo, ["api", "--method", "DELETE", branch_path], timeout=60)
        failure = command_error(proc, "glab api branch") if proc.returncode != 0 else None
        return None if failure is None or "HTTP 404" in failure else failure

    def _close_readback(self, req: CloseChangeReq, iid: int, head: Optional[str],
                        failure: Optional[str]) -> CloseChangeResult:
        """A failed or timed-out close request can still have closed, so the outcome is the read-back state, with
        the read-back head identity (the MR may have moved since ``head`` was read)."""
        try:
            mr = self._mr(req.repo, iid)
        except ForgeError as exc:
            prefix = f"{failure}; " if failure else ""
            return CloseChangeResult(ok=False, change_id=iid, closed=False, head_sha=head,
                                     error=f"{prefix}close state unverified, check !{iid}: {exc}")
        outcome = close_outcome(iid, mr.get("state") == "closed", text_field(mr, "sha").lower() or None, failure,
                                f"glab api close readback: !{iid} is not closed")
        return replace(outcome, head_branch=text_field(mr, "source_branch") or None,
                       is_cross_repository=_mr_cross_project(mr))

    def retarget_change(self, repo: RepoIdentity, change_id: ChangeId, base_branch: str) -> None:
        iid = self._iid(change_id)
        base = validate_branch_field(base_branch, "base_branch")
        require_ok(self._api(repo, f"/merge_requests/{iid}", "-f", f"target_branch={base}", method="PUT"),
                   "glab api retarget")
        if self._mr(repo, iid).get("target_branch") != base:
            raise ForgeError(f"glab api retarget readback: !{iid} does not target {base!r}")

    def source_branch_exists(
        self, repo: RepoIdentity, change_id: ChangeId, *, checkout: Optional[Path] = None,
    ) -> Optional[bool]:
        iid = self._iid(change_id)
        proc = self._glab(repo, ["api", "--method", "GET", _source_branch_path(self._mr(repo, iid), iid)])
        if proc.returncode == 0:
            return True
        return False if "HTTP 404" in command_error(proc, "glab api branch") else None

    def source_branch_protected(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[bool]:
        iid = self._iid(change_id)
        proc = self._glab(repo, ["api", "--method", "GET", _source_branch_path(self._mr(repo, iid), iid)])
        protected = json_object(proc, "glab api branch").get("protected")
        return protected if isinstance(protected, bool) else None

    def list_open_changes(
        self, repo: RepoIdentity, *, checkout: Optional[Path] = None, base_branch: Optional[str] = None,
    ) -> tuple[ChangeSummary, ...]:
        query = {"state": "opened"}
        if base_branch is not None:
            query["target_branch"] = validate_branch_field(base_branch, "base_branch")
        return tuple(_mr_summary(mr) for mr in self._paged(repo, "/merge_requests", query))

    def list_changes(
        self, repo: RepoIdentity, *, checkout: Optional[Path] = None, head_branch: Optional[str] = None,
    ) -> tuple[ChangeSummary, ...]:
        query = {"state": "all"}
        if head_branch is not None:
            query["source_branch"] = validate_branch_field(head_branch, "head_branch")
        return tuple(_listed_mr(mr) for mr in self._paged(repo, "/merge_requests", query))

    def fetch_change_refspec(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[str]:
        iid = self._iid(change_id)
        return f"+refs/merge-requests/{iid}/head:refs/factonio/change/{iid}/head"

    def list_open_issues(self, repo: RepoIdentity, *, limit: int = 100) -> tuple[IssueSummary, ...]:
        count = int(validate_change_id(limit, forge=self.id, field="limit"))
        return tuple(
            IssueSummary(
                number=int(validate_change_id(row.get("iid"), forge=self.id, field="issue")),
                title=text_field(row, "title"), body=text_field(row, "description"),
                labels=tuple(lb for lb in list_field(row, "labels") if isinstance(lb, str)),
                url=text_field(row, "web_url") or None,
            )
            for row in self._paged(repo, "/issues", {"state": "opened"}, limit=count)
        )

    # --- operator surfaces ---------------------------------------------------------------------------------
    def card_snippets(
        self, repo: RepoIdentity, *, change_id: Optional[ChangeId] = None, branch: Optional[str] = None,
        base_branch: Optional[str] = None,
    ) -> ForgeCardSnippets:
        env = {"GITLAB_HOST": repo.host or DEFAULT_GITLAB_HOST}
        iid = None if change_id is None else str(self._iid(change_id))
        create = ""
        if branch is not None and base_branch is not None:
            create = shell_command("glab", ["mr", "create", "--repo", repo.path, "--source-branch",
                                            validate_branch_field(branch, "branch"), "--target-branch",
                                            validate_branch_field(base_branch, "base_branch"), "--fill", "--yes"], env)
        return ForgeCardSnippets(
            view_diff=shell_command("glab", ["mr", "diff", iid, "--repo", repo.path], env) if iid else "",
            checkout=shell_command("glab", ["mr", "checkout", iid, "--repo", repo.path], env) if iid else "",
            create_change=create,
        )

    def doctor_checks(self) -> tuple[DoctorCheck, ...]:
        return (
            DoctorCheck(name="glab", tool="glab", args=("--version",), hint="Install the GitLab CLI: https://gitlab.com/gitlab-org/cli"),
            DoctorCheck(name="glab-auth", tool="glab", args=("auth", "status"), hint="Run `glab auth login`."),
        )
