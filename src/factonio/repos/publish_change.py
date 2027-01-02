"""Publish the exact reviewed commit. Read both effects before choosing a missing write."""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from .. import ledger
from ..config.config import get_repo, resolve_publish_policy, single_line
from ..config.config.settings import private_digest
from ..foundation import host_bindings
from ..foundation.ports import ChangeCreatedError, CreateChangeReq
from ..foundation.validators import (
    is_full_sha, normalize_repo, validate_branch_field, validate_default_branch, validate_full_sha,
    validate_git_ref_name, validate_repo_path, validate_workstream_slug,
)
from ..foundation.vocabulary import StateUnknown
from ..foundation.private_text import for_record
from ..summaries.outside import forge_text, publication, require_public
from ..verification.decision_host import Caller, terms_digest
from ..verification.land_gate import approval_status, publish_authorization
from . import publish_rules as rules
from .forge import FORGE_ERRORS, entry_checkout, is_github, repo_forge, repo_forge_id, repo_identity
from .git_ops import (
    gh_call_kwargs, gh_repo_arg, is_local_only_repo, local_only_error, repo_host, validate_remote,
)
from .pause_gate import delivery_held, forge_pause_refusal
from .publish_body import read_confined_body_file
from .publish_remote import check_base, git_read, push_commit, push_destination
from .publish_verify import VerificationUnavailable, local_round_id, local_verification_refusal, local_verify_gate
from .specialist_clearance import SpecialistClearance
from .specialist_gate import review_applies, specialist_review, specialist_row_evidence

_facade = sys.modules[__package__]
_FIELDS = "number,url,headRefOid,baseRefName,state,isDraft,headRefName,isCrossRepository,headRepository,headRepositoryOwner,body"
Row = dict[str, Any]
_draft: ContextVar[Row | None] = ContextVar("publication_input", default=None)


def _echo(value: Any) -> str:
    return value.encode("utf-8", "replace").decode().replace("\0", "") if isinstance(value, str) else ""


def _pin(entry: Row, destination: str | None) -> str:
    # Never store a checkout path, URL rewrite or credential.
    return private_digest([str(repo_identity(entry)), entry.get("path"), entry.get("default_branch"), destination])


def _checkout(spec: str) -> tuple[Row, Path]:
    entry = get_repo(spec)
    if entry is None:
        raise ValueError(f"Repository {spec!r} is not registered with Factonio")
    validate_repo_path(entry.get("repo"))
    if is_local_only_repo(entry):
        raise ValueError(local_only_error(entry, "publish (git push + PR)"))
    repo_forge_id(entry)
    repo_host(entry)
    cwd = entry_checkout(entry)
    if cwd is None:
        raise ValueError(f"Local checkout for {entry['repo']} is not registered or missing")
    return entry, cwd


def _review_refusal(d: Row, r: Row) -> tuple[str | None, Row]:
    repo, branch, sha, base, ws = d["repo"], d["branch"], d["head"], d["base"], d["workstream"] or None
    refusal, status = local_verification_refusal(repo, branch, sha, base, ws)
    if status.get("unreadable"):
        raise OSError("Cannot check the reviews now. Try again later.")
    if refusal:
        acceptance, outcome = local_verify_gate(repo, branch, sha, base, ws)
        if isinstance(outcome, VerificationUnavailable):
            raise OSError("Cannot confirm the review now. Try again later.")
        if acceptance and outcome.round_id == local_round_id(status, branch=branch, workstream=ws):
            r["countersign_decision_id"] = acceptance
            return None, status
    return refusal, status


def _verify(d: Row, r: Row, cwd: Path, clearance: SpecialistClearance, *, proposing: bool = False) -> None:
    branch, sha, base, repo = d["branch"], d["head"], d["base"], d["repo"]
    ws = d["workstream"] or None
    r["check"] = "missing_branch"
    head = git_read(cwd, "rev-parse", "--verify", "--quiet", "--end-of-options", f"refs/heads/{branch}^{{commit}}", absent=(1,)).strip()
    if not head:
        raise ValueError(f"Local branch refs/heads/{branch} does not exist in {cwd}")
    r["head_sha"] = head.lower()
    consent = d["consent"]
    if head.lower() != sha:
        r["check"] = publish_authorization(head_status="stale", local_verified=False, specialist_state="blocked", **consent).check
        raise ValueError(f"HEAD drift: refs/heads/{branch} is at {head}, expected verified {sha}")
    r["check"] = "unknown_remote"
    if d["remote"] not in git_read(cwd, "remote").splitlines():
        raise ValueError(f"remote {d['remote']!r} is not a configured git remote in {cwd}; refusing to push")
    refusal, status = _review_refusal(d, r)
    r["verification"] = {k: status.get(k) for k in ("verified", "mode", "consensus", "reason", "panel_id", "base_branch")}
    if not ws and not refusal and "initial" not in d and (d["agent"] or d["surface"] == "cli"):
        from .publish_verify import verified_workstream

        d["verified_stream"] = verified_workstream(status, branch)
    round_id = local_round_id(status, branch=branch, workstream=ws)
    review = clearance.decide(lambda: specialist_review(repo, {"branch": branch}, live_head=sha,
                                                        target_base=base, verify_round_id=round_id))
    _check_specialist(d, r, review)
    decision = publish_authorization(head_status="exact", local_verified=refusal is None, specialist_state=review["state"], **consent)
    # Admission can propose a verified change. Execution always needs the actual approval.
    awaiting_owner = proposing and decision.check == "publish_policy" and consent == {"publish_policy": "ask", "approval": "none"}
    if not decision.allowed and not awaiting_owner:
        r["check"] = decision.check
        if decision.check == "specialist_review":
            raise ValueError(f"Specialist review blocks publishing: {review['reason']}")
        raise ValueError(refusal if refusal and decision.check == "local_verification" else decision.reason)
    shadows = [f"refs/{prefix}{sha}" for prefix in ("", "tags/", "heads/", "remotes/")]
    if git_read(cwd, "for-each-ref", "--format=%(refname)", *shadows).strip():
        r["check"] = "ambiguous_ref"
        raise ValueError(f"Cannot exclude a local ref named after {sha}; git push could send its tip")
    r.pop("check", None)


def _check_specialist(d: Row, r: Row, review: Row) -> None:
    if review.get("unreadable") and "initial" in d:
        raise OSError("Cannot check the specialist review now.")
    if review_applies(review):
        r.update(specialist_row_evidence(review), specialist_review=review)
    initial = d.get("initial", {}).get("specialist_review", {})
    if initial and initial.get("generation") != review.get("generation") and review["state"] == "pass":
        r["check"] = "specialist_review"
        raise ValueError("The required specialist evidence changed after authorization.")


def _description(cwd: Path, r: Row, body: str | None, body_file: str | None) -> str:
    if body_file is None:
        return body or ""
    if not body_file.strip():
        raise ValueError("body_file must be a non-empty path")
    try:
        text = read_confined_body_file(cwd, body_file)
    except (ValueError, OSError) as exc:
        r["check"] = "body_file_unreadable"
        raise ValueError(f"cannot read body_file {body_file!r} inside the repository checkout: {exc}") from exc
    _facade._require_clean_str(text, "body_file content")
    return text


def _prepare(d: Row, r: Row, spec: str, branch: str, sha: str, title: str, body: str | None, body_file: str | None,
             base: str | None, draft: bool, remote: str, ws: str | None, card: str | None, actor: str | None) -> None:
    r["check"] = "invalid_input"
    for key, value in (("repo", spec), ("branch", branch), ("expected_head_sha", sha), ("title", title), ("remote", remote)):
        _facade._require_clean_str(value, key)
    for key, optional in (("body", body), ("body_file", body_file), ("base_branch", base), ("workstream", ws), ("card_id", card)):
        _facade._require_clean_str(optional, key, optional=True)
    _facade._require_clean_str(actor, "actor", optional=True, non_empty=True)
    if not spec.strip():
        raise ValueError("repo must be a registered slug or 'owner/repo'")
    if type(draft) is not bool:
        raise ValueError(f"draft must be a boolean; got {type(draft).__name__}")
    branch = validate_branch_field(branch, "branch")
    remote, sha = validate_remote(remote), validate_full_sha(sha)
    r.update(branch=branch, expected_head_sha=sha)
    if not title.strip():
        raise ValueError("title must be a non-empty single line")
    if body is not None and body_file is not None:
        raise ValueError("pass either body or body_file, not both")
    if base is not None:
        base = validate_branch_field(base, "base_branch")
    if ws:
        validate_workstream_slug(ws)
    _target(d, r, spec, ws, branch, sha, title, body, body_file, base, remote, draft)


def _target(d: Row, r: Row, spec: str, ws: str | None, branch: str, sha: str, title: str, body: str | None,
            body_file: str | None, base: str | None, remote: str, draft: bool) -> None:
    r["check"] = "unregistered_repo"
    try:
        entry, cwd = _checkout(spec.strip())
    except ValueError:
        entry = get_repo(spec.strip()) or {}
        if entry:
            r["check"] = "local_only" if is_local_only_repo(entry) else "missing_checkout" if not entry_checkout(entry) else "invalid_input"
            r["repo"], d["slug"] = entry.get("repo"), entry.get("slug", "")
        else:
            r["repo"], d["slug"] = normalize_repo(spec.strip())
        raise
    repo = r["repo"] = entry["repo"]
    d["slug"] = entry["slug"]
    if paused := forge_pause_refusal(ws, repo, branch, "publishing"):
        r.update(paused, check=paused.get("blocked_by", "workstream_paused"))
        d["workstream"] = paused.get("workstream") or ""
        raise ValueError(paused["error"])
    r["check"] = "invalid_input"
    body = _description(cwd, r, body, body_file)
    # The ledger keeps no secrets. Retain the identity and locations, not the originals, across recovery.
    d["text_digest"] = private_digest(["publication", title, body])
    fields = [title, body]
    recorded = for_record(fields)
    _withheld(r, fields, recorded)
    title, body = single_line(recorded[0]), recorded[1]
    base = base or validate_default_branch(str(entry.get("default_branch") or "main"))
    r.update(base_branch=base, remote=remote)
    for field, name in (("branch", branch), ("base_branch", base)):
        validate_git_ref_name(cwd, name, field, run_git=_facade._run_git)
    if branch == base:
        r["check"] = "branch_is_base"
        raise ValueError(f"Refusing to publish {branch!r}: it is the target base branch; publish a feature branch")
    d.update(repo=repo, branch=branch, head=sha, base=base, title=title, body=body, draft=draft, remote=remote,
             marker=f"Publication: {secrets.token_hex(16)}")
    require_public(repository=repo, branch=branch, base=base, remote=remote, commit=sha, workstream=ws, card=d.get("card_id"))
    _verify(d, r, cwd, SpecialistClearance(), proposing=d["agent"])
    d["target"] = _pin(entry, push_destination(entry, cwd, remote))
    d["host"] = repo_host(entry) or repo_forge_id(entry)


def publish_pr(repo_spec: str, branch: str, *, expected_head_sha: str, title: str, body: str | None = None,
               body_file: str | None = None, base_branch: str | None = None, draft: bool = False, remote: str = "origin",
               workstream: str | None = None, card_id: str | None = None, actor: str | None = "orchestrator",
               publish_policy: str = "auto", approved_head_sha: str | None = None, agent: bool = False,
               caller: Caller | None = None, session: str | None = None) -> Row:
    r: Row = dict(ok=False, published=False, pushed=False, created=False, refused=False, repo=None, change_id=None,
                  url=None, head_sha=None, expected_head_sha=_echo(expected_head_sha) or None, branch=_echo(branch) or None,
                  base_branch=_echo(base_branch) or None, draft=draft if type(draft) is bool else None, state=None)
    d: Row = dict(kind="publish", slug=_echo(repo_spec).strip(), card_id=_echo(card_id), workstream=_echo(workstream),
                  surface="orchestrator" if agent else _echo(actor).strip() or "orchestrator", agent=agent,
                  consent=dict(publish_policy=publish_policy, approval=approval_status(approved_head_sha, expected_head_sha)))
    try:
        with delivery_held(None) as stale:
            if stale:
                return {**r, "refused": True, **stale}
            try:
                _prepare(d, r, repo_spec, branch, expected_head_sha, title, body, body_file, base_branch, draft,
                         remote, workstream, card_id, actor)
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                r.update(refused=True, error=str(exc))
            if r.get("blocked_by") == "state_unknown":
                return r
            # Keep the original in memory only for this delivery. After a restart use the record.
            token = _draft.set(d)
            try:
                return host_bindings.submit_delivery({**d, "initial": r}, caller, session)
            finally:
                _draft.reset(token)
    except (StateUnknown, ValueError, PermissionError) as exc:
        return {**r, "ok": False, "published": False, "recorded": False, "check": "record_failed",
                "error": f"Could not record publication: {exc}"}


def _gh(entry: Row, args: list[str]) -> Any:
    host = repo_host(entry)
    proc = _facade._run_gh(["pr", *args, "--repo", gh_repo_arg(entry["repo"], host), "--json", _FIELDS],
                           **gh_call_kwargs(host, timeout=30))
    if proc.returncode:
        raise ValueError("Cannot read the pull requests.")
    return json.loads(proc.stdout)


def _listed(entry: Row, branch: str) -> list[Row]:
    if is_github(entry):
        rows = _gh(entry, ["list", "--state", "all", "--head", branch, "--limit", "1000"])
        if not isinstance(rows, list) or len(rows) >= 1000:
            raise ValueError("Incomplete pull request list.")
        return rows
    ident = repo_identity(entry)
    changes = repo_forge(entry).list_changes(ident, checkout=entry_checkout(entry), head_branch=branch)
    return [dict(number=c.change_id, url=c.url, headRefOid=c.head_sha, baseRefName=c.base_branch, state=c.state.upper(),
                 isDraft=c.draft, headRefName=c.head_branch, isCrossRepository=c.is_cross_repository,
                 headRepository={"nameWithOwner": c.source_repo}, body=c.description) for c in changes
            if not (c.is_cross_repository and c.source_project_id and c.target_project_id and
                    c.source_project_id != c.target_project_id)]


def _same_repo(pr: Row, entry: Row, branch: str) -> bool:
    """Exclude only proven forks. A contradictory source cannot prove absence."""
    n = pr["number"]
    if (type(n) is not int or n <= 0 or pr["url"] != repo_forge(entry).change_url(repo_identity(entry), n)
            or pr["headRefName"] != branch or type(pr["isCrossRepository"]) is not bool):
        raise ValueError("Invalid request identity.")
    source, login = pr["headRepository"], pr.get("headRepositoryOwner") or {}
    full = source.get("nameWithOwner") or ""
    named = f"{login.get('login')}/{source.get('name')}" if login.get("login") and source.get("name") else ""
    if full and named and full.lower() != named.lower():
        raise ValueError("Contradictory request source.")
    if not full and not named or ((full or named).lower() == entry["repo"].lower()) == pr["isCrossRepository"]:
        raise ValueError("Unconfirmed request source.")
    return not pr["isCrossRepository"]


def _valid(pr: Row) -> bool:
    return (pr["state"] in ("OPEN", "CLOSED", "MERGED") and type(pr["isDraft"]) is bool
            and is_full_sha(pr["headRefOid"]) and isinstance(pr["body"], str)
            and validate_branch_field(pr["baseRefName"], "base") == pr["baseRefName"])


def _withheld(result: Row, raw: list[str], shown: list[str]) -> None:
    for key, before, after in zip(("title", "body"), raw, shown, strict=True):
        if before == after:
            continue
        at = next((i for i, (a, b) in enumerate(zip(before, after, strict=False)) if a != b), min(len(before), len(after)))
        line, column = before.count("\n", 0, at) + 1, at - before.rfind("\n", 0, at)
        note = f"Private text withheld in the {key}, starting at line {line}, character {column}."
        if note not in result.setdefault("withheld", []):
            result["withheld"].append(note)


def _create(entry: Row, d: Row) -> tuple[int | None, rules.Cause | None]:
    require_public(repository=d["repo"], branch=d["branch"], base=d["base"], commit=d["head"], reference=d["marker"])
    draft = _draft.get()
    if draft and draft.get("marker") == d["marker"] and draft.get("text_digest") == d.get("text_digest"):
        d = {**d, "title": draft["title"], "body": draft["body"]}
    body = f"{d['body']}\n\n{d['marker']}"
    if not is_github(entry):
        try:
            change = repo_forge(entry).create_change(CreateChangeReq(repo=repo_identity(entry), head_branch=d["branch"],
                base_branch=d["base"], head_sha=d["head"], title=d["title"], body=body, draft=d["draft"], checkout=entry_checkout(entry)))
            return int(change.change_id), None
        except ChangeCreatedError as exc:
            match = re.fullmatch(r"https://[^\s]+/merge_requests/([1-9]\d*)", exc.url or "")
            return int(match[1]) if match and repo_forge(entry).change_url(repo_identity(entry), int(match[1])) == exc.url else None, None
        except FORGE_ERRORS as exc:
            return None, rules.raised_cause(exc)
    host = repo_host(entry)
    title, body = forge_text([d["title"], body])
    path = None
    try:
        try:
            fd, path = _facade.tempfile.mkstemp(prefix="factonio-pr-body-", suffix=".md")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body)
        except (OSError, ValueError):
            return None, ("not_prepared", None)
        args = ["pr", "create", "--repo", gh_repo_arg(d["repo"], host), "--base", d["base"], "--head", d["branch"],
                "--title", title, "--body-file", path, *(["--draft"] if d["draft"] else [])]
        created = _facade._run_gh(args, **gh_call_kwargs(host, timeout=60))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return None, rules.raised_cause(exc)
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
    if created.returncode:
        return None, rules.github_failure(created.returncode, created.stderr or '', created.stdout or '')
    urls = {s.strip() for s in created.stdout.splitlines() if "://" in s}
    match = re.fullmatch(r"https://\S+/pull/([1-9]\d*)", next(iter(urls), ""))
    return int(match[1]) if match and urls == {repo_forge(entry).change_url(repo_identity(entry), int(match[1]))} else None, None


class Publication:
    question: Row | None = None

    @staticmethod
    def recheck(d: Row) -> None:
        """The local facts must still hold. Pause and forge availability govern execution, not the answer."""
        try:
            entry, cwd = _checkout(d["slug"])
            dest = push_destination(entry, cwd, d["remote"])
        except ValueError as exc:
            raise OSError("Cannot confirm the publication destination.") from exc
        if not dest and not git_read(cwd, "remote", "get-url", "--push", "--all", "--", d["remote"], absent=(2,)).strip():
            raise OSError("Cannot confirm the publication destination")
        if _pin(entry, dest) != d["target"]:
            raise ValueError("The registered destination changed. Check it before publishing again.")
        status: Row = {}
        try:
            _verify(d, status, cwd, SpecialistClearance(), proposing=True)
        except ValueError as exc:
            if status.get("head_sha") and status["head_sha"] != d["head"]:
                raise ValueError("The source branch now points to a different commit. Review it before publishing.") from exc
            raise

    def __init__(self, request: ledger.Event | ledger.New, events: list[ledger.Event]):
        self.request, self.d = request, request.data
        self.result = dict(self.d["initial"])
        self.number = self.d.get("selected")
        self.stage = ""
        if isinstance(request, ledger.New):  # Admission uses only the runner's read side.
            return
        for e in events:
            if e.type == "observation.recorded" and e.cause == request.id and e.data["kind"] != "waiting":
                self.stage, self.number = e.data["kind"], e.data["number"]
                self.result.update(e.data["progress"])

    def stop(self, check: str, error: str, outcome: str = "refused") -> str:
        self.result.update(check=check, error=error, refused=outcome == "refused", ok=False, published=False)
        return outcome

    def wait(self, check: str = "change_check_failed") -> str:
        return self.stop(check, "Live readback failed: no pull requests found or the forge could not be read. "
                         "Factonio will check again automatically.", "wait")

    def unclear(self, number: int, reason: str) -> str:
        d = self.d
        subject = f"#{number}"
        terms = {"question": f"Use {subject} for {d['repo']} from {d['branch']} into {d['base']} at {d['head']}?",
                 "why": reason, "blocks": "Publication", "recommended": "leave", "options": [
                    {"id": "use", "label": "Use", "consequence": "Confirm only this matching open request. Send nothing."},
                    {"id": "leave", "label": "Leave", "consequence": "Stop without changing anything."}]}
        terms = ledger.events.recorded(terms)
        self.question = dict(terms, kind="publication", digest=terms_digest(terms), repo=d["slug"], session="", number=number)
        self.result.update(change_id=number, waiting_for_owner=True)
        return self.stop(self.result.get("check", "readback_mismatch"), reason + " Waiting for the owner's decision.", "unknown")

    def _base(self, seen: tuple[str, str | None], dest: str | None) -> str | None:
        state, destination = seen
        if state == rules.MISSING:
            return self._no_base()
        if state != rules.PRESENT or not dest or destination != dest:
            return self._unchecked("wait" if dest else "refused")
        return None

    def _unchecked(self, outcome: str = "wait") -> str:
        """The remote could not be read. That is not a refusal."""
        self.result.update(check="base_check_failed", error=rules.check_failed_error(self.d["base"], self.d["repo"]))
        return outcome

    def _no_base(self) -> str:
        d, sent = self.d, " The branch is there, but no request was opened."
        return self.stop("base_missing", rules.missing_error(d["base"], d["repo"]) + "." + sent if self.result["pushed"]
                         else rules.base_missing_error(d["base"], d["repo"]))

    def look(self) -> str:
        d = self.d
        if d.get("leave"):
            return self.stop("declined", "The owner left this request alone.")
        try:
            entry, cwd = _checkout(d["slug"])
            dest = push_destination(entry, cwd, d["remote"])
            if not dest and (self.stage or self.number):
                return self._unchecked()
            if _pin(entry, dest) != d["target"]:
                return self.stop("target_changed", "The registered destination changed.")
            # Looked up first, since the screens show it. Judged last, so that a base that is gone does not hide a push that arrived.
            base = None if dest and (self.stage or self.number) else check_base(entry, cwd, d["remote"], d["base"])
            if not dest:
                return self._base(base or (rules.UNKNOWN, None), dest) or "refused"
            branch = d["branch"]
            ref = f"refs/heads/{branch}"
            proc = _facade._run_git(["ls-remote", "--exit-code", "--", dest, ref], cwd=cwd, timeout=20)
            state = rules.lookup_state(proc.returncode, proc.stdout, ref)
            if state == rules.UNKNOWN or len(proc.stdout.splitlines()) > 1:
                return self._unchecked()
            tip = proc.stdout.split("\t")[0].lower() if state == rules.PRESENT else None
            self.result["pushed"] = self.result["pushed"] or tip == d["head"]
            if base and (failure := self._base(base, dest)):
                return failure
            return self._inspect(entry, cwd, tip, _listed(entry, branch))
        except FORGE_ERRORS + (TypeError, AttributeError, KeyError):
            return self.wait()

    def _inspect(self, entry: Row, cwd: Path, tip: str | None, listed: list[Row]) -> str:
        d = self.d
        if len({p["number"] for p in listed}) != len(listed):
            return self.wait()
        local = [p for p in listed if _same_repo(p, entry, d["branch"])]
        if not all(map(_valid, local)):
            return self.wait()
        opened = [p for p in local if p["state"] == "OPEN"]
        if any(p["headRefOid"].lower() != tip for p in opened):
            return self.wait()
        ours = [p for p in local if d["marker"] in p["body"] or p["number"] == self.number]
        if len(ours) > 1:
            return self.wait()
        if ours:
            return self._confirm(entry, ours[0], True)
        if self.number or d.get("confirm_only"):
            return self.wait("readback_failed")
        if tip != d["head"]:
            return self._advance(cwd, tip, bool(opened))
        blocking = [p for p in opened if p["baseRefName"] == d["base"]]
        if len(blocking) > 1 or (not blocking and self.stage in ("existing", "created")):
            return self.wait()
        self.result["pushed"] = True
        return self._confirm(entry, blocking[0], False) if blocking else "create"

    def _confirm(self, entry: Row, pr: Row, marked: bool) -> str:
        n, d = pr["number"], self.d
        if is_github(entry):
            live = _gh(entry, ["view", str(n)])
            if not isinstance(live, dict) or any(live.get(k) != pr.get(k) for k in _FIELDS.split(",")):
                return self.wait("readback_failed")
        if self.number not in (None, n):
            return self.wait("readback_mismatch")
        self.result.update(change_id=n, url=pr["url"], state=pr["state"], draft=pr["isDraft"])
        elsewhere = f" into {pr['baseRefName']}" if pr["baseRefName"] != d["base"] else ""
        if pr["state"] != "OPEN":
            return self.stop("request_ended", f"Request #{n} was {pr['state'].lower()}{elsewhere}.")
        if elsewhere:
            return self.stop("base_changed", f"Request #{n} was changed to go{elsewhere} instead of {d['base']}. Nothing was changed back.")
        if pr["headRefOid"].lower() != d["head"]:
            return self.stop("source_moved", f"Request #{n} now points to another commit.")
        if not marked:
            return self.unclear(n, f"Cannot prove who opened #{n}.")
        self.result.update(change_id=n, url=pr["url"], state="OPEN", head_sha=d["head"], ok=True, pushed=True,
                           created=True, published=True)
        self.result.pop("error", None)
        self.result.pop("check", None)
        self.entry = entry
        return "done"

    def told(self) -> str:
        if self.question:  # it has not ended: the owner is asked first
            return ""
        said = "Published" if self.result["published"] else f"Publication not confirmed: {self.result['error']}"
        return "\n".join([f"{said} {self.result.get('url') or ''}".rstrip(), *self.result.get("withheld", [])])

    def confirmed(self) -> None:
        branch = self.d["branch"]
        self.result["worktree_cleanup"] = _facade._guarded_cleanup(self.entry, branch, lambda: _facade._branch_housekeeping(
            self.entry, branch, self.d["head"], trigger="publish", delete_branch=False))

    def _advance(self, cwd: Path, tip: str | None, opened: bool) -> str:
        if opened or self.result["pushed"]:
            return self.stop("source_moved", "The remote branch moved or has an open request. Nothing was changed.")
        if tip and not self._behind(cwd, tip):
            return self.stop("source_moved", "The remote branch cannot be fast-forwarded to the reviewed commit.")
        return "push"

    def _behind(self, cwd: Path, tip: str) -> bool:
        """Whether the reviewed commit contains ``tip``. One that this checkout does not have is someone else's."""
        if not git_read(cwd, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{tip}^{{commit}}", absent=(1,)):
            return False
        proc = _facade._run_git(["merge-base", "--is-ancestor", tip, self.d["head"]], cwd=cwd, timeout=30)
        if proc.returncode not in (0, 1):
            raise OSError("Git could not compare the branches.")
        return proc.returncode == 0

    def perform(self, step: str) -> str | None:
        d, r = self.d, self.result
        try:
            entry, cwd = _checkout(d["slug"])
            branch, remote, base = d["branch"], d["remote"], d["base"]
            if paused := forge_pause_refusal(d["workstream"], d["repo"], branch, "publishing"):
                return self.stop("workstream_paused", paused["error"], "wait")
            state, dest = check_base(entry, cwd, remote, base)
            if state == rules.MISSING:
                return self._no_base()
            if state != rules.PRESENT or not dest:
                return self._unchecked()
            clearance = SpecialistClearance()
            _verify(d, r, cwd, clearance)
            with clearance.held() as moved:
                if moved:
                    return self.stop("specialist_review", moved)
                current, here = _checkout(d["slug"])
                if not (destination := push_destination(current, here, remote)):
                    return self._unchecked()
                if _pin(current, destination) != d["target"] or _pin(entry, dest) != d["target"]:
                    return self.stop("target_changed", "The registered destination changed.")
                if d["agent"] and resolve_publish_policy(repo=current) != d["consent"]["publish_policy"]:
                    return self.stop("publish_policy", "Publication policy changed.")
                return self._send(step, entry, cwd, dest)
        except (OSError, subprocess.SubprocessError) as exc:  # nothing was found out, so nothing is refused
            return self.stop(r.get("check", "target_changed"), f"Could not finish the last checks: {exc}", "wait")
        except ValueError as exc:
            return self.stop(r.get("check", "target_changed"), str(exc))

    def _send(self, step: str, entry: Row, cwd: Path, dest: str) -> str | None:
        if not isinstance(self.request, ledger.Event):
            raise ValueError("Publication needs a recorded request.")
        d, r = self.d, self.result
        remote, branch = d["remote"], d["branch"]
        if step == "push":
            error, refused = push_commit(cwd, dest, remote, d["head"], branch)
            if error:
                r.update(check="push_failed", error=error)
                if refused:
                    return "refused"
            r["pushed"] = not error
            stage, number = "uncertain" if error else "pushed", None
        else:
            token = publication.set((d["marker"], lambda raw, shown: _withheld(r, raw, shown)))
            try:
                number, cause = _create(entry, d)
            finally:
                publication.reset(token)
            if cause:
                r.update(check="create_failed", error=rules.create_failed_error(cause, github=is_github(entry),
                         repo=d["repo"], base=d["base"], remote=remote, branch=branch))
                if cause[0] in rules.NOT_OPENED and cause[0] != "existing":
                    return "refused"
            r.update(created=not cause, change_id=number)
            if number:
                r.update(url=repo_forge(entry).change_url(repo_identity(entry), number), check="readback_failed")
            stage = "created" if not cause else "existing" if cause[0] == "existing" else "uncertain"
        fact = ledger.New("observation.recorded", "system", {"kind": stage, "number": number, "progress": r}, cause=self.request.id)
        ledger.append(self.request.stream, lambda _: [fact])
        self.stage, self.number = stage, number
        return "wait" if stage == "existing" else None
