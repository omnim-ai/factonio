"""Shared git / GitHub fixtures for the Repository, PR gate, publish and stacked-PR test suites.

Thin builders only: fake `gh` stand-ins, real-git temp repositories under an isolated home, and Kanban / trail
readers. Every caller wraps them in `tests._env.isolated_hermes_home()`.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import unittest
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Callable, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, write_spec

HEAD_SHA = "a" * 40
SHA = "ab" * 20
SHA256 = "cd" * 32
TWO_VENDORS = ["anthropic/claude-opus-4-6", "openai/gpt-5"]


@contextlib.contextmanager
def auto_policy_gate() -> Iterator[None]:
    """Run `factonio_land_change` / `factonio_publish_change` handlers as under an explicit `auto` policy (no `ask` escalation
    token needed), for tests that exercise the domain behind the tool; the worker-profile refusal still applies."""
    with contextlib.ExitStack() as stack:
        for path in ("entrypoints.agent_tools.effective_tool_policy", "orchestrator.delivery.resolve_merge_policy",
                     "repos.publish_merge.resolve_merge_policy"):
            stack.enter_context(mock.patch(f"factonio.{path}", return_value="auto"))
        yield


# ---------------------------------------------------------------------------
# Fake `gh`
# ---------------------------------------------------------------------------


def _proc(stdout: str = "", rc: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["gh"], returncode=rc, stdout=stdout, stderr=stderr)


def _check(name: str, conclusion: Optional[str] = "SUCCESS", status: str = "COMPLETED") -> dict:
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion}


def _status(context: str, state: str = "SUCCESS") -> dict:
    return {"__typename": "StatusContext", "context": context, "state": state}


def _conn(nodes: list) -> dict:
    return {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}


def _thread(tid: str, *, resolved: bool = False, body: str = "Please fix", line: Optional[int] = 10,
            original_line: Optional[int] = None, path: str = "src/app.py") -> dict:
    return {
        "id": tid,
        "isResolved": resolved,
        "path": path,
        "line": line,
        "originalLine": original_line,
        "comments": {"nodes": [{"author": {"login": "reviewer"}, "body": body, "createdAt": "2026-11-20T10:00:00Z"}]},
    }


def _page(nodes: list, cursor: Optional[str] = None) -> dict:
    return {"pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}, "nodes": nodes}


def _pr(*, thread_pages: Optional[list[dict]] = None, context_pages: Optional[list[dict]] = None,
        rollup_state: Optional[str] = "SUCCESS", **fields: Any) -> dict:
    """Return a PR fixture: base fields + paged threads/contexts consumed by `FakeGh`."""
    pr = {
        "number": 12,
        "url": "https://github.com/acme/sample/pull/12",
        "title": "Add retries",
        "state": "OPEN",
        "isDraft": False,
        "headRefName": "feat/retries",
        "headRefOid": HEAD_SHA,
        "baseRefName": "main",
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "reviewDecision": "APPROVED",
    }
    pr.update(fields)
    return {
        "pr": pr,
        "thread_pages": thread_pages if thread_pages is not None else [_page([])],
        "context_pages": context_pages if context_pages is not None else [_page([_check("ci")])],
        "rollup_state": rollup_state,
    }


class FakeGh:
    """Stand-in for `factonio.repos._run_gh` that serves paginated GraphQL and merge/readback calls."""

    def __init__(self, fixture: dict, *, merge_rc: int = 0, readback: Any = None) -> None:
        self.fixture = fixture
        self.merge_rc = merge_rc
        self.readback = readback
        self.calls: list[list[str]] = []

    @staticmethod
    def _fields(args: list[str]) -> dict[str, str]:
        out = {}
        for i, a in enumerate(args):
            if a in ("-f", "-F") and i + 1 < len(args):
                k, _, v = args[i + 1].partition("=")
                out[k] = v
        return out

    def _pager(self, pages: list[dict], cursor: Optional[str]) -> dict:
        if not cursor:
            return pages[0]
        idx = int(cursor.rsplit("-", 1)[1])
        return pages[idx]

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append(list(args))
        if args[:2] == ["api", "graphql"]:
            f = self._fields(args)
            assert f["owner"] == "acme" and f["name"] == "sample", f
            assert "reviewThreads" in f["query"] and "statusCheckRollup" in f["query"]
            fx = self.fixture
            pr = dict(fx["pr"])
            pr["reviewThreads"] = self._pager(fx["thread_pages"], f.get("threadsCursor"))
            rollup = None
            if fx["rollup_state"] is not None or fx["context_pages"]:
                rollup = {"state": fx["rollup_state"], "contexts": self._pager(fx["context_pages"], f.get("contextsCursor"))}
            pr["commits"] = {"nodes": [{"commit": {"oid": pr["headRefOid"], "statusCheckRollup": rollup}}]}
            return _proc(json.dumps({"data": {"repository": {"pullRequest": pr}}}))
        if args[:2] == ["pr", "merge"]:
            return _proc("", rc=self.merge_rc, stderr="merge failed" if self.merge_rc else "")
        if args[:2] == ["pr", "view"]:
            if isinstance(self.readback, subprocess.CompletedProcess):
                return self.readback
            return _proc(json.dumps(self.readback))
        raise AssertionError(f"unexpected gh call {args}")


def _pr_node(
    number: int = 12,
    *,
    head_branch: str = "feat/x",
    head_sha: str = HEAD_SHA,
    base_branch: str = "main",
    contexts: Optional[list] = None,
    rollup_state: Optional[str] = "SUCCESS",
    threads: Optional[list] = None,
    history: Optional[list] = None,
    **fields: Any,
) -> dict:
    """A complete single-page GraphQL `pullRequest` node, served per PR number by `Gh`."""
    node = {
        "number": number,
        "url": f"https://github.com/acme/sample/pull/{number}",
        "title": f"PR {number}",
        "state": "OPEN",
        "isDraft": False,
        "headRefName": head_branch,
        "headRefOid": head_sha,
        "baseRefName": base_branch,
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "reviewDecision": "APPROVED",
        "reviewThreads": _conn(threads or []),
        "commits": {"nodes": [{"commit": {"oid": head_sha, "statusCheckRollup": {
            "state": rollup_state,
            "contexts": _conn(contexts if contexts is not None else [_check("ci")]),
        }}}]},
    }
    if history is not None:
        node["commitHistory"] = {"nodes": [
            {"commit": {"oid": oid, "statusCheckRollup": ({"state": st} if st else None)}} for oid, st in history
        ]}
    node.update(fields)
    return node


class Gh:
    """Fake `gh`: GraphQL gate per PR number (or a scripted response list), merge and readback."""

    def __init__(self, prs: Optional[dict[int, dict]] = None, *, script: Optional[list] = None,
                 views: Optional[dict[int, dict]] = None) -> None:
        self.prs = prs or {}
        self.script = list(script or [])
        self.views = views or {}
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append(list(args))
        if args[:2] == ["api", "graphql"]:
            if self.script:
                item = self.script.pop(0)
                if isinstance(item, BaseException):
                    raise item
                return item
            number = next(int(a.split("=", 1)[1]) for a in args if a.startswith("number="))
            if number not in self.prs:
                return _proc(json.dumps({"data": {"repository": {"pullRequest": None}}}))
            repo = {"pullRequest": self.prs[number], "defaultBranchRef": {"name": "main"}}
            return _proc(json.dumps({"data": {"repository": repo}}))
        if args[:2] == ["pr", "merge"]:
            return _proc("")
        if args[:2] == ["pr", "view"]:
            return _proc(json.dumps(self.views[int(args[2])]))
        raise AssertionError(f"unexpected gh call {args}")

    def graphql_calls(self) -> int:
        return sum(1 for c in self.calls if c[:2] == ["api", "graphql"])


class PublishGh:
    """Fake `gh` for `pr create` / `pr view`; snapshots the --body-file content during the call."""

    def __init__(self, *, head: Optional[str] = None, base: str = "main", number: int = 42,
                 create_rc: int = 0, view_rc: int = 0, view_stdout: Optional[str] = None) -> None:
        self.head = head
        self.base = base
        self.number = number
        self.create_rc = create_rc
        self.view_rc = view_rc
        self.view_stdout = view_stdout
        self.calls: list[list[str]] = []
        self.body_path: Optional[str] = None
        self.body_text: Optional[str] = None
        self.draft = False

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append(list(args))
        if args[:2] == ["pr", "list"]:
            return _proc(json.dumps([self.live()] if self.body_path and not self.create_rc else []))
        if args[:2] == ["pr", "create"]:
            self.branch = args[args.index("--head") + 1]
            self.body_path = args[args.index("--body-file") + 1]
            self.body_text = Path(self.body_path).read_text(encoding="utf-8")
            self.draft = "--draft" in args
            if self.create_rc:
                return _proc("", rc=self.create_rc, stderr=f"pull request create failed: GraphQL: No commits between "
                             f"{self.base} and feat/x (createPullRequest)\n")
            return _proc(f"https://github.com/acme/sample/pull/{self.number}\n")
        if args[:2] == ["pr", "view"]:
            if self.view_rc:
                return _proc("", rc=self.view_rc, stderr="not found")
            if self.view_stdout is not None:
                return _proc(self.view_stdout)
            return _proc(json.dumps(self.live()))
        raise AssertionError(f"unexpected gh call {args}")

    def live(self) -> dict[str, Any]:
        return dict(number=self.number, url=f"https://github.com/acme/sample/pull/{self.number}", headRefOid=self.head,
                    baseRefName=self.base, state="OPEN", isDraft=self.draft, headRefName=self.branch, body=self.body_text,
                    headRepository={"nameWithOwner": "acme/sample"}, isCrossRepository=False)


# ---------------------------------------------------------------------------
# Real-git fixtures
# ---------------------------------------------------------------------------


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc.stdout.strip()


def _git_env() -> contextlib.AbstractContextManager:
    return mock.patch.dict(os.environ, {
        "GIT_AUTHOR_NAME": "Factonio Test", "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Factonio Test", "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_CONFIG_NOSYSTEM": "1",
    })


def _commit(repo: Path, files: dict[str, str], msg: str) -> str:
    for name, content in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _make_origin(home: Path) -> tuple[Path, Path, Path]:
    """Bare origin + operator clone (registered) + upstream clone (simulates GitHub merges)."""
    origin = home / "origin.git"
    _git(home, "init", "-q", "--bare", "-b", "main", str(origin))
    seed = home / "seed"
    _git(home, "clone", "-q", str(origin), str(seed))
    _git(seed, "symbolic-ref", "HEAD", "refs/heads/main")
    _commit(seed, {"a.txt": "a\n", "b.txt": "b\n"}, "init")
    _git(seed, "push", "-q", "origin", "main")
    local = home / "dev" / "sample"
    local.parent.mkdir(parents=True, exist_ok=True)
    _git(home, "clone", "-q", str(origin), str(local))
    return origin, local, seed


class Repo:
    """Bare origin + upstream `seed` clone + registered operator clone with a pushed `feat/x` branch."""

    def __init__(self, home: Path) -> None:
        self.origin = home / "origin.git"
        _git(home, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.seed = home / "seed"
        _git(home, "clone", "-q", str(self.origin), str(self.seed))
        _git(self.seed, "symbolic-ref", "HEAD", "refs/heads/main")
        _commit(self.seed, {"a.txt": "a\n", "b.txt": "b\n", ".github/workflows/ci.yml": "on: push\n"}, "init")
        _git(self.seed, "push", "-q", "origin", "main")
        _git(self.seed, "checkout", "-q", "-b", "feat/x")
        self.head = _commit(self.seed, {"a.txt": "a\nfeature\n"}, "feature")
        _git(self.seed, "push", "-q", "origin", "feat/x")
        _git(self.seed, "checkout", "-q", "main")
        self.local = home / "dev" / "sample"
        self.local.parent.mkdir(parents=True, exist_ok=True)
        _git(home, "clone", "-q", str(self.origin), str(self.local))

    def trunk(self, files: dict[str, str]) -> None:
        _git(self.seed, "checkout", "-q", "main")
        _commit(self.seed, files, "trunk")
        _git(self.seed, "push", "-q", "origin", "main")

    def register(self) -> None:
        from factonio.repos import add_repo

        add_repo("acme/sample", local_path=str(self.local), clone=False, inspect_remote=False)


class PublishFixture:
    """Bare `origin` + registered operator clone `local` with an unpublished `feat/x` branch, locally verified against
    ``verified_base`` (``None``: never verified)."""

    def __init__(self, home: Path, verified_base: Optional[str] = "main") -> None:
        self.origin = home / "origin.git"
        _git(home, "init", "-q", "--bare", "-b", "main", str(self.origin))
        seed = home / "seed"
        _git(home, "clone", "-q", str(self.origin), str(seed))
        _git(seed, "symbolic-ref", "HEAD", "refs/heads/main")
        self.base_sha = _commit(seed, {"README": "hello\n"}, "init")
        _git(seed, "push", "-q", "origin", "main")
        self.local = home / "dev" / "sample"
        self.local.parent.mkdir(parents=True, exist_ok=True)
        _git(home, "clone", "-q", str(self.origin), str(self.local))
        _git(self.local, "checkout", "-q", "-b", "feat/x")
        self.sha = _commit(self.local, {"x.txt": "x\n"}, "feat x")
        _git(self.local, "checkout", "-q", "main")

        from factonio.repos import add_repo

        add_repo("acme/sample", local_path=str(self.local), clone=False, inspect_remote=False)
        if verified_base is not None:
            self.verify(verified_base)

    def verify(self, base: str = "main", *, branch: str = "feat/x", sha: Optional[str] = None) -> list[str]:
        """Record a passing local verification (done Code + Behavior Check cards) for ``branch`` at ``sha``."""
        return seed_local_verification("acme/sample", branch, sha or self.sha, base)

    def origin_ref(self, branch: str) -> Optional[str]:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
            cwd=str(self.origin), capture_output=True, text=True, check=False,
        )
        return proc.stdout.strip() or None


# ---------------------------------------------------------------------------
# Registry, Kanban and trail helpers
# ---------------------------------------------------------------------------


def _register(home: Path, spec: str = "acme/svc", *, git_repo: bool = False, specs: tuple[str, ...] = (),
              **kw: Any) -> Path:
    """Register `spec` with a stub (or, with ``git_repo``, a real) checkout under ``home/dev``; return its path. Each
    Workstream in ``specs`` gets its `spec.md` (`write_spec`) for the valid Verify rounds it requests."""
    from factonio.repos import add_repo

    if git_repo:
        from tests._harness_fixtures import _make_repo

        local = _make_repo(home / "dev", spec.split("/")[1])
    else:
        local = home / "dev" / spec.split("/")[1]
        (local / ".git").mkdir(parents=True, exist_ok=True)
    add_repo(spec, local_path=str(local), clone=False, inspect_remote=False, **kw)
    write_spec(*specs, repository=spec)
    return local


def _store(home: Path) -> dict[str, Any]:
    return json.loads((home / "plugin-data" / "factonio" / "repos.json").read_text(encoding="utf-8"))


def _set_repo_field(slug: str, **fields: Any) -> None:
    """Write raw (unvalidated) fields into a registered Repository, bypassing `update_repo`."""
    from factonio.config.config import list_repos, save_repos_store

    repos = list_repos()
    repos[slug].update(fields)
    save_repos_store(repos)


@contextlib.contextmanager
def interrupted_listing(root: Path, act: Callable[[], Any], at: Optional[int] = None) -> Iterator[list[Any]]:
    """Run ``act`` (which may raise) just before the ``at``-th listing of a directory now at or below ``root``, by whatever
    path or descriptor, or before every one; yields those listings."""
    inside = {(st.st_dev, st.st_ino) for st in (os.stat(path) for path in (root, *root.rglob("*"))) if stat.S_ISDIR(st.st_mode)}
    real, seen = os.scandir, list[Any]()

    def scandir(path: Any = ".") -> Any:
        st = os.stat(path)
        if (st.st_dev, st.st_ino) in inside:
            seen.append(path)
            if at in (None, len(seen)):
                act()
        return real(path)

    with mock.patch.object(os, "scandir", side_effect=scandir):
        yield seen


def _get_task(task_id: str):
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        task = kb.get_task(conn, task_id)
    assert task is not None
    return task


def _no_plugin_scan() -> contextlib.AbstractContextManager:
    """Completing a Card fires a lifecycle hook, and the first hook in a fresh home makes Hermes scan and load every
    bundled plugin (most of a small test's time). A home with no `config.yaml` enables no plugin, so skip the scan."""
    enabled = (Path(os.environ["HERMES_HOME"]) / "config.yaml").exists()
    return contextlib.nullcontext() if enabled else mock.patch.dict(os.environ, {"HERMES_SAFE_MODE": "1"})


def _complete(task_id: str, verdict: Optional[str], *, check: bool = False, **meta: Any) -> None:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    if check:
        assert verdict is not None
        seed_check(_get_task(task_id).tenant, task_id, verdict, **meta)
    metadata = dict(meta) if verdict is None else {"verdict": verdict, **meta}
    with _no_plugin_scan(), connect_closing() as conn:
        if "outcome" in metadata:
            row = conn.execute("SELECT *, tenant AS workstream, rowid AS seq FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row and "factonio:assess" in (row["skills"] or ""):
                run = conn.execute("SELECT coalesce(max(id), 0)+1 FROM task_runs").fetchone()[0]
                seed_assessment(dict(row, current_run_id=run), metadata)
        assert kb.complete_task(conn, task_id, summary=f"verdict {verdict}", metadata=metadata), task_id


def definition(*ids: str, dependencies: dict[str, list[str]] | None = None, **fields: Any) -> dict[str, Any]:
    """One public promise per delivery. Tests vary the facts, never reconstruct them from a view."""
    names = ids or ("count",)
    return {"schema_version": 1, "title": "Count", "has_ui": False,
            "units": [{"id": slug, "title": slug.capitalize(), "depends_on": (dependencies or {}).get(slug, [])}
                      for slug in names],
            "criteria": [{"id": f"{slug}-one", "kind": "local", "outcome": f"{slug.capitalize()} is one.",
                          "scope": {"units": [slug]}, "checks": [f"{slug} --check"],
                          "cases": [{"start": "Empty.", "action": "Add one.", "expected": "Count is one."}]}
                         for slug in names],
            "non_goals": ["No export."], "approach": "Design note A.", **fields}


def complete_define(stream: str, card: str, *, example: bool = False, seeded: dict[str, Any] | None = None,
                    **meta: Any) -> None:
    """Run the live handoff, or record the supplied definition for a historic SQL fixture."""
    from factonio import ledger
    from factonio.config.config import run_data_dir
    from factonio.ledger.plans import governing_plan
    from factonio.orchestrator.define_guardrails import load_define_card, read_handoff_state, define_handoff_failures
    from factonio.orchestrator.plan_submission import record_plan
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    request = governing_plan(ledger.read(stream))
    folder = run_data_dir(stream)
    if seeded is not None:
        from factonio.config.config import live_plan_approval
        from factonio.ledger.plans import submit
        from factonio.orchestrator.plan_submission import publish_views, submission_data
        from factonio.verification.definition import decode_definition
        from tests._env import record_start

        if request.card_id != card or request.direct:
            record_start(stream, request.origin.data["repository"] if request.origin else None, define=card)
            request = governing_plan(ledger.read(stream))
        assert request.origin and request.request
        text = json.dumps(seeded)
        checked = decode_definition(text.encode())
        (folder / "definition.json").write_text(text)
        policy = live_plan_approval(request.origin.data["repo"]).policy
        data = submission_data(stream, request.request.id, card, 1, text, checked, policy)
        ledger.append(stream, lambda events: submit(events, data))
        publish_views(stream, data["documents"])
        return
    if request.card_id == card and not request.direct and (define := load_define_card(card)):
        if example:
            draft = definition(has_ui=meta.get("has_ui", False))
            (folder / "definition.json").write_text(json.dumps(draft))
        scenarios = folder / "holdout"
        scenarios.mkdir(exist_ok=True)
        (scenarios / "move.md").write_text("Check the expected outcome.")
        with connect_closing() as conn:
            assert kb.claim_task(conn, card) is not None
            run = kb.get_task(conn, card).current_run_id
        state = read_handoff_state(define)
        failures = define_handoff_failures(define, state)
        assert not failures, failures
        if define.mode != "investigate" and define.arena != "candidate":
            record_plan(define, state, run)
    _complete(card, None, **meta)


def seed_checks(workstream: str, evidence: dict[str, Any], *, repo_slug: str = "acme-sample", card_id: str = "",
                why: str = "Mechanical Verification") -> dict[str, Any]:
    from factonio.ledger import checks
    return checks.summary(checks.record(workstream, evidence, slug=repo_slug, card=card_id, why=why))


def seed_plan(stream: str, draft: dict[str, Any], *, repository: str = "acme/api", card: str = "t_def") -> Path:
    """Record a historic Define handoff and return the kept Specification for failed-read cases."""
    from factonio import ledger
    from factonio.config.config import contract_version_path
    from factonio.ledger.plans import governing_plan
    from tests._env import record_start

    if not governing_plan(ledger.read(stream)).origin:
        record_start(stream, repository, define=card)
    complete_define(stream, card, seeded=draft)
    event = governing_plan(ledger.read(stream)).submission
    assert event
    return contract_version_path(stream, event.data["documents"]["spec.md"])


def seed_mode(stream: str, mode: str, card: str, repository: str = "acme/api") -> None:
    from factonio.orchestrator.run_documents import record_request

    record_request(stream, None, repo=repository.replace("/", "-"), repository=repository, mode=mode,
                   request="Check the latency.", title=stream, skip_define=False, card_id=card)


def seed_report(stream: str, card: str) -> None:
    from factonio import ledger
    from factonio.ledger.observations import handoff

    ledger.append(stream, lambda events: handoff(events, dict(kind="report", card_id=card, root_cause="Latency.")))


def seed_design(card: str) -> None:
    from factonio.orchestrator.plan_design import record_design
    from unittest.mock import patch
    from factonio.orchestrator import plan_design

    read = plan_design.read_task_row
    def assigned(*args: Any) -> Any:
        return dict(read(*args) or {}, current_run_id=1)
    with patch.object(plan_design, "read_task_row", assigned):
        record_design(card, 1)


def seed_assessment(card: dict[str, Any], metadata: dict[str, Any], *, events: list[Any] | None = None) -> None:
    from factonio.ledger.observations import assessment_assignments, handoff
    from factonio.verification.retry_assessment import assessment_data, ledger_open_code_ids, parse_repeated_blockers
    from factonio.verification.review_correction import assessment_stamps

    def report(rows: list[Any]) -> list[Any]:
        assignment = assessment_assignments(rows).get(card["id"])
        if not assignment:  # in-memory fixtures that do not spawn a Card
            body = card["body"]
            repo, _, unit = assessment_stamps(body)
            assignment = dict(repository=repo, unit=unit, open_ids=ledger_open_code_ids(body),
                              builds=[s.split("`")[1] for s in body.splitlines() if s.startswith("- Previous Build Card: `")],
                              repeated=parse_repeated_blockers(body))
        from factonio.verification.retry_assessment import assessment_handoff_failures
        failures = assessment_handoff_failures(metadata, assignment["open_ids"])
        if failures:
            raise ValueError("; ".join(failures))
        return handoff(rows, {**assignment, **assessment_data(card, metadata, [])})

    _record(card["workstream"], events, report)


def seed_build(stream: str, card: str, unit: str | None, *, repository: str, created: int, seq: int,
               handoff: dict[str, Any] | None = None, review: Any = None, events: list[Any] | None = None,
               decision: str | None = None, kind: str = "build", seed_branch: str | None = None,
               mandatory: tuple[str, ...] = (), sources: dict[str, Any] | None = None) -> None:
    """Record delivery at the point a fixture creates the Card. A later call can hand over a real spawn.
    Pure tests supply a list instead of writing to a home. No report means no result."""
    from factonio import ledger
    from factonio.ledger.builds import UnitBuilds, admit, builds, report
    from factonio.verification.panel import BuildCharge

    def start(rows: list[Any]) -> list[Any]:
        groups = builds(rows)
        if any(a.card_id == card for group in groups.values() for a in group.attempts):
            return []
        prior = groups.get(unit, UnitBuilds()).ordinary
        charge = review if review is not None else BuildCharge("no_pass" if prior else "first_build")
        facts = dict(repo=repository, slug=repository, base="main", kind=kind, decision_id=decision,
                     seed_branch=seed_branch, mandatory=list(mandatory), sources=sources or {},
                     reason=charge.reason, charge=charge.retries if kind == "build" else 0, check_ids=list(charge.check_ids))
        writes = admit(rows, unit=unit, board="fixture", facts=facts, automatic=False)
        receipt = dict(build_card_id=card, created_at=created, seq=seq)
        return [*writes, ledger.New("action.settled", "system", dict(result=receipt, outcome="done"), cause=ledger.PREVIOUS)]

    _record(stream, events, start)
    if handoff is not None:
        branch = None if handoff.get("pr_number") else "fixture-" + card
        data = dict(head=handoff.get("head_sha", HEAD_SHA), branch=handoff.get("branch", branch),
                    base=handoff.get("base_branch", "main"), change_id=handoff.get("pr_number"),
                    corrections=handoff.get("corrections") or [])
        data.update({k: handoff[k] for k in ("published_pr", "pr_url") if k in handoff})
        _record(stream, events, lambda rows: report(rows, card, data, closed=False))


@contextlib.contextmanager
def build_worker(card: str) -> Iterator[None]:
    """Bind the Build's run for fixtures that insert their own task_runs row after handoff."""
    import sqlite3
    from factonio.foundation.store_kanban import resolve_kanban_db_path

    with contextlib.closing(sqlite3.connect(resolve_kanban_db_path())) as db:
        row = db.execute("SELECT current_run_id FROM tasks WHERE id=? AND skills LIKE '%factonio:build%'", (card,)).fetchone()
        if not row:
            yield
            return
        run = row[0] or db.execute("SELECT coalesce(max(id), 0)+1 FROM task_runs").fetchone()[0]
        with db:
            db.execute("UPDATE tasks SET current_run_id=? WHERE id=?", (run, card))
        try:
            with mock.patch.dict(os.environ, HERMES_KANBAN_TASK=card, HERMES_KANBAN_RUN_ID=str(run)):
                yield
        finally:
            with db:
                db.execute("UPDATE tasks SET current_run_id=? WHERE id=?", (row[0], card))


def handoff_build(card: str, meta: dict[str, Any]) -> None:
    from factonio.entrypoints.agent_tools_verify_handoff import record_build
    with build_worker(card):
        record_build(card, meta)


def complete_build(stream: str, card: str, **meta: Any) -> None:
    """Hand over a real spawn before completing its Card."""
    from factonio.verification.review_correction import parse_mandatory_findings

    task = _get_task(card)
    assert task.tenant == stream
    if owed := parse_mandatory_findings(task.body):
        meta.setdefault("corrections", [{"finding_ids": owed, "scope": "input check", "proof": "regression passed"}])
    handoff_build(card, meta)
    _complete(card, None, **meta)


def _previous(events: list[Any]) -> dict[str | None, Any]:
    from factonio.ledger.builds import builds

    return {unit: dict(group.ordinary[-1].delivery.data["result"], id=group.ordinary[-1].card_id)
            for unit, group in builds(events).items() if group.ordinary}


def _build_handoff(last: Any, entry: Any) -> Any:
    from factonio.verification.panel import parse_json_dict

    meta = parse_json_dict(last.get("metadata")) if isinstance(last, dict) else {}
    if entry and meta:
        from factonio.entrypoints.agent_tools_verify_handoff import _delivered
        h = _delivered(meta, dict(entry, base="main"))
        meta = dict(meta, pr_number=h["change_id"], head_sha=h["head"], branch=h["branch"], base_branch=h["base"])
    return meta if meta.get("head_sha") or meta.get("pr_number") else None


def _report_until(histories: dict, pending: dict, persist: bool, stream: str, at: float | None = None) -> None:
    """Place timed check handoffs before the next Card or, if still outstanding, at the end."""
    from factonio import ledger

    due = sorted((end, cid) for cid, (_, end) in pending[stream].items() if at is None or end <= at)
    for _, cid in due:
        report, _ = pending[stream].pop(cid)
        seed_check(stream, cid, events=None if persist else histories[stream], **report)
    if due and persist:
        histories[stream] = ledger.read(stream)


def _start_named_review(card: dict[str, Any], histories: dict[str, list[Any]], persist: bool, stream: str, repository: str) -> None:
    """The review a fixture describes outright on its first Card, instead of leaving it to the Cards around it."""
    from factonio import ledger

    if review := card.get("review_start"):
        review = dict(review)
        attempts = review.pop("specialist_attempts", [])
        record = seed_panel if "code" in review else seed_review
        events = None if persist else histories[stream]
        record(stream, repository=repository, events=events, **review)
        for i, (cid, report) in enumerate(attempts):
            if i:
                from factonio.verification.review_record import reviews
                from tests.test_specialist_attempts import rerun
                current = reviews(ledger.read(stream) if persist else histories[stream])[review["unit"]][-1]
                rerun(current.roster["reviewers"][0]["id"], cid, of=current.row, repo=repository, change_id=review["change"], events=events)
            if report:
                seed_check(stream, cid, events=events, **report)
        if persist:
            histories[stream] = ledger.read(stream)


def build_records(tasks: list[dict[str, Any]], runs: dict[str, Any], *, charges: dict[str, Any] | None = None,
                  persist: bool = False, repository: str = "acme/api", records: Any = None, entry: Any = None) -> Any:
    """Admit fixtures in order. Only checks visible before each admission may determine its charge."""
    from factonio import ledger
    from factonio.ledger.builds import builds
    from factonio.verification.panel import classify_phase_from_card, parse_unit_slug
    from factonio.verification.panel_parts.stamps import selected_finding_ids
    from factonio.verification.panel import BuildCharge
    from factonio.verification.retry_charges import RetryRecords, admission_charge

    from factonio.verification.review_record import reviews, check_inputs
    from tests._finding_builds import review_group

    records = records or RetryRecords()
    histories = {name: ledger.read(name) if persist else [] for name in {t.get("workstream") or "" for t in tasks}}
    prior = {(name, key): last for name, rows in histories.items() for key, last in _previous(rows).items()}
    seen: dict[str, list[dict[str, Any]]] = {}
    pending: dict[str, dict[str, tuple[dict, float]]] = {name: {} for name in histories}

    for i, card in enumerate(tasks, 1):
        stream = card.get("workstream") or ""
        row = dict(card, seq=card.get("seq", i), created_at=card.get("created_at", 0))
        before = seen.setdefault(stream, [])
        _report_until(histories, pending, persist, stream, row["created_at"])
        _start_named_review(card, histories, persist, stream, repository)
        events = histories[stream]
        phase = classify_phase_from_card(row)
        unit = row["unit"] if "unit" in row else parse_unit_slug(row.get("body"))
        previous = prior.get((stream, unit))
        if (phase in ("verify-code", "verify-behavior") or row.get("reviewer")) and row.get("status") != "cancelled":
            known = {c.card for rs in reviews(events).values() for r in rs for c in (*r.checks, *r.specialists)}
            if row["id"] not in known:
                parent = next(iter(row.get("parents") or []), None) or (previous or {}).get("id")
                pending[stream].update(review_group(tasks, runs, i - 1, stream, unit, parent, repository, None if persist else events))
                if persist:
                    histories[stream] = ledger.read(stream)
        if phase == "build" and (str(row.get("status")).lower() != "cancelled" or runs.get(row["id"])):
            if persist and unit is None and "- Unit:" in row.get("body", ""):
                # Malformed Unit headers exercise display only: no such Build could pass admission.
                continue
            merge = card["id"] in records.merge_only
            cost = BuildCharge("merge_only") if merge else admission_charge(
                check_inputs(reviews(events), builds(events), before), runs, records, unit, previous, card.get("created_at", 2**31) or 0,
                bool(selected_finding_ids(card.get("body"))))
            if charges is not None:
                charges[card["id"]] = cost
            last = (runs.get(card["id"]) or [{}])[-1]
            handoff = _build_handoff(last, entry)
            owed = card.get("mandatory", ())
            sources = {fid: [c.report.id, r.opened.data["head"]] for r in reviews(events).get(unit, ())
                       for c in (*r.checks, *r.controlling) for fid in owed if c.report and fid.rsplit("#", 1)[0] == c.card}
            seed_build(stream, card["id"], unit, repository=card.get("repository", repository), created=row["created_at"], seq=row["seq"],
                       review=cost, events=None if persist else events, handoff=handoff,
                       seed_branch=card.get("seed_branch"), mandatory=owed, sources=card.get("sources", sources),
                       kind="merge_only" if merge else "build", decision=card.get("decision_id"))
            histories[stream] = ledger.read(stream) if persist else events
            if not merge:
                prior[stream, unit] = row
        before.append(row)
    for stream in pending:
        _report_until(histories, pending, persist, stream)
    return records._replace(histories={name: builds(events) for name, events in histories.items()},
                            rounds={name: reviews(events) for name, events in histories.items()})


def build_history(tasks: list[dict[str, Any]], runs: dict[str, Any], *, charges: dict[str, Any] | None = None,
                  persist: bool = False, repository: str = "acme/api", records: Any = None, **options: Any) -> dict[str, Any]:
    from factonio.verification.retry_charges import unit_retries

    tasks = [c for c in tasks or [] if isinstance(c, dict) and c.get("id")]
    runs = {k: v for k, v in (runs or {}).items() if isinstance(v, (tuple, list))}
    history = build_records(tasks, runs, charges=charges, persist=persist, repository=repository, records=records)
    return unit_retries(tasks, runs, history, **options)


def record_board(db: Path, stream: str, repository: str = "acme/api", *, starts: dict[str, dict[str, Any]] | None = None) -> None:
    """Record Builds and explicit review starts (keyed by the first check Card) in board order."""
    from factonio.foundation.store_kanban import query_workstream_cards

    status, tasks, runs = query_workstream_cards(db, workstream=stream)
    assert status == "ok"
    if starts:
        assert starts.keys() <= {t["id"] for t in tasks}
        for task in tasks:
            if task["id"] in starts:
                task["review_start"] = starts[task["id"]]
    build_history(tasks, runs, repository=repository, persist=True)


def delivery_history(cards: Any, merged: Any, planned: Any = None) -> Any:
    """In-memory admissions, handoffs and scoped landing receipts for pure closure tests."""
    from factonio.ledger.changes import landed_units
    from factonio.ledger.landings import Delivery
    from factonio.verification.panel import classify_phase_from_card, parse_unit_slug

    events: list[Any] = []
    for i, card in enumerate(cards or [], 1):
        if classify_phase_from_card(card) != "build" or card.get("status") in ("cancelled", "archived"):
            continue
        pr = card.get("pr") or {}
        unit = card.get("unit") or parse_unit_slug(card.get("body"))
        seed_build("test", str(card.get("id") or i), unit, repository=pr.get("repo") or "a/b", created=i, seq=i,
                   events=events, handoff={"pr_number": pr["number"]} if pr else None)
    receipts = [dict(repo_slug=r.get("repo"), seq=len(events) + 1,
                     evidence=dict(change_id=r.get("number")), card_id="", workstream="test")
                for r in merged or [] if isinstance(r, dict)]
    result = landed_units(events, receipts, [])
    required = tuple(f"u{i+1}" for i in range(planned)) if type(planned) is int and planned > 0 else ()
    return Delivery(result.units, required, result.waiting)


def known_workstream(workstream: str) -> None:
    """Give ``workstream`` the Trail entry its start records before its first Card: Cards of a Workstream without one
    leave its pause state unknown, so publish, land and restack refuse it."""
    from factonio import trail

    if not trail.query_decisions(workstream=workstream, limit=1):
        trail.record_transition("start_workstream", workstream=workstream, phase="build", why="seed", result="spawned",
                                evidence={"request": "seeded test Workstream"})


def seed_local_verification(repo: str, branch: str, sha: str, base: str = "main", *, verdict: str = "pass",
                            workstream: str = "t-pub") -> list[str]:
    """Done Code Check + Behavior Check cards stamped for the unpublished ``repo@branch`` at ``sha`` (``verdict``), in a
    `known_workstream`."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    known_workstream(workstream)
    body = f"- Repository: `{repo}`\n- Local branch target: `{branch}` (base=`{base}`, head=`{sha}`)\n"
    with connect_closing() as conn:
        ids = [kb.create_task(conn, title=f"[verify:{kind}] {repo}@{branch}", body=body, assignee="factonio",
                              tenant=workstream, skills=[f"factonio:verify-{kind}"]) for kind in ("code", "behavior")]
    seed_review(workstream, dict(zip(("code", "behavior"), ids, strict=True)), repository=repo, head=sha, base=base, branch=branch,
                verdicts={"code": verdict, "behavior": verdict})
    for task_id in ids:
        _complete(task_id, verdict)
    return ids


def _recorded_review(events: list[Any], cards: dict[str, str]) -> Any:
    from factonio.verification.review_record import reviews

    return next((r for history in reviews(events).values() for r in history if {c.card for c in r.checks} & set(cards.values())), None)


def seed_review(stream: str, cards: dict[str, str], *, repository: str, head: str, base: str = "main", branch: str | None = None,
                change: int | None = None, unit: str | None = None, build: str | None = None, round_id: str | None = None,
                verdicts: dict[str, str | None] | None = None, findings: dict[str, list[Any]] | None = None,
                prior: dict[str, dict[str, Any]] | None = None, events: list[Any] | None = None, **facts: Any) -> str:
    """Record a review that started with ``cards`` (``{"code": id, "behavior": id}``), then a handoff for each lane in ``verdicts``.
    A lane left out has not reported. The product's own admission and handoff decide, so nothing is recorded that it would refuse.
    A panel or other round facts go in ``facts``. ``events``: a list for pure tests. Returns the round's id."""
    from factonio import ledger
    from factonio.config.config import get_repo
    from factonio.foundation.store_kanban import board_id, board_mark, open_kanban_ro, resolve_kanban_db_path, table_columns
    from factonio.ledger.plans import governing_plan
    from factonio.verification.pause import round_lane_ids
    from factonio.verification.review_record import admit
    from tests._env import record_start

    entry = get_repo(repository) or {} if events is None else {}
    if events is None and entry:
        record_start(stream, repository)
    elif not governing_plan(ledger.read(stream) if events is None else events).origin:
        # Metrics fixtures may retain reviews after the repository has left the registry.
        _record(stream, events, lambda _: [ledger.New("request.accepted", "orchestrator", dict(
            repo=repository, repository=repository, board=board_id(None) if events is None else "fixture", mode="quick", request="It behaves.", title=stream,
            skip_define=True, card_id=None))])
    # The roster assigns the specialist Cards, including a failed start without one.
    reviewers = (facts.get("specialists") or {}).get("reviewers", [])
    cards = {**cards, **{f"specialist:{r['id']}": r["card_id"] for r in reviewers if r.get("card_id")}}
    if known := _recorded_review(ledger.read(stream) if events is None else events, cards):
        # `build_records` already took it from the Cards. The same review is recorded once; another one on those Cards is a mistake in the test.
        found = {"head": known.opened.data["head"], "pr_number": known.opened.data["pr_number"], "unit": known.opened.data["unit"],
                 "verdicts": {c.lane: c.verdict for c in (*known.checks, *known.controlling) if c.report and c.card in cards.values()}}
        asked = {"head": head, "pr_number": change, "unit": unit, "verdicts": {k: v for k, v in (verdicts or {}).items() if v is not None}}
        missing = {lane: v for lane, v in asked["verdicts"].items() if lane not in found["verdicts"]}
        found["verdicts"] = {**missing, **found["verdicts"]}
        assert found == asked, f"These Cards were recorded with another review: {found} != {asked}"
        for lane, verdict in missing.items():
            seed_check(stream, cards[lane], verdict, findings=(findings or {}).get(lane, []), events=events)
        return str(known.opened.data["round_id"])
    model = {"model": None, "provider": None}
    data = dict(dict(rigor="standard", blackbox_mode="full" if "behavior" in cards else "mechanical_only",
                     verify_code_task_id=cards.get("code"), verify_behavior_task_id=cards.get("behavior"),
                     blackbox_card_id=cards.get("behavior"), code_model=model, behavior_model=model,
                     lane_vendors={"code": None, "behavior": None}, review_key="rk1_" + "0" * 64), **facts)
    data.update(repo=entry.get("repo", repository), slug=entry.get("slug", repository), unit=unit, head=head, head_sha=head, base=base,
                base_branch=base, branch=branch, pr_number=change, target_mode="pr" if change else "local", parent=build,
                round_id=round_id or f"d_{uuid.uuid4().hex[:12]}",
                prior={lane: json.loads(json.dumps((prior or {}).get(lane))) for lane in ("code", "behavior")})

    def start(rows: list[Any]) -> list[Any]:
        plan = governing_plan(rows)
        version = plan.submission.data["version"] if plan.submission and plan.adoption else None
        board = open_kanban_ro(resolve_kanban_db_path(None)) if events is None else None
        with contextlib.closing(board) if board else contextlib.nullcontext():
            mark = board_mark(board) if board and table_columns(board, "task_events") else [0, "", 0]
        writes = admit(rows, dict(data, version=version, board_mark=mark), board=board_id(None) if events is None else "fixture",
                       cards=round_lane_ids(data), automatic=False)
        return [*writes, ledger.New("action.settled", "system", {"outcome": "done"}, cause=ledger.PREVIOUS)]

    _record(stream, events, start)
    from factonio import trail
    from factonio.trail.store import resolve_db_path
    if events is None and resolve_db_path(None).is_file() and re.fullmatch(r"d_[0-9a-f]{12}", data["round_id"]):
        # Merge-only freshness still compares Trail positions.
        known_workstream(stream)
        trail.log_decision("spawn_verify", workstream=stream, repo_slug=data["slug"], phase="verify",
                           card_id=build or "", why="review", evidence=data, result="spawned", row_id=data["round_id"])
    for lane, verdict in (verdicts or {}).items():
        if verdict is not None:
            seed_check(stream, cards[lane], verdict, findings=(findings or {}).get(lane, []), events=events)
    return str(data["round_id"])


def seed_panel(stream: str, code: dict[str, str], behavior: str, *, verdicts: dict[str, str] | None = None,
               findings: dict[str, list[dict[str, Any]]] | None = None, panel_id: str | None = None, **target: Any) -> str:
    """`seed_review` for a panel: ``code`` names each vendor's Card, ``verdicts`` and ``findings`` go by Card."""
    def lane(vendor: str | None, role: str, card: str) -> dict[str, Any]:
        row: dict[str, Any] = {"vendor": vendor}
        for name in ("code", "behavior"):
            row[f"verify_{name}_task_id"] = card if name == role else None
            row[f"{name}_model"] = {"model": None, "provider": vendor} if name == role else None
        return row

    lanes = [*(lane(vendor, "code", card) for vendor, card in code.items()), lane(None, "behavior", behavior)]
    round_id = seed_review(stream, {"code": next(iter(code.values())), "behavior": behavior}, rigor="high",
                           panel_id=panel_id or f"vp_{uuid.uuid4().hex[:10]}", vendors=list(code), panel_source="fixture", panel_lanes=lanes,
                           expected_lane_ids=[*code.values(), behavior], **target)
    for card, verdict in (verdicts or {}).items():
        seed_check(stream, card, verdict, findings=(findings or {}).get(card), events=target.get("events"))
    return round_id


def seed_check(stream: str, card: str, verdict: str, *, findings: list[Any] | None = None, events: list[Any] | None = None,
               **report: Any) -> None:
    """The handoff of one reviewer of a recorded round."""
    from factonio.verification.review_record import assigned_check, handoff

    def write(rows: list[Any]) -> list[Any]:
        assignment = assigned_check(rows, card)
        assert assignment, card
        round_, check = assignment
        if check.lane.startswith("specialist:"):
            facts = dict(reviewer_id=check.lane.split(":")[1], head_sha=round_.opened.data["head"], reason="Reviewed.")
            return handoff(round_, check, {**facts, **report, "verdict": verdict, "findings": findings or []}, closed=False)
        return handoff(round_, check, dict({"coverage": {"checked": ["all of it"], "unchecked": []}, "prior_findings": []}, **report,
                                           verdict=verdict, findings=findings or []), closed=False)

    _record(stream, events, write)


def _record(stream: str, events: list[Any] | None, change: Any) -> None:
    """Append to the ledger, or to a plain list for a pure test."""
    from factonio import ledger

    if events is None:
        ledger.append(stream, change)
        return
    for new in change(events):
        i = len(events) + 1
        cause = events[-1].id if new.cause is ledger.PREVIOUS else new.cause
        events.append(ledger.Event(i, f"e_{i:012x}", stream, i, new.type, 1, "2026-01-01T00:00:00Z", new.actor, cause, None, new.data))


def published_bases(state: str = "present", *, repo: str = "acme/api", base: str = "main") -> Any:
    """The `PublishBases` of one read in which ``base`` of the registered GitHub ``repo`` reads as ``state``."""
    from factonio.projections.workstream_units import PublishBases
    from factonio.trail import base_key

    remote = {"forge": "github", "host": None, "repo": repo, "checkout": "/src/api", "remote": "origin", "base": ""}
    return PublishBases({repo: remote}, {base_key({**remote, "base": base}): state})


def _task_count() -> int:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])


def seed_move(result: dict[str, Any], *, repo_slug: str, workstream: str | None, card_id: str | None = None,
              actor: str | None = None, kind: str = "restack") -> str:
    from factonio.repos.moves import request_move, settle

    data = dict(result, ok=result.get("ok", True), verdict_continuous=result.get("verdict_continuous", False))
    if data["verdict_continuous"]:
        data.setdefault("before_patch_id", HEAD_SHA)
        data.setdefault("after_patch_id", HEAD_SHA)
    start = request_move(kind, dict(data, ok=False, pushed=False), slug=repo_slug, workstream=workstream,
                         card_id=card_id, actor=actor)
    return settle(start, data)


def _trail_rows(decision: str, workstream: Optional[str] = None) -> list[dict[str, Any]]:
    from factonio.trail import query_decisions

    if decision in ("restack_change", "rebase_change"):
        from factonio.ledger.moves import moves
        return [r for r in moves() if r["decision"] == decision and (workstream is None or r["workstream"] == workstream)]
    if decision == "mechanical_verify":
        from factonio.ledger import checks
        return [checks.summary(e) for e in reversed(checks.all_runs()) if workstream is None or e.stream == workstream]
    if decision == "land_change":
        from factonio.ledger.landings import landings
        return [r for r in landings() if workstream is None or r["workstream"] == workstream]
    if decision == "publish_change":
        from factonio.ledger.publications import publications
        return [r for r in publications() if workstream is None or r["workstream"] == workstream]
    return [r for r in query_decisions(workstream=workstream, limit=500) if r["decision"] == decision]


def stored_bytes(data: bytes) -> bytes:
    """What the private version file of ``data`` holds in this home: the text and its one closing line (`run_files.seal`)."""
    from factonio.config.config.settings import private_digest
    from factonio.foundation.run_files import seal

    return seal(data, private_digest(data))


def stored_digest(data: bytes) -> str:
    return hashlib.sha256(stored_bytes(data)).hexdigest()


def assigned_contract(case: unittest.TestCase, result: dict[str, Any], expected: bytes, source: str) -> Path:
    """Open the one contract the stored Behavior Check Card of a Verify ``result`` links, as its worker does, and return
    it: exactly ``expected``, the digest the Card and its receipt name, and no working document anywhere on the Card."""
    [lane] = [lane for lane in (result.get("panel") or {}).get("lanes") or [result] if lane["verify_behavior_task_id"]]
    card, digest = lane["verify_behavior_task_id"], stored_digest(expected)
    body = _get_task(card).body
    [target] = re.findall(r"^- Acceptance Contract: `([^`]+)`", body, re.MULTILINE)
    case.assertEqual(Path(target).read_bytes(), stored_bytes(expected))
    case.assertEqual(re.findall(r"^- Acceptance Contract SHA-256: `([^`]+)`", body, re.MULTILINE), [digest])
    case.assertEqual(body.count(target), 1)
    for working in ("spec.md", "acceptance.md"):
        case.assertNotIn(working, body)
    [receipt] = [r["evidence"] for r in _trail_rows("spawn_verify", result["workstream"])
                 if card in (r["evidence"]["verify_behavior_task_id"], *(
                     lane["verify_behavior_task_id"] for lane in r["evidence"].get("panel_lanes") or []))]
    case.assertEqual(receipt["behavior_assignment"], {
        "schema_version": 1, "role": "behavior", "card_id": card, "source": source, "sha256": digest,
        "version": f"sha256:{digest}"})
    dedicated = source == "acceptance_document"
    case.assertEqual((result.get("acceptance_path"), receipt.get("acceptance_contract")),
                     (target, True) if dedicated else (None, None))
    case.assertEqual("acceptance_path" in result, dedicated)
    case.assertNotIn("acceptance_path", receipt)
    return Path(target)


# ---------------------------------------------------------------------------
# In-process CLI / Agent Tools
# ---------------------------------------------------------------------------


class _FakeCtx:
    """Strict plugin context: any registration hook beyond CLI commands and tools raises `AttributeError`."""

    def __init__(self) -> None:
        self.cli: dict[str, Any] = {}
        self.tools: dict[str, dict[str, Any]] = {}

    def register_cli_command(self, name: str, *, help: str, setup_fn: Any, handler_fn: Any) -> None:
        self.cli[name] = {"help": help, "setup_fn": setup_fn, "handler_fn": handler_fn}

    def register_tool(self, *, name: str, toolset: str, schema: dict, handler: Any) -> None:
        self.tools[name] = {"toolset": toolset, "schema": schema, "handler": handler}


def _tools() -> dict[str, dict[str, Any]]:
    from factonio.entrypoints.agent_tools import register_tools

    ctx = _FakeCtx()
    register_tools(ctx)
    return ctx.tools


def _cli_entry() -> tuple[dict[str, Any], argparse.ArgumentParser]:
    """The registered `hermes factonio` command and its parser."""
    from factonio.entrypoints.commands import register_cli

    ctx = _FakeCtx()
    register_cli(ctx, PLUGIN_ROOT)
    parser = argparse.ArgumentParser(prog="hermes factonio")
    ctx.cli["factonio"]["setup_fn"](parser)
    return ctx.cli["factonio"], parser


@contextlib.contextmanager
def owner_terminal() -> Iterator[None]:
    """Use the promises' shell and terminal with the caller's existing output capture."""
    import sys
    from tests._promise_world import _owners_terminal, _Terminal

    with _owners_terminal(), mock.patch.object(sys, "stdin", _Terminal()), \
            mock.patch.object(sys.stdout, "isatty", return_value=True), mock.patch.object(sys.stderr, "isatty", return_value=True):
        yield


def _cli(*, owner: bool = False) -> Callable[..., tuple[int, str, str]]:
    """The registered `hermes factonio` CLI run in-process: ``run(*argv) -> (exit_code, stdout, stderr)``."""
    entry, parser = _cli_entry()

    def run(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), owner_terminal() if owner else contextlib.nullcontext():
            try:
                entry["handler_fn"](parser.parse_args(list(argv)))
            except SystemExit as exc:
                code = int(exc.code or 0)
        return code, out.getvalue(), err.getvalue()

    return run
