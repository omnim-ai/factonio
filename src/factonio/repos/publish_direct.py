"""Direct GitHub Publish (shell over `repos.publish_attempt`): push the verified commit and open its pull request, each at most
once however often the same request is repeated.

A ``publish_intent`` row precedes the push, another one the request for the pull request, and a third keeps the number the
forge answered with before anything else is read. The second also keeps the link that the description carries as a marker, by
which a pull request is found whose number never arrived. The ``publish_change`` row is the outcome. The caller has authorized this
call and holds `pause_gate.delivery_held`, so no other publication runs meanwhile. The one ``published`` row has an id that was
reserved with the request, so the Trail itself takes it once.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional

from ..foundation.validators import validate_git_ref_name
from ..foundation.vocabulary import PUBLISH_INTENT_DECISION
from ..trail import new_decision_id, query_decisions_in_append_order
from . import publish_attempt as core
from .git_ops import gh_call_kwargs, gh_repo_arg, lookup_remote_branch
from .publish_remote import LOOKUP_TIMEOUT_S, Pushed
from .publish_rules import NOT_OPENED, Cause, create_failed_error, raised_cause

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]

_READ_FIELDS = "number,url,headRefOid,baseRefName,state,isDraft"
_SOURCE_FIELDS = "headRefName,isCrossRepository,headRepository,headRepositoryOwner"
_LIST_FIELDS = "number,state,headRefName,baseRefName,isCrossRepository"

Result = dict[str, Any]
Finish = Callable[..., Result]


class DirectRequest(NamedTuple):
    cwd: Path
    host: Optional[str]
    repo: str
    slug: str
    destination: str
    remote: str
    branch: str
    base: str
    sha: str
    title: str
    body: str
    draft: bool
    workstream: Optional[str]


class DirectSteps(NamedTuple):
    """What the publication shares with the other routes: append one row, push (reporting a failure to the second argument
    before it finishes), and finish a confirmed Change."""

    record: Callable[..., bool]
    push: Callable[[Finish, Callable[[Pushed], None]], Optional[Result]]
    confirmed: Callable[[Finish], Result]


def publish_direct(req: DirectRequest, result: Result, steps: DirectSteps) -> Result:
    return _Publication(req, result, steps).run()


class _Publication:
    def __init__(self, req: DirectRequest, result: Result, steps: DirectSteps) -> None:
        self.req, self.result, self.steps = req, result, steps
        self.terms = core.request_terms(
            host=req.host, repo=req.repo, branch=req.branch, destination=req.destination, remote=req.remote, base=req.base,
            head_sha=req.sha, title=req.title, body=req.body, draft=req.draft, workstream=req.workstream)
        self.attempt_id = new_decision_id()
        self.receipt_id: Optional[str] = None
        self.link: Optional[str] = None
        self.change_id: Optional[int] = None
        self.settles = core.UNSETTLED  # what the outcome row will say about the writes so far
        self.sent: list[str] = []  # the writes this attempt announced: without their rows its outcome proves nothing
        self.recovered = False

    def run(self) -> Result:
        try:
            rows = query_decisions_in_append_order(("publish_change", PUBLISH_INTENT_DECISION), workstream=None)
        except (sqlite3.Error, OSError):
            return self._stop(core.UNCLEAR)
        history = core.read_history(rows, self.terms, {
            "slug": self.req.slug, "repo": self.req.repo, "branch": self.req.branch, "base_branch": self.req.base, "head_sha": self.req.sha})
        earlier = core.resume(history, self.terms)
        if isinstance(earlier, core.Stop):
            return self._stop(earlier)
        if earlier is not None:
            return self._continue(earlier)
        resumed = bool(history.announced)
        return self._push(history.push, resumed=resumed) or self._recheck(resumed=resumed) or self._create()

    # --- records -----------------------------------------------------------------------------------------------------

    def _evidence(self, step: str) -> dict[str, Any]:
        return {**self.terms._asdict(), "attempt_id": self.attempt_id, "receipt_id": self.receipt_id, "link": self.link,
                "step": step, "change_id": self.change_id, "recovered": self.recovered, "sent": list(self.sent)}

    def _note(self, step: str) -> bool:
        return self.steps.record(self.result, outcome="created" if step == core.CREATED else "started", reason=step,
                                 decision=PUBLISH_INTENT_DECISION, direct=self._evidence(step))

    def _announce(self, write: str) -> bool:
        if not self._note(write):
            return False
        self.sent.append(write)
        return True

    def finish(self, outcome: str, reason: str, error: Optional[str] = None) -> Result:
        """Record the outcome. A publication counts only once its row is written; any other outcome keeps its own cause."""
        result, published = self.result, outcome == "published"
        result["refused"] = outcome == "refused"
        if not published:
            result.update(check=reason, error=error)
        recorded = self.steps.record(result, outcome=outcome, reason=reason, row_id=self.receipt_id if published else None,
                                     direct=self._evidence(core.CONFIRMED if published else self.settles))
        if recorded:
            return result
        if published:
            result.update(ok=False, published=False, check="unrecorded",
                          error=f"Pull request #{result['change_id']} ({result['url']}) is open at the verified commit, but the "
                                "Decision Trail could not record it, so it does not count as published. Publish again to "
                                "confirm it: no second one is requested.")
        else:
            result["error"] = f"{error} The Decision Trail could not record this outcome."
        return result

    def _stop(self, stop: core.Stop) -> Result:
        return self.finish("error" if stop.failed or self.result["pushed"] else "refused", stop.check, stop.reason)

    def _unrecorded(self, kept: str) -> Result:
        return self._stop(core.Stop("unrecorded", f"The Decision Trail cannot record this publication, so {kept}. Publish again "
                                                  "once it can."))

    # --- writes ------------------------------------------------------------------------------------------------------

    def _look(self, branch: str) -> tuple[str, Optional[str]]:
        return lookup_remote_branch(self.req.cwd, self.req.destination, branch, LOOKUP_TIMEOUT_S)

    def _push(self, earlier: Optional[core.Push], *, resumed: bool) -> Optional[Result]:
        state, tip = (core.UNKNOWN, None) if earlier is None else self._look(self.req.branch)
        step = core.push_step(earlier, self.terms, state, tip)
        if isinstance(step, core.Stop):
            return self._stop(step)
        if not step:
            return None
        blocked = self._open_change_stop(None) if resumed else None  # a refusal after the push could not undo it
        if blocked is not None:
            return self._stop(blocked._replace(reason=f"{blocked.reason} Nothing was pushed."))
        if not self._announce(core.PUSH):
            return self._unrecorded("nothing was pushed")
        stop = self.steps.push(self.finish, self._push_failed)
        if stop is None:
            self.settles = core.PUSHED
        return stop

    def _push_failed(self, pushed: Pushed) -> None:
        self.settles = core.PUSH_REFUSED if pushed.refused or pushed.unsent else core.UNSETTLED

    def _open_change_stop(self, base: Optional[str]) -> Optional[core.Stop]:
        return core.listing_stop(self._listed("open", _LIST_FIELDS), self.req.branch, base)

    def _recheck(self, *, resumed: bool) -> Optional[Result]:
        """The remote right before the creation is requested. Only a resumed publication lists the pull requests: a first
        one leaves a duplicate to the forge, which refuses it."""
        stop = core.create_stop(self.terms, self._look(self.req.branch), self._look(self.req.base)[0])
        if stop is None and resumed:
            stop = self._open_change_stop(self.req.base)
        return None if stop is None else self._stop(stop)

    def _create(self) -> Result:
        self.receipt_id, self.link = new_decision_id(), secrets.token_hex(16)
        if not self._announce(core.CREATE):
            return self._unrecorded("no pull request was requested")
        self.settles = core.UNSETTLED
        created, cause = _request_pr(self.req, core.outgoing_body(self.req.body, self.link))
        refused = cause is not None and cause[0] in NOT_OPENED
        if created is not None and not refused:
            self.change_id = core.created_number(created.stdout or "", self.req.host, self.req.repo)
        if self.change_id is None:
            if not refused and created is not None and core.names_address(created.stdout or ""):
                self.settles = core.MISNAMED
            return self._not_created(cause, refused)
        self.result["created"] = True
        self.settles = core.CREATED  # the outcome row repeats the number, in case this one is lost
        self._note(core.CREATED)
        return self._confirm()

    def _not_created(self, cause: Optional[Cause], refused: bool) -> Result:
        if cause is None:
            self.result["created"] = True
            return self.finish("error", "readback_failed", "gh pr create succeeded but named no pull request of this repository, "
                                                           "so none can be confirmed as the one it opened.")
        if refused:
            self.settles = core.NOT_OPENED
        return self.finish("error", "create_failed", create_failed_error(
            cause, github=True, repo=self.req.repo, base=self.req.base, remote=self.req.remote, branch=self.req.branch))

    # --- confirmation -----------------------------------------------------------------------------------------------

    def _continue(self, earlier: core.Creation) -> Result:
        """Confirm the pull request an earlier call opened. Nothing is written to the remote, so neither ``pushed`` nor
        ``created`` is claimed; one that has its receipt gets no other row and no further cleanup."""
        self.attempt_id, self.receipt_id, self.change_id = earlier.attempt_id, earlier.receipt_id, earlier.change_id
        self.recovered, self.sent, self.link = True, [core.CREATE], earlier.link
        if earlier.change_id is None:
            assert earlier.link is not None
            found = core.linked_change(self._listed("all", f"{_LIST_FIELDS},body"), earlier.link, self.req.body,
                                       self.req.branch, self.req.base)
            return self._stop(found) if isinstance(found, core.Stop) else self._confirm(linked=found)
        if earlier.state != core.CONFIRMED:
            self.settles = core.CREATED
        return self._confirm(settled=earlier.state == core.CONFIRMED)

    def _confirm(self, *, settled: bool = False, linked: Optional[int] = None) -> Result:
        """``linked``: the number that only the marker of the request gives. It is kept once everything about it agrees."""
        req, result, number = self.req, self.result, linked or self.change_id
        assert number is not None
        opened = f"pull request #{number} was opened" if self.recovered else "gh pr create succeeded"
        live, detail = self._read(["pr", "view", str(number), "--json", _SOURCE_FIELDS],  # gh joins both lists
                                  f"{_READ_FIELDS},body" if linked else _READ_FIELDS)
        if not isinstance(live, dict):
            return self.finish("error", "readback_failed", f"{opened} but live PR readback failed: {detail}")
        problem = core.readback_problem(live, number, host=req.host, repo=req.repo, branch=req.branch, base=req.base,
                                        head_sha=req.sha, draft=req.draft)
        if problem is None and linked and not core.carries_link(live.get("body"), str(self.link), req.body):
            problem = "it does not carry the marker of this request any more"
        result.update(change_id=number, url=str(live.get("url") or "") or None, state=live.get("state"),
                      draft=bool(live.get("isDraft")))
        if problem is not None:
            return self.finish("error", "readback_mismatch", f"live PR does not match the verified publish ({problem})")
        self.change_id = number
        if settled:
            result.update(ok=True, published=True)
            return result
        return self.steps.confirmed(self.finish)

    def _listed(self, state: str, fields: str) -> Optional[list[dict[str, Any]]]:
        """The pull requests of the branch in ``state``; ``None`` unless all could be read and Git accepts every name in
        them."""
        listed = self._read(["pr", "list", "--head", self.req.branch, "--state", state, "--limit", str(core.LIST_LIMIT + 1)],
                            fields)[0]
        names = core.names_to_check(listed, self.req.branch, self.req.base)
        if names is None:
            return None
        try:
            for name in names:
                validate_git_ref_name(self.req.cwd, name, "branch", run_git=_facade._run_git)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        return list(listed)

    def _read(self, args: list[str], fields: str) -> tuple[Any, str]:
        """``(JSON, "")``, or ``(None, why it could not be read)``."""
        try:
            proc = _facade._run_gh([*args, "--repo", gh_repo_arg(self.req.repo, self.req.host), "--json", fields],
                                   **gh_call_kwargs(self.req.host, timeout=30))
            if proc.returncode == 0:
                return json.loads(proc.stdout or ""), "invalid JSON"
            return None, (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return None, str(exc)


def _request_pr(req: DirectRequest, body: str) -> tuple[Optional[subprocess.CompletedProcess[str]], Optional[Cause]]:
    """``(what gh pr create returned, why it failed)``: no result when it returned none, no cause when it succeeded."""
    tmp_path: Optional[str] = None
    try:
        try:
            fd, tmp_path = _facade.tempfile.mkstemp(prefix="factonio-pr-body-", suffix=".md")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body)
            args = [
                "pr", "create", "--repo", gh_repo_arg(req.repo, req.host), "--base", req.base, "--head", req.branch,
                "--title", req.title, "--body-file", tmp_path,
            ]
        except (OSError, ValueError):
            return None, ("not_prepared", None)
        if req.draft:
            args.append("--draft")
        created = _facade._run_gh(args, **gh_call_kwargs(req.host, timeout=60))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return None, raised_cause(exc)
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:  # never masks what became of the pushed branch
                pass
    if created.returncode == 0:
        return created, None
    return created, core.creation_cause(created.returncode, created.stdout or "", created.stderr or "")
