"""Publishing a verified Unit to the owner's fork: the first integration branch there, the exact push, the Change and its
record. ``-k ForkPublishFlow`` is normal use, ``-k ForkPublishGuard`` refusal, races and partial failure.

Real Git histories, offline: the fork's remote is a local bare repository, its forge an in-memory GitHub or GitLab that
serves the branches really pushed there. A push anywhere else fails the test."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import sqlite3
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, Callable, Iterator, Optional
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

from tests import test_merge_method_and_ask_defaults as ask_suite
from tests._env import write_spec
from tests._repo_fixtures import _git, _set_repo_field, _trail_rows
from tests.test_integration_delivery import _prompting
from tests.test_integration_verify import PANEL, _Verify
from tests.test_integration_workflow import GITHUB, _flow, _Flow, _run, _unwritable_trail
from tests.test_target_consent import GITLAB

PUBLISH = "factonio_publish_change"
FORGES = {"github": GITHUB, "gitlab": GITLAB}
ZERO = "0" * 40
PROJECTS = {GITLAB["fork_repo"]: 20, GITLAB["upstream"].removeprefix("https://gitlab.com/"): 10, "you/app": 21}  # GitLab's ids
PROVENANCE = ("repo", "branch", "base_branch", "head_sha", "base_sha", "change_id", "url", "target", "target_repo", "source_repo",
              "source_branch", "host", "workstream", "binding_revision")


def _failed(text: str = "HTTP 502") -> Any:
    return subprocess.CompletedProcess([], 1, "", text)


def _rejected() -> Any:
    return _failed("HTTP 422: Validation Failed")


def _interrupted() -> Any:
    raise KeyboardInterrupt


@contextlib.contextmanager
def _losing(*decisions: str, results: tuple[str, ...] = ()) -> Iterator[None]:
    """The Trail takes every row but those of ``decisions`` (only the ones with one of ``results``, when given)."""
    from factonio import trail

    append = trail.log_decision

    def losing(decision: str, **kw: Any) -> Any:
        if decision in decisions and (not results or kw["result"] in results):
            raise sqlite3.OperationalError("disk I/O error")
        return append(decision, **kw)

    with mock.patch.object(trail, "log_decision", losing):
        yield


class _Fork(_Verify):
    """A bound Workstream with one built Unit, and a fork that takes pushes and Changes. ``integ`` is on the fork only when
    ``present``. ``on`` runs a fault: before (``push:<branch>``, ``create``) or instead of the real effect when it returns
    something; ``after`` runs once the effect happened."""

    def __init__(self, fx: _Flow, present: bool) -> None:
        self.fx, self.repo = fx, fx.config["fork_repo"]  # ``repo``: the one the forge is asked about
        fx.advance("origin", "integ", "decoy", start="main")  # an upstream branch of the same name counts for nothing
        self.integ = fx.advance("fork", "integ", "collected", start="main") if present else fx.main
        self.ws = str(fx.start()["workstream"])
        write_spec(self.ws)
        self.unit = self.commit(fx.build(self.ws)["branch_name"])
        self.origin = fx.remotes()[0]
        self.pushes: list[tuple[str, str, list[str]]] = []
        self.changes: list[dict[str, Any]] = []
        self.creates: list[tuple[list[str], Optional[str]]] = []
        self.tool = ask_suite._tool(PUBLISH)  # registered in the owner's session
        self.on: dict[str, Callable[[], Any]] = {}
        self.after: dict[str, Callable[[], Any]] = {}

    # --- the remote side ---

    def fork(self, branch: str) -> str:
        return self.fx.ref(branch, self.fx.bares["fork"])

    def place(self, branch: str, sha: str) -> None:
        """Somebody else's write to the fork."""
        _git(self.fx.bares["fork"], "fetch", "-q", str(self.fx.checkout), sha)
        _git(self.fx.bares["fork"], "update-ref", f"refs/heads/{branch}", sha)

    def drop(self, branch: str) -> None:
        _git(self.fx.bares["fork"], "update-ref", "-d", f"refs/heads/{branch}")

    def _fault(self, name: str, table: dict[str, Callable[[], Any]]) -> Any:
        return table[name]() if name in table else None

    def git(self, args: list[str], **kw: Any) -> Any:
        from factonio.repos.git_ops import run_git_default

        if args[0] in ("ls-remote", "fetch"):
            found = self._fault(f"{'read' if args[0] == 'ls-remote' else 'fetch'}:{args[-1].removeprefix('refs/heads/')}", self.on)
            if found is not None:
                return found
        if args[0] != "push":
            names = {self.fx.config[name]: name for name in self.fx.bares} if args[0] in ("ls-remote", "fetch") else {}
            return self.fx.run_git([names.get(a, a) for a in args], **kw)
        at = args.index("--")
        destination, spec = args[at + 1:]
        assert destination == self.fx.config["fork"], f"a push to {destination}"
        sha, _, ref = spec.partition(":")
        branch = ref.removeprefix("refs/heads/")
        self.pushes.append((sha, branch, args[1:at]))
        found = self._fault(f"push:{branch}", self.on)
        if found is not None:
            return found
        done = run_git_default([*args[:at + 1], str(self.fx.bares["fork"]), spec], **kw)
        late = self._fault(f"push:{branch}", self.after)
        return done if late is None else late

    def change(self, head: str, base: str, draft: bool = False, **over: Any) -> dict[str, Any]:
        self.changes.append({"id": len(self.changes) + 7, "head": head, "base": base, "draft": draft, "state": "open",
                             "source": self.fx.config["fork_repo"], **over})
        return self.changes[-1]

    def forge(self, args: list[str], **kw: Any) -> Any:
        if args[:2] in (["pr", "create"], ["mr", "create"]):
            return self._create(args, kw.get("input_text"))
        if args[:2] in (["pr", "list"], ["pr", "view"]) or "/merge_requests?" in args[-1]:
            found = self._fault("list", self.on)
            return found if found is not None else self._read(args)
        return self.fx.forge(args, **kw)

    def _create(self, args: list[str], body: Optional[str]) -> Any:
        gitlab = args[0] == "mr"
        head, base = (args[args.index(flag) + 1] for flag in
                      (("--source-branch", "--target-branch") if gitlab else ("--head", "--base")))
        assert self.fork(head) and self.fork(base), "both branches are there before the Change"
        repo = args[args.index("--repo") + 1]
        assert repo.removeprefix("https://gitlab.com/") == self.fx.config["fork_repo"], repo
        return self._made(args, body, head, base, "--draft" in args)

    def _made(self, args: list[str], asked: Optional[str], head: str, base: str, draft: bool,
              answer: Optional[Callable[[dict[str, Any]], Any]] = None) -> Any:
        """One requested creation, with its faults; the forge answers it with the Change's URL unless ``answer`` says how."""
        self.creates.append((args, asked))
        found = self._fault("create", self.on)
        if found is not None:
            return found
        made = self.change(head, base, draft)
        late = self._fault("create", self.after)
        if late is not None:
            return late
        return answer(made) if answer else subprocess.CompletedProcess(args, 0, self.url(made), "")

    def url(self, change: dict[str, Any]) -> str:
        return f"https://gitlab.com/{self.repo}/-/merge_requests/{change['id']}" if self.fx.config is GITLAB else \
            f"https://github.com/{self.repo}/pull/{change['id']}"

    def _read(self, args: list[str]) -> Any:
        if args[0] == "api":
            path, query = urlsplit(args[-1]).path, parse_qs(urlsplit(args[-1]).query)
            assert unquote(path) == f"projects/{self.repo}/merge_requests", path
            rows = [self._mr(c) for c in self.changes if c["head"] == query["source_branch"][0]
                    and query.get("target_branch", [c["base"]])[0] == c["base"] and query["state"][0] in ("all", "opened" if c["state"] == "open" else c["state"])]
        else:
            assert args[args.index("--repo") + 1] == self.repo, args
            if args[1] == "view":
                rows = self._pr(next(c for c in self.changes if str(c["id"]) == args[2]))
            else:
                rows = [self._pr(c) for c in self.changes if c["head"] == args[args.index("--head") + 1]]
        return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")

    def _sha(self, c: dict[str, Any]) -> str:
        return str(c.get("sha") or self.fork(c["head"]))

    def _pr(self, c: dict[str, Any]) -> dict[str, Any]:
        source = c["source"]
        return {"number": c["id"], "headRefName": c["head"], "baseRefName": c["base"], "headRefOid": self._sha(c), "title": "T",
                "url": self.url(c), "isDraft": c["draft"], "state": c["state"].upper(),
                "isCrossRepository": source != self.repo,
                "headRepository": source and {"nameWithOwner": source}, "headRepositoryOwner": None}

    def _mr(self, c: dict[str, Any]) -> dict[str, Any]:
        return {"iid": c["id"], "source_branch": c["head"], "target_branch": c["base"], "sha": self._sha(c), "title": "T",
                "web_url": self.url(c), "draft": c["draft"], "state": "opened" if c["state"] == "open" else c["state"],
                "source_project_id": PROJECTS.get(c["source"], 22), "target_project_id": PROJECTS[self.repo]}

    # --- the caller's side ---

    def verified(self, **kw: Any) -> dict[str, Any]:
        res = self.verify(**kw)
        self.finish(res)
        return res

    def args(self, **over: Any) -> dict[str, Any]:
        args = {"repo": self.fx.slug, "workstream": self.ws, "target": "integration", "branch": self.unit[0],
                "expected_head_sha": self.unit[1], "title": "Add one", "body": "why", **over}
        return {k: v for k, v in args.items() if v is not None}

    def publish(self, **over: Any) -> dict[str, Any]:
        return dict(self.tool(self.args(**over)))

    def rows(self) -> list[dict[str, Any]]:
        return list(reversed(_trail_rows("publish_change")))


@contextlib.contextmanager
def _fork(config: dict[str, str] = GITHUB, *, present: bool = False, policy: str = "auto", verified: bool = True,
          kind: type[_Fork] = _Fork) -> Iterator[Any]:
    with _flow(config) as fx:
        fork = kind(fx, present)
        _set_repo_field(fx.slug, integration_publish_policy=policy)
        if verified:
            fork.verified()
        with mock.patch("factonio.repos._run_git", fork.git), \
                mock.patch("factonio.adapters.forges.github.run_gh", fork.forge), \
                mock.patch("factonio.adapters.forges.gitlab.run_glab", fork.forge):
            yield fork
        assert fx.remotes()[0] == fork.origin, "origin changed"
        fx.expected = fx.remotes()  # what the fork holds is each test's own claim


class _Case(unittest.TestCase):
    def _refused(self, v: _Fork, check: Optional[str], **over: Any) -> dict[str, Any]:
        """A publication that wrote nothing anywhere and says so."""
        before, pushes = v.fx.remotes(), len(v.pushes)
        res = v.publish(**over)
        self.assertEqual((res["ok"], res.get("published", False), res.get("pushed", False)), (False, False, False), res)
        self.assertEqual((v.fx.remotes(), v.pushes[pushes:], v.creates), (before, [], []), res)
        if check is not None:
            self.assertEqual((res.get("check"), res.get("refused")), (check, True), res)
        return res

    def _partial(self, v: _Fork, res: dict[str, Any], check: str, *branches: str) -> None:
        """An attempt that left exactly ``branches`` on the fork, says so, and records no publication."""
        self.assertEqual((res["ok"], res["published"], res["refused"], res["check"]), (False, False, False, check), res)
        self.assertEqual([r["branch"] for r in res["residual_refs"]], list(branches), res)
        for ref in res["residual_refs"]:
            self.assertEqual((ref["repo"], v.fork(ref["branch"])), (v.fx.config["fork_repo"], ref["sha"]))
            self.assertIn(f"{ref['branch']} at {ref['sha']}", res["error"])
        row = v.rows()[-1]
        self.assertEqual((row["result"], row["evidence"]["residual_refs"]), ("error", res["residual_refs"]))
        self.assertNotIn("published", [r["result"] for r in v.rows()])

    def _published(self, v: _Fork, res: dict[str, Any]) -> dict[str, Any]:
        """The one published row of ``res``, checked against what the fork has."""
        self.assertEqual((res["ok"], res["published"], res.get("check"), res["residual_refs"]), (True, True, None, []), res)
        self.assertEqual((v.fork(v.unit[0]), v.fork("integ")), (v.unit[1], v.integ))
        (row,) = [r for r in v.rows() if r["result"] == "published"]
        self.assertEqual({k: row["evidence"][k] for k in PROVENANCE}, {k: res[k] for k in PROVENANCE})
        return row


class TestForkPublishFlow(_Case):
    def test_the_first_unit_creates_the_integration_branch_and_its_change_on_the_fork(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                self.assertEqual(v.fork("integ"), "")
                res = v.publish(draft=True)
                row = self._published(v, res)
                self.assertEqual([(sha, branch) for sha, branch, _ in v.pushes], [(v.integ, "integ"), (v.unit[1], v.unit[0])])
                (_, _, create), (_, _, push) = v.pushes
                self.assertIn(f"--force-with-lease=refs/heads/integ:{ZERO}", create)
                self.assertFalse([o for o in push if "force" in o or o.startswith("+")], push)
                self.assertEqual({k: row["evidence"][k] for k in PROVENANCE}, {
                    "repo": config["fork_repo"], "branch": v.unit[0], "base_branch": "integ", "head_sha": v.unit[1],
                    "base_sha": v.integ, "change_id": 7, "url": v.url(v.changes[0]), "target": "integration",
                    "target_repo": config["fork_repo"], "source_repo": config["fork_repo"], "source_branch": v.unit[0],
                    "host": f"{forge}.com", "workstream": v.ws, "binding_revision": v.fx.status(v.ws)["binding_revision"]})
                self.assertEqual((row["repo_slug"], row["workstream"], row["evidence"]["base_created"]), (v.fx.slug, v.ws, True))
                self.assertEqual((row["evidence"]["verification"]["verified"], row["evidence"]["verification"]["round_id"]),
                                 (True, _trail_rows("spawn_verify")[0]["id"]))
                ((argv, body),) = v.creates
                self.assertEqual((body, "why" in argv, "--draft" in argv), ("why", False, True))

    def test_an_existing_integration_branch_is_only_read(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config, present=True) as v:
                row = self._published(v, v.publish())
                self.assertEqual([branch for _, branch, _ in v.pushes], [v.unit[0]])
                self.assertIs(row["evidence"]["base_created"], False)

    def test_publishing_again_records_the_open_change_and_opens_no_second(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                first, pushes = v.publish(), len(v.pushes)
                again = v.publish()
                self.assertTrue(again["published"], again)
                self.assertEqual((again["change_id"], again["url"], again["reconciled"], again["pushed"], again["created"]),
                                 (first["change_id"], first["url"], True, False, False))
                self.assertEqual((len(v.pushes), len(v.creates), len(v.changes)), (pushes, 1, 1))

    def test_a_retry_unit_moves_its_open_change_forward(self) -> None:
        with _fork() as v:
            v.publish()
            v.unit = v.commit(v.unit[0], "fixed")
            self._refused_again(v)
            v.verified()
            res = v.publish()
            self.assertEqual((res["published"], res["change_id"], res["pushed"], res["head_sha"]), (True, 7, True, v.unit[1]), res)
            self.assertEqual((v.fork(v.unit[0]), len(v.creates)), (v.unit[1], 1))

    def _refused_again(self, v: _Fork) -> None:
        pushes = len(v.pushes)
        self.assertEqual((v.publish()["check"], len(v.pushes)), ("local_verification", pushes), "the new commit is unverified")

    def test_ask_publishes_once_per_approval_of_exactly_these_terms(self) -> None:
        with _prompting() as approve, _fork(policy="ask") as v:
            self.assertIn("one-shot", self._refused(v, None)["error"])
            approve(PUBLISH, v.args())
            self.assertIn("one-shot", self._refused(v, None, title="Another title")["error"])
            self._published(v, v.publish())
            self.assertIn("one-shot", v.publish()["error"])
            self.assertEqual(len(v.creates), 1)

    def test_the_owner_cli_publishes_the_same_unit_and_reads_a_body_file(self) -> None:
        with _fork(policy="ask") as v:
            (v.fx.checkout / "body.md").write_text("from a file", encoding="utf-8")
            argv = ("publish-change", v.fx.slug, v.unit[0], "--expected-head-sha", v.unit[1], "--title", "Add one")
            code, res = _run(*argv, "--target", "integration")
            self.assertEqual((code, res["ok"], v.pushes), (1, False, []), "the Workstream is required")
            code, res = _run(*argv, "--target", "integration", "--workstream", v.ws, "--body-file", "body.md")
            self.assertEqual(code, 0, res)
            self.assertEqual((self._published(v, res)["actor"], v.creates[0][1]), ("cli", "from a file"))

    def test_a_round_for_the_current_base_proves_the_unit_beside_an_older_rejection(self) -> None:
        with _fork(present=True, verified=False) as v:
            v.finish(v.verify(), verdict="reject")
            self._refused(v, "local_verification")
            v.integ = v.fx.advance("fork", "integ", "landed", start="fork/integ")
            _git(v.fx.checkout, "fetch", "-q", str(v.fx.bares["fork"]), "integ:integ")
            self._refused(v, None)
            v.verified()
            self._published(v, v.publish())

    def test_a_fork_change_never_answers_for_an_upstream_change_of_the_same_number(self) -> None:
        from factonio.repos.round_scope import read_landing_round
        from factonio.trail import log_decision

        with _fork() as v:
            row = self._published(v, v.publish())
            self.assertIsNone(read_landing_round("acme/app", {"pr_number": 7}).row, "the fork numbers its own Changes")
            log_decision("publish_change", workstream=v.ws, repo_slug=v.fx.slug, phase="publish", result="published",
                         evidence={"repo": "acme/app", "change_id": 7, "branch": v.unit[0], "head_sha": v.unit[1],
                                   "base_branch": "integ"})
            found = read_landing_round("acme/app", {"pr_number": 7}).row
            self.assertEqual(found and found["id"], row["evidence"]["verification"]["round_id"])


class TestForkPublishGuard(_Case):
    def test_requests_the_owner_never_configured_write_nothing(self) -> None:
        with _fork() as v:
            free = str(v.fx.start("Plain", integration_branch=None)["workstream"])
            for name, over in {
                "unbound": {"workstream": free}, "no Workstream": {"workstream": None}, "no target": {"target": None},
                "unknown target": {"target": "fork"}, "another remote": {"remote": "origin"}, "another base": {"base_branch": "main"},
                "combined to the fork": {"from_integration": True}, "the integration branch itself": {"branch": "integ"},
                "upstream Unit": {"target": "upstream"}, "short commit": {"expected_head_sha": v.unit[1][:12]},
            }.items():
                with self.subTest(name):
                    self._refused(v, None, **over)

    def test_a_remote_that_now_reaches_the_upstream_is_refused(self) -> None:
        with _fork() as v:
            _git(v.fx.checkout, "remote", "set-url", "fork", v.fx.config["origin"])
            self._refused(v, None)
            _git(v.fx.checkout, "remote", "set-url", "fork", v.fx.config["fork"])
            _git(v.fx.checkout, "remote", "set-url", "--add", "--push", "fork", v.fx.config["fork"])
            _git(v.fx.checkout, "remote", "set-url", "--add", "--push", "fork", v.fx.config["origin"])
            self._refused(v, None)

    def test_only_a_current_pass_of_this_very_unit_counts(self) -> None:
        def another_binding(v: _Fork) -> None:
            v.verified()
            for flag in (("--clear",), ("--set", "integ")):
                self.assertEqual(_run("integration-branch", v.ws, *flag)[0], 0)

        def moved_base(v: _Fork) -> None:
            v.verified()
            v.commit("integ", "local")

        def another_workstream(v: _Fork) -> None:
            v.verified()
            other = str(v.fx.start("Other")["workstream"])
            v.args = lambda **over: {**_Fork.args(v, **over), "workstream": other}  # type: ignore[method-assign]

        def newest_rejects(v: _Fork) -> None:
            v.verified()
            _set_repo_field(v.fx.slug, models={"verify_panel": PANEL})
            v.finish(v.verify(rigor="high"), verdict="reject")

        for name, prepare in {"never verified": lambda v: None, "still open": lambda v: v.verify(),
                              "rejected": lambda v: v.finish(v.verify(), verdict="reject"), "newest rejects": newest_rejects,
                              "another binding": another_binding, "moved base": moved_base,
                              "another Workstream": another_workstream}.items():
            with self.subTest(name), _fork(verified=False) as v:
                prepare(v)
                self._refused(v, None)

    def test_an_unknown_base_is_never_an_absent_one(self) -> None:
        for name, answer in {"offline": _failed("fatal: unreachable"),
                             "garbled": subprocess.CompletedProcess([], 0, "junk", "")}.items():
            with self.subTest(name), _fork() as v:
                v.on["read:integ"] = lambda answer=answer: answer
                self._refused(v, "base_check_failed")

    def test_a_base_that_was_there_before_is_never_created_again(self) -> None:
        with self.subTest("when it was bound"), _fork(present=True) as v:
            v.drop("integ")
            self._refused(v, "base_disappeared")
        with self.subTest("when a Unit was published"), _fork() as v:
            v.publish()
            v.drop("integ")
            pushes = len(v.pushes)
            res = v.publish()
            self.assertEqual((res["check"], len(v.pushes), v.fork("integ")), ("base_disappeared", pushes, ""), res)

    def _gone(self, v: _Fork) -> None:
        """The integration branch is removed: the next publication refuses and writes nothing."""
        v.drop("integ")
        for faults in (v.on, v.after):
            faults.clear()
        pushes, creates = len(v.pushes), len(v.creates)
        res = v.publish()
        self.assertEqual((res["check"], res["refused"], res["base_created"]), ("base_disappeared", True, False), res)
        self.assertEqual((len(v.pushes), len(v.creates), v.fork("integ")), (pushes, creates, ""))

    def test_a_base_that_a_failed_publication_saw_is_never_created_again(self) -> None:
        def lost(v: _Fork, _: str) -> None:
            v.after["push:integ"] = lambda: _failed("connection reset")

        def unknown(v: _Fork, _: str) -> None:
            def late() -> Any:
                v.on["read:integ"] = lambda: _failed("offline")
                return _failed("connection reset")

            v.after["push:integ"] = late

        def raced(v: _Fork, theirs: str) -> None:
            v.on["push:integ"] = partial(v.place, "integ", theirs)

        def not_created(v: _Fork, _: str) -> None:
            v.place("integ", v.integ)
            v.on["create"] = _failed

        def crashed(v: _Fork, _: str) -> None:
            v.after["push:integ"] = mock.Mock(side_effect=UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"))

        histories: dict[str, tuple[str, Callable[[_Fork, str], None]]] = {
            "its creation got no answer": ("base_unconfirmed", lost), "nor could it be read": ("base_unconfirmed", unknown),
            "its creation crashed": ("interrupted", crashed), "a racing creator": ("base_race", raced),
            "another commit": ("base_moved", lambda v, theirs: v.place("integ", theirs)),
            "present, no Change": ("create_failed", not_created)}
        for forge, config in FORGES.items():
            for name, (check, prepare) in histories.items():
                with self.subTest(name, forge=forge), _fork(config) as v:
                    _git(v.fx.checkout, "branch", "theirs", "main")
                    prepare(v, v.commit("theirs", "theirs")[1])
                    res = v.publish()
                    self.assertEqual((res["check"], res["base_created"]), (check, False), res)
                    self.assertTrue(v.fork("integ"))
                    self._gone(v)

    def test_a_base_that_another_workstream_was_bound_from_is_never_created_again(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                v.place("integ", v.integ)
                self.assertTrue(v.fx.start("Other")["ok"])
                self._gone(v)

    def _bound_elsewhere(self, v: _Fork, decision: str, *, slug: Optional[str] = None, **over: Any) -> None:
        """Another Workstream's binding row as versions before ``integration_seed`` wrote it, and no lookup; ``over`` adds to it."""
        from factonio.trail import log_decision

        (own,) = _trail_rows("start_workstream", v.ws)
        evidence = {key: own["evidence"][key] for key in ("integration_branch", "integration_fork")}
        log_decision(decision, workstream="older", repo_slug=slug or v.fx.slug, phase="gate", result="bound", why="Bound earlier",
                     evidence={**evidence, **over})

    def test_a_base_of_a_binding_that_does_not_say_where_it_was_read_is_never_created_again(self) -> None:
        cases: tuple[tuple[str, dict[str, Any]], ...] = (
            ("start_workstream", {}), ("integration_binding", {}), ("integration_binding", {"integration_seed": None}),
            ("start_workstream", {"integration_seed": "fork"}))
        for (forge, config), (decision, seed) in itertools.product(FORGES.items(), cases):
            with self.subTest(decision, forge=forge, **seed), _fork(config) as v:
                self._bound_elsewhere(v, decision, **seed)
                res = self._refused(v, "base_disappeared")
                self.assertEqual((res["base_created"], v.fork("integ")), (False, ""), res)
                self.assertIn("restore it there", res["error"])
                for change in (("--clear",), ("--set", "integ")):  # its own new binding does not erase the older one
                    self.assertEqual(_run("integration-branch", v.ws, *change)[0], 0)
                v.verified()
                self._refused(v, "base_disappeared")
                v.place("integ", v.integ)
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], False)

    def test_a_base_that_other_bindings_never_read_from_this_fork_is_still_created(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                (own,) = _trail_rows("start_workstream", v.ws)
                for decision in ("start_workstream", "integration_binding"):
                    self._bound_elsewhere(v, decision, integration_seed="upstream")
                    self._bound_elsewhere(v, decision, integration_branch="other")
                    self._bound_elsewhere(v, decision, slug="acme/unrelated")
                    self._bound_elsewhere(v, decision, integration_fork={**own["evidence"]["integration_fork"], "repo": "else/app"})
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], True)

    def _repeat_start(self, v: _Fork) -> None:
        res = v.fx.start()
        self.assertEqual((res["ok"], res["workstream"]), (True, v.ws), res)

    def _repeat_set(self, v: _Fork) -> None:
        revision = v.fx.status(v.ws)["binding_revision"]
        code, res = _run("integration-branch", v.ws, "--set", "integ")
        self.assertEqual((code, res["changed"], res["binding_revision"]), (0, False, revision), res)

    def test_a_base_that_a_repeated_request_saw_is_never_created_again(self) -> None:
        for forge, config in FORGES.items():
            for name, look in {"start": self._repeat_start, "owner set": self._repeat_set}.items():
                with self.subTest(name, forge=forge), _fork(config) as v:
                    revision = v.fx.status(v.ws)["binding_revision"]
                    v.place("integ", v.integ)
                    look(v)
                    look(v)
                    (row,) = _trail_rows("integration_sighting")
                    self.assertEqual((row["workstream"], row["evidence"]["sha"]), (v.ws, v.integ))
                    self.assertEqual((v.fx.status(v.ws)["binding_revision"], _trail_rows("integration_binding")), (revision, []))
                    self._gone(v)

    def test_a_base_that_a_refused_request_saw_is_never_created_again(self) -> None:
        looks: dict[str, Callable[[_Fork], Any]] = {
            "start": lambda v: v.fx.start(), "another start": lambda v: v.fx.start("Other"),
            "owner set": lambda v: _run("integration-branch", v.ws, "--set", "integ")}
        for forge, config in FORGES.items():
            for name, look in looks.items():
                with self.subTest(name, forge=forge), _fork(config) as v:
                    _git(v.fx.checkout, "branch", "theirs", "integ")
                    v.place("integ", v.commit("theirs", "theirs")[1])  # the local branch is behind: the owner's to move
                    starts = len(_trail_rows("start_workstream"))
                    with contextlib.suppress(ValueError):
                        look(v)
                    self.assertEqual((len(_trail_rows("start_workstream")), _trail_rows("integration_binding")), (starts, []))
                    self._gone(v)

    def _look(self, v: _Fork, name: str) -> str:
        """A repeated start or owner set of the bound branch that does not succeed: why."""
        from factonio.foundation.vocabulary import StateUnknown

        revision, starts = v.fx.status(v.ws)["binding_revision"], len(_trail_rows("start_workstream"))
        try:
            if name == "start":
                v.fx.start()
                self.fail("the start was admitted")
            code, res = _run("integration-branch", v.ws, "--set", "integ")
            self.assertEqual((code, res["ok"]), (1, False), res)
            error = str(res["error"])
        except (ValueError, StateUnknown, KeyboardInterrupt) as exc:
            error = str(exc) or type(exc).__name__
        self.assertEqual((v.fx.status(v.ws)["binding_revision"], len(_trail_rows("start_workstream")),
                          _trail_rows("integration_binding")), (revision, starts, []))
        return error

    def test_a_base_seen_by_a_request_that_could_not_fetch_it_is_never_created_again(self) -> None:
        for (forge, config), (name, fault, error) in itertools.product(FORGES.items(), (
                ("start", _failed, "could not be fetched"), ("owner set", _failed, "could not be fetched"),
                ("start", _interrupted, "KeyboardInterrupt"))):
            with self.subTest(name, forge=forge, error=error), _fork(config) as v:
                tip = v.fx.advance("fork", "integ", "theirs", start="main")  # a commit the checkout does not have
                v.on["fetch:integ"] = fault
                self.assertIn(error, self._look(v, name))
                (row,) = _trail_rows("integration_sighting")
                self.assertEqual((row["workstream"], row["evidence"]["sha"]), (v.ws, tip))
                self._gone(v)

    def test_a_base_whose_sighting_was_lost_is_never_created_again(self) -> None:
        for (forge, config), name in itertools.product(FORGES.items(), ("start", "owner set")):
            with self.subTest(name, forge=forge), _fork(config) as v:
                v.fx.advance("fork", "integ", "theirs", start="main")
                v.on["fetch:integ"] = _failed
                with _losing("integration_sighting"):
                    self.assertIn("could not be fetched", self._look(v, name))
                self.assertEqual((_trail_rows("integration_lookup")[0]["result"], _trail_rows("integration_sighting")), ("started", []))
                v.drop("integ")
                (self._repeat_start if name == "start" else self._repeat_set)(v)  # finding none now settles nothing
                other = str(v.fx.start("Other")["workstream"])
                self._gone(v)
                self._refused(v, None, workstream=other)

    def test_a_lookup_whose_answer_was_lost_counts_as_a_sighting(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest("interrupted", forge=forge), _fork(config) as v:
                v.on["read:integ"] = _interrupted
                self.assertIn("KeyboardInterrupt", self._look(v, "start"))
                self._gone_unseen(v)
            with self.subTest("absent, not recorded", forge=forge), _fork(config) as v:
                with _losing("integration_lookup", results=("absent",)):
                    self._repeat_set(v)
                self._gone_unseen(v)

    def _gone_unseen(self, v: _Fork) -> None:
        v.on.clear()
        self.assertEqual(v.fork("integ"), "")
        self._refused(v, "base_disappeared")

    def test_a_lookup_the_trail_cannot_announce_is_not_made(self) -> None:
        for (forge, config), name in itertools.product(FORGES.items(), ("start", "owner set")):
            with self.subTest(name, forge=forge), _fork(config) as v:
                lookups = _trail_rows("integration_lookup")
                v.on["read:integ"] = mock.Mock(side_effect=AssertionError("the fork was asked"))
                with _losing("integration_lookup"):
                    self.assertIn("state_unknown", self._look(v, name))
                v.on.clear()
                self.assertEqual(_trail_rows("integration_lookup"), lookups)
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], True)

    def _killed(self, v: _Fork) -> None:
        """A publication in a process that a fault ends at once: nothing after it runs, no handler and no row."""
        pid = os.fork()
        if pid == 0:
            try:
                v.publish()
            finally:
                os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9, "it ended somewhere else")
        self.assertEqual((_trail_rows("publish_intent"), v.rows()), ([], []))

    def test_a_base_that_a_killed_publication_saw_is_never_created_again(self) -> None:
        def appears(v: _Fork) -> None:
            """The first reading finds no branch, the second one does."""
            v.on["list"] = lambda: v.place("integ", v.integ) or v.on.update(list=lambda: os._exit(9))

        def seen(v: _Fork, at: str = "list") -> None:
            v.place("integ", v.integ)
            v.on[at] = lambda: os._exit(9)

        kills: dict[str, tuple[Callable[[_Fork], None], tuple[str, ...], int]] = {
            "before the Changes were listed": (seen, (), 1), "during the lookup": (partial(seen, at="read:integ"), (), 0),
            "in the second reading": (appears, (), 1), "its answer was lost too": (seen, ("integration_sighting",), 0)}
        for (forge, config), (name, (prepare, lost, sightings)) in itertools.product(FORGES.items(), kills.items()):
            with self.subTest(name, forge=forge), _fork(config) as v:
                prepare(v)
                with _losing(*lost):
                    self._killed(v)
                self.assertEqual((len(_trail_rows("integration_sighting")), v.fork("integ")), (sightings, v.integ))
                self._gone(v)

    def test_a_base_seen_by_a_refusal_that_was_not_recorded_is_never_created_again(self) -> None:
        for (forge, config), lost in itertools.product(FORGES.items(), (
                (), ("publish_change",), ("publish_change", "integration_sighting"))):
            with self.subTest(forge=forge, lost=lost), _fork(config) as v:
                _git(v.fx.checkout, "branch", "theirs", "main")
                v.place("integ", v.commit("theirs", "theirs")[1])
                with _losing(*lost):
                    res = self._refused(v, "base_moved")
                self.assertEqual((res.get("recorded"), "could not record" in res["error"], res["base_created"], len(v.rows())),
                                 (False, True, False, 0) if lost else (None, False, False, 1), res)
                self.assertIn("Bring the local branch there", res["error"])
                self._gone(v)

    def test_a_publication_that_cannot_announce_its_lookup_does_not_ask_the_fork(self) -> None:
        for (forge, config), second in itertools.product(FORGES.items(), (False, True)):
            with self.subTest(forge=forge, second=second), _fork(config) as v, contextlib.ExitStack() as stack:
                asked = mock.Mock(side_effect=AssertionError("the fork was asked"))

                def lose(v: _Fork = v, stack: Any = stack, asked: Any = asked) -> None:
                    stack.enter_context(_losing("integration_lookup", "publish_change"))
                    v.on = {"read:integ": asked, "list": asked}

                if second:
                    v.on["list"] = lose
                else:
                    lose()
                res = self._refused(v, "unrecorded")
                self.assertEqual((res["recorded"], asked.call_count, res["error"].count("Decision Trail")), (False, 0, 1), res)
                v.on = {}
                stack.close()
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], True)

    def test_a_base_absent_at_every_refused_publication_is_still_created(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                before = len(_trail_rows("integration_lookup"))
                for at, check in (("list", "change_check_failed"), ("read:integ", "base_check_failed"), ("list", "change_check_failed")):
                    v.on = {at: _failed}
                    self._refused(v, check)
                v.on = {}
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], True)
                rows = list(reversed(_trail_rows("integration_lookup")))[before:]
                self.assertEqual([r["result"] for r in rows], ["started", "absent", "started", "failed", *["started", "absent"] * 3])
                self.assertEqual([r["evidence"]["lookup_id"] for r in rows[::2]], [r["evidence"]["lookup_id"] for r in rows[1::2]])
                self.assertEqual((len({r["evidence"]["lookup_id"] for r in rows}), {r["workstream"] for r in rows}), (5, {v.ws}))

    def test_a_base_seen_during_another_open_lookup_is_never_created_again(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                def meanwhile(v: _Fork = v) -> None:
                    """The branch is there only while a start waits for the answer to its own lookup, which is then: none."""
                    v.on = {"list": _failed}
                    v.place("integ", v.integ)
                    with _losing("publish_change"):
                        self._refused(v, "change_check_failed")
                    v.drop("integ")

                v.on["read:integ"] = meanwhile
                self._repeat_start(v)
                self.assertEqual(_trail_rows("integration_lookup")[0]["result"], "absent")
                self._gone(v)

    def test_a_request_that_did_not_see_the_base_leaves_its_first_creation_open(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                v.fx.advance("origin", "main", "newer")
                v.origin = v.fx.remotes()[0]
                for at, error in (("read:integ", "cannot be read"), ("fetch:main", "could not be fetched")):
                    v.on = {at: _failed}  # the second: the fork has none, and the upstream default cannot be fetched
                    for name in ("start", "owner set"):
                        self.assertIn(error, self._look(v, name))
                v.on = {}
                self.assertEqual(_trail_rows("integration_sighting"), [])
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], True)

    def test_a_base_that_only_refused_first_requests_saw_is_never_created_again(self) -> None:
        for forge, config in FORGES.items():
            for name in ("start", "owner set"):
                with self.subTest(name, forge=forge), _fork(config, verified=False) as v:
                    self.assertEqual(_run("integration-branch", v.ws, "--clear")[0], 0)
                    _git(v.fx.checkout, "branch", "other", "main")
                    _git(v.fx.checkout, "branch", "theirs", "main")
                    v.place("other", v.commit("theirs", "theirs")[1])
                    with contextlib.suppress(ValueError):
                        v.fx.start("New", integration_branch="other") if name == "start" else \
                            _run("integration-branch", v.ws, "--set", "other")
                    v.drop("other")
                    self.assertEqual(_run("integration-branch", v.ws, "--set", "other")[0], 0)
                    self.assertIn("other", [r["evidence"]["integration_branch"] for r in _trail_rows("integration_sighting")])
                    v.unit = v.commit(v.unit[0], "again")
                    v.verified(base="other")
                    self._refused(v, "base_disappeared")

    def test_a_base_absent_at_every_repeated_request_is_still_created(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                self._repeat_start(v)
                self._repeat_set(v)
                self.assertEqual(_trail_rows("integration_sighting"), [])
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], True)

    def test_a_repeated_set_that_sees_the_base_keeps_an_unused_approval(self) -> None:
        with _prompting() as approve, _fork(policy="ask") as v:
            v.place("integ", v.integ)
            approve(PUBLISH, v.args())
            self._repeat_set(v)
            self._published(v, v.publish())

    def test_a_base_nobody_saw_is_created_whoever_else_is_bound_to_it(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                self.assertTrue(v.fx.start("Other")["ok"])
                v.on["push:integ"] = lambda: _failed("denied")  # certainly not created: nothing was seen
                self._refused_with_push(v, "base_create_failed")
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], True)

    def _refused_with_push(self, v: _Fork, check: str) -> None:
        res = v.publish()
        self.assertEqual((res["check"], res["refused"], res["base_seen"], res["residual_refs"]), (check, True, None, []), res)
        v.on.clear()

    def test_a_base_that_is_still_there_is_used_after_an_unconfirmed_creation(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                v.after["push:integ"] = lambda: _failed("connection reset")
                self.assertEqual(v.publish()["check"], "base_unconfirmed")
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], False)

    def _timed_out(self, v: _Fork) -> None:
        """The creation of the base got no answer, and the fork does not show the branch yet."""
        res = v.publish()
        self._partial(v, res, "base_unconfirmed")
        for said in (res, v.rows()[-1]["evidence"]):
            self.assertEqual((said["unconfirmed"], said["base_created"], said["base_seen"]), (True, False, None))
        v.on.clear()

    def test_a_base_whose_creation_arrives_after_its_timeout_is_never_created_again(self) -> None:
        from factonio.repos.git_ops import run_git_default

        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                bare = v.fx.bares["fork"]
                hook = bare / "hooks" / "pre-receive"
                hook.parent.mkdir(exist_ok=True)
                hook.write_text("#!/bin/sh\nsleep 2\n", encoding="utf-8")
                hook.chmod(0o755)
                v.on["push:integ"] = lambda v=v, bare=bare: run_git_default(
                    ["push", str(bare), f"{v.integ}:refs/heads/integ"], cwd=v.fx.checkout, timeout=1)
                self._timed_out(v)
                end = time.monotonic() + 30
                while not v.fork("integ") and time.monotonic() < end:
                    time.sleep(0.05)
                self.assertEqual(v.fork("integ"), v.integ)
                hook.unlink()
                self._gone(v)

    def test_a_base_whose_creation_timed_out_is_used_once_it_is_there(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                v.on["push:integ"] = mock.Mock(side_effect=subprocess.TimeoutExpired("git push", 120))
                self._timed_out(v)
                self._no_push(v)  # absent is not proof: it may still arrive
                v.place("integ", v.integ)
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], False)

    def _no_push(self, v: _Fork) -> None:
        pushes = len(v.pushes)
        self.assertEqual((v.publish()["check"], len(v.pushes)), ("base_disappeared", pushes))

    def test_a_unit_push_that_timed_out_is_unconfirmed_and_continues(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config, present=True) as v:
                v.on[f"push:{v.unit[0]}"] = mock.Mock(side_effect=subprocess.TimeoutExpired("git push", 120))
                res = v.publish()
                self._partial(v, res, "push_failed")
                self.assertEqual((res["pushed"], res["unconfirmed"]), (False, True))
                v.on.clear()
                self._published(v, v.publish())

    def test_only_a_definite_refusal_proves_that_a_push_did_not_arrive(self) -> None:
        from factonio.repos.publish_rules import push_refused

        for code, text, refused in (
            (1, "!\ta:refs/heads/x\t[remote rejected] (pre-receive hook declined)\nerror: failed to push some refs", True),
            (1, " ! [rejected]        a -> x (non-fast-forward)", True),
            (1, "remote: timed out\n ! [remote rejected] a -> x (hook declined)", True),
            (1, "!\ta:refs/heads/x\t[rejected] (stale info)", False),
            (1, "!\ta:refs/heads/x\t[remote rejected] (reference already exists)", False),
            (1, "!\ta:refs/heads/x\t[remote failure] (remote failed to report status)", False),
            (128, "git@host: Permission denied (publickey).\nfatal: Could not read from remote repository.", True),
            (128, "fatal: unable to access 'https://host/a/': The requested URL returned error: 403", True),
            (128, "fatal: unable to access 'https://host/a/': The requested URL returned error: 408", False),
            (128, "error: RPC failed; HTTP 502 curl 22 The requested URL returned error: 502", False),
            (128, "remote: denied\nfatal: the remote end hung up unexpectedly", False),
            (1, "error: failed to push some refs to 'fix/denied'", False), (-9, "denied", False), (1, "", False),
        ):
            with self.subTest(text=text):
                self.assertIs(push_refused(code, text), refused)

    def test_only_a_cause_that_needs_no_check_proves_that_no_change_was_opened(self) -> None:
        from factonio.repos.publish_rules import CREATE_CAUSES, NOT_OPENED

        self.assertEqual({code for code, text in CREATE_CAUSES.items() if "heck {forge}" not in text}, NOT_OPENED)

    def test_a_local_ref_named_like_a_pushed_commit_stops_before_any_push(self) -> None:
        for forge, config in FORGES.items():
            for kind in ("branch", "tag"):
                with self.subTest(forge=forge, kind=kind), _fork(config) as v:
                    for name, tip in ((v.integ, v.unit[1]), (v.unit[1], v.integ)):
                        _git(v.fx.checkout, kind, name, tip)
                        self._refused(v, "ambiguous_ref")
                        _git(v.fx.checkout, kind, "-D" if kind == "branch" else "-d", name)
                    self._published(v, v.publish())

    def test_a_branch_moved_after_its_push_is_reported_where_it_is(self) -> None:
        for branch, check in (("integ", "base_moved"), ("unit", "branch_conflict")):
            with self.subTest(branch), _fork() as v:
                name = v.unit[0] if branch == "unit" else branch
                _git(v.fx.checkout, "branch", "theirs", "main")
                v.after[f"push:{name}"] = partial(v.place, name, v.commit("theirs", "theirs")[1])
                self._partial(v, v.publish(), check, *(("integ", name) if branch == "unit" else (name,)))

    def test_a_unit_verified_against_an_older_base_waits_for_a_new_round(self) -> None:
        with _fork(present=True) as v:
            _git(v.fx.checkout, "branch", "theirs", "integ")
            v.place("integ", v.commit("theirs", "theirs")[1])
            self._refused(v, "base_moved")

    def test_a_racing_creator_wins(self) -> None:
        for name in ("same commit", "another commit"):
            with self.subTest(name), _fork() as v:
                _git(v.fx.checkout, "branch", "theirs", "main")
                theirs = v.integ if name == "same commit" else v.commit("theirs", "theirs")[1]
                v.on["push:integ"] = partial(v.place, "integ", theirs)
                res = v.publish()
                self.assertEqual((res["check"], res["refused"], res["base_created"], res["residual_refs"]),
                                 ("base_race", True, False, []), res)
                self.assertEqual((v.fork("integ"), v.fork(v.unit[0]), v.creates), (theirs, "", []))

    def test_a_default_branch_is_neither_base_nor_unit(self) -> None:
        with _fork() as v:
            for default in ("integ", v.unit[0]):
                with self.subTest(default=default):
                    v.fx.fork_default = default
                    self._refused(v, "default_branch")
            v.fx.fork_default = None
            self._refused(v, "fork")
            self._refused(v, None, branch="main", expected_head_sha=v.fx.main)

    def test_a_branch_on_the_fork_is_never_overwritten(self) -> None:
        with _fork(present=True) as v:
            _git(v.fx.checkout, "branch", "theirs", "main")
            theirs = v.commit("theirs", "theirs")[1]
            v.place(v.unit[0], theirs)
            self._refused(v, "branch_conflict")
            v.drop(v.unit[0])
            v.on[f"push:{v.unit[0]}"] = lambda: v.place(v.unit[0], theirs)
            res = v.publish()
            self.assertEqual((res["check"], res["pushed"], res["residual_refs"], v.fork(v.unit[0])),
                             ("push_failed", False, [], theirs), res)

    def test_a_change_of_terms_between_writes_stops_the_next_one(self) -> None:
        with _fork() as v:
            v.after["push:integ"] = lambda: _set_repo_field(v.fx.slug, integration_publish_policy="ask")
            self._partial(v, v.publish(), "terms_changed", "integ")
            self.assertEqual((v.fork(v.unit[0]), v.creates), ("", []))

    def test_a_failed_creation_names_the_branches_it_left_and_the_next_call_continues(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                v.on["create"] = _rejected
                res = v.publish()
                self._partial(v, res, "create_failed", "integ", v.unit[0])
                self.assertEqual((res["pushed"], res["created"], res["unconfirmed"], res["change_id"]), (True, False, False, None))
                del v.on["create"]
                pushes = len(v.pushes)
                self._published(v, v.publish())
                self.assertEqual((len(v.pushes), len(v.changes)), (pushes, 1))

    def test_an_unanswered_creation_is_unconfirmed_and_never_repeated(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config, present=True) as v:
                v.after["create"] = lambda: _failed("timed out")
                res = v.publish()
                self._partial(v, res, "create_failed", v.unit[0])
                self.assertEqual((res["created"], res["unconfirmed"]), (False, True))
                again = v.publish()
                self.assertEqual((again["published"], again["reconciled"], again["change_id"]), (True, True, 7), again)
                self.assertEqual((len(v.creates), len(v.changes)), (1, 1))

    def test_a_change_that_reads_back_differently_is_not_a_publication(self) -> None:
        for forge, config in FORGES.items():
            for name, over in {"head": {"sha": "b" * 40}, "base": {"base": "trunk"}, "source": {"source": "else/app"}}.items():
                with self.subTest(forge=forge, wrong=name), _fork(config, present=True) as v:
                    v.after["create"] = lambda over=over: v.changes[-1].update(over)
                    res = v.publish()
                    self._partial(v, res, "readback_failed", v.unit[0])
                    self.assertEqual((res["created"], res["unconfirmed"]), (True, True))

    def test_a_push_without_an_answer_is_reported_as_what_the_fork_shows(self) -> None:
        with self.subTest("it arrived"), _fork(present=True) as v:
            v.after[f"push:{v.unit[0]}"] = lambda: _failed("connection reset")
            self._partial(v, v.publish(), "push_failed", v.unit[0])
        with self.subTest("nobody knows"), _fork(present=True) as v:
            def lost() -> Any:
                v.on[f"read:{v.unit[0]}"] = lambda: _failed("offline")
                return _failed("connection reset")

            v.on[f"push:{v.unit[0]}"] = lost
            res = v.publish()
            self._partial(v, res, "push_failed")
            self.assertEqual((res["pushed"], res["unconfirmed"]), (False, True))
        for forge, config in FORGES.items():
            with self.subTest("the base", forge=forge), _fork(config) as v:
                v.after["push:integ"] = lambda: _failed("connection reset")
                res = v.publish()
                self._partial(v, res, "base_unconfirmed", "integ")
                self.assertEqual((res["unconfirmed"], res["base_created"], res["residual_refs"][0]["sha"], v.fork(v.unit[0])),
                                 (True, False, v.integ, ""))
            with self.subTest("nobody knows about the base", forge=forge), _fork(config) as v:
                def unread() -> Any:
                    v.on["read:integ"] = lambda: _failed("offline")
                    return _failed("connection reset")

                v.after["push:integ"] = unread
                res = v.publish()
                self._partial(v, res, "base_unconfirmed")
                self.assertEqual((res["unconfirmed"], res["base_created"], res["base_seen"]), (True, False, None))

    def test_a_crash_after_a_push_still_reports_what_is_on_the_fork(self) -> None:
        from factonio.repos import publish_fork

        with _fork() as v:
            v.after[f"push:{v.unit[0]}"] = lambda: crash.start() and None
            crash = mock.patch.object(publish_fork, "unit_evidence", side_effect=sqlite3.OperationalError("disk I/O error"))
            try:
                res = v.publish()
            finally:
                crash.stop()
            self._partial(v, res, "interrupted", "integ", v.unit[0])
            self.assertEqual((res["pushed"], res["unconfirmed"], "disk" in res["error"]), (True, True, False))
            self._published(v, v.publish())

    def test_what_the_trail_cannot_record_is_not_published(self) -> None:
        with _fork() as v:
            with _losing("publish_change"):
                res = v.publish()
            self.assertEqual((res["ok"], res["published"], res["recorded"], res["check"], res["change_id"]),
                             (False, False, False, "unrecorded", 7), res)
            self.assertEqual([r["branch"] for r in res["residual_refs"]], ["integ", v.unit[0]])
            self.assertEqual(v.rows(), [])
            again = v.publish()
            self.assertEqual((self._published(v, again)["evidence"]["reconciled"], len(v.changes)), (True, 1))

    def test_a_publication_the_trail_cannot_announce_writes_nothing(self) -> None:
        from factonio import trail

        for (forge, config), present in itertools.product(FORGES.items(), (False, True)):
            with _fork(config, present=present) as v:
                for name, fault in {"append fails": _losing("publish_intent", "publish_change"),
                                    "not recorded": mock.patch.object(trail, "record_transition", return_value=None),
                                    "locked": _unwritable_trail(v.fx, "locked")}.items():
                    with self.subTest(name, forge=forge, present=present), fault, \
                            mock.patch.multiple(trail, _BUSY_TIMEOUT_MS=5, _DURABLE_DEADLINE_S=0.2):
                        self.assertIs(self._refused(v, "unrecorded")["recorded"], False)
                self.assertEqual(self._published(v, v.publish())["evidence"]["base_created"], not present)

    def test_the_intent_is_recorded_before_the_first_write_and_names_what_was_there(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                v.change(v.unit[0], "trunk", state="closed", sha=v.unit[1])
                intents: list[dict[str, Any]] = []
                v.on["push:integ"] = lambda intents=intents: intents.extend(_trail_rows("publish_intent"))
                row = self._published(v, v.publish())
                (intent,), (asked, _) = intents, _trail_rows("publish_intent")  # newest first
                same = ("attempt_id", "target", "target_repo", "workstream", "binding_revision", "branch", "base_branch",
                        "head_sha", "base_sha")
                self.assertEqual({k: intent["evidence"][k] for k in same}, {k: row["evidence"][k] for k in same})
                self.assertEqual({k: intent["evidence"][k] for k in ("unconfirmed", "base_seen", "changes_before", "change_id")},
                                 {"unconfirmed": True, "base_seen": None, "changes_before": None, "change_id": None})
                self.assertEqual({k: asked["evidence"][k] for k in ("attempt_id", "changes_before", "change_id", "base_created")},
                                 {"attempt_id": row["evidence"]["attempt_id"], "changes_before": [7], "change_id": None,
                                  "base_created": True})

    def _lose_outcome(self, v: _Fork, how: str) -> None:
        """One publication that wrote to the fork, of which only the intent is recorded."""
        if how == "interrupted":
            with self.assertRaises(KeyboardInterrupt):
                v.publish()
        else:
            with _losing("publish_change"):
                res = v.publish()
            self.assertEqual((res["ok"], res["published"], res["recorded"]), (False, False, False), res)
        self.assertEqual((v.rows(), len({r["evidence"]["attempt_id"] for r in _trail_rows("publish_intent")})), ([], 1))
        v.on.clear()
        v.after.clear()

    def _lose_created(self, v: _Fork, how: str) -> None:
        if how != "answered":
            v.after["create"] = _interrupted if how == "interrupted" else partial(_failed, "timed out")
        self._lose_outcome(v, how)
        self.assertEqual([c["id"] for c in v.changes], [7])

    def test_a_change_whose_outcome_was_never_recorded_is_never_doubled(self) -> None:
        for (forge, config), how in itertools.product(FORGES.items(), ("answered", "unanswered", "interrupted")):
            with self.subTest(forge=forge, how=how), _fork(config) as v:
                self._lose_created(v, how)
                for state in ("closed", "merged", "merged"):  # a refusal settles nothing
                    v.changes[0].update(base="trunk", state=state, sha=v.unit[1])
                    self._no_second(v, "change_settled", "7", state)
                v.changes[0].update(base="integ", state="open")
                again = v.publish()
                self.assertEqual((again["reconciled"], self._published(v, again)["evidence"]["change_id"]), (True, 7))
                v.change(v.unit[0], "trunk", state="closed", sha=v.unit[1])  # the lost creation is accounted for
                self.assertEqual((v.publish()["change_id"], len(v.creates)), (7, 1))

    def test_a_change_interrupted_after_both_branches_were_there_is_never_doubled(self) -> None:
        for forge, config in FORGES.items():
            for stop in (_interrupted, mock.Mock(side_effect=RuntimeError("boom"))):
                with self.subTest(forge=forge, stop=str(stop)), _fork(config, present=True) as v:
                    v.place(*v.unit)
                    v.after["create"] = stop
                    with contextlib.suppress(KeyboardInterrupt):
                        self.assertIs(v.publish()["published"], False)
                    v.after.clear()
                    v.changes[0].update(base="trunk", state="merged", sha=v.unit[1])
                    self._no_second(v, "change_settled", "7")

    def test_a_change_that_was_there_before_an_unrecorded_attempt_is_not_its_own(self) -> None:
        for forge, config in FORGES.items():
            for how, fault in {"denied": _rejected, "interrupted": _interrupted}.items():
                with self.subTest(forge=forge, how=how), _fork(config) as v:
                    v.change(v.unit[0], "trunk", state="closed", sha=v.unit[1])
                    v.on["create"] = fault
                    self._lose_outcome(v, how)
                    self._no_second(v, "change_unconfirmed")  # no row says that the forge did not open one
                    v.change(v.unit[0], "integ")
                    self.assertEqual(self._published(v, v.publish())["evidence"]["change_id"], 8)

    def test_a_publication_interrupted_before_it_asked_for_a_change_goes_on(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config, present=True) as v:
                v.after[f"push:{v.unit[0]}"] = _interrupted
                self._lose_outcome(v, "interrupted")
                self.assertEqual((self._published(v, v.publish())["evidence"]["change_id"], len(v.creates)), (7, 1))

    def _close_during_push(self, v: _Fork) -> Callable[[], None]:
        """#7 is open for an older commit of the Unit and is closed while the next publication pushes the new one."""
        old = v.unit[1]
        self.assertEqual(v.publish()["change_id"], 7)
        v.unit = v.commit(v.unit[0], "fixed")
        v.verified()
        return lambda: v.changes[0].update(state="closed", sha=old)

    def test_a_change_opened_after_the_known_one_was_closed_is_never_doubled(self) -> None:
        for (forge, config), how, during in itertools.product(FORGES.items(), ("interrupted", "row lost"), (True, False)):
            with self.subTest(forge=forge, how=how, during=during), _fork(config, present=True) as v:
                close = self._close_during_push(v)
                if during:
                    v.on[f"push:{v.unit[0]}"] = close
                else:
                    close()
                if how == "interrupted":
                    v.after["create"] = _interrupted
                with _losing("publish_change"), contextlib.suppress(KeyboardInterrupt):
                    self.assertIs(v.publish()["published"], False)
                v.on.clear()
                v.after.clear()
                v.changes[1].update(base="trunk", state="closed", sha=v.unit[1])
                res = v.publish()
                self.assertEqual((res.get("check"), res["published"], [c["id"] for c in v.changes]), ("change_settled", False, [7, 8]))

    def test_a_creation_the_trail_cannot_announce_is_not_requested(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config, present=True) as v, contextlib.ExitStack() as stack:
                close = self._close_during_push(v)

                def lose(close: Any = close, stack: Any = stack) -> None:
                    close()
                    stack.enter_context(_losing("publish_intent"))

                v.on[f"push:{v.unit[0]}"] = lose
                res = v.publish()
                self.assertEqual((res["check"], res["published"], res["pushed"], res["unconfirmed"], len(v.creates)),
                                 ("unrecorded", False, True, False, 1), res)
                self.assertIn("no Change was opened", res["error"])
                stack.close()
                self.assertEqual((v.publish()["change_id"], len(v.creates)), (8, 2))

    def test_a_base_whose_outcome_was_never_recorded_is_never_created_again(self) -> None:
        histories: dict[str, tuple[str, str, Callable[[], Any]]] = {
            "created, no Change": ("denied", "create", _failed), "creation interrupted": ("interrupted", "push:integ", _interrupted),
            "Change interrupted": ("interrupted", "create", _interrupted)}
        for forge, config in FORGES.items():
            for (name, (how, at, fault)), seen in itertools.product(histories.items(), (False, True)):
                if seen and at == "push:integ":
                    continue
                with self.subTest(name, forge=forge, seen=seen), _fork(config) as v:
                    if seen:
                        v.place("integ", v.integ)
                    (v.after if at == "push:integ" else v.on)[at] = fault
                    self._lose_outcome(v, how)
                    self.assertEqual(v.fork("integ"), v.integ)
                    self._gone(v)

    def test_a_publication_stopped_before_any_write_keeps_only_what_it_saw(self) -> None:
        def stopped(v: _Fork, stop: type[BaseException]) -> None:
            v.on["list"] = mock.Mock(side_effect=stop)
            with contextlib.suppress(KeyboardInterrupt):
                self.assertFalse(v.publish()["ok"])
            self.assertEqual((v.pushes, _trail_rows("publish_intent")), ([], []))
            v.on.clear()

        for forge, config in FORGES.items():
            for stop in (KeyboardInterrupt, RuntimeError):
                with self.subTest("seen", forge=forge, stop=stop.__name__), _fork(config) as v:
                    v.place("integ", v.integ)
                    stopped(v, stop)
                    self._gone(v)
            with self.subTest("absent", forge=forge), _fork(config) as v:
                stopped(v, KeyboardInterrupt)
                stopped(v, RuntimeError)
                self.assertIs(self._published(v, v.publish())["evidence"]["base_created"], True)

    def test_changes_that_cannot_be_told_apart_stop_before_a_push(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config, present=True) as v:
                v.on["list"] = _failed
                self._refused(v, "change_check_failed")
                del v.on["list"]
                v.change(v.unit[0], "integ", state="merged", sha=v.unit[1])
                self._refused(v, "change_settled")
                v.changes.clear()
                for _ in range(2):
                    v.change(v.unit[0], "integ", sha=v.unit[1])
                self._refused(v, "change_ambiguous")
                v.changes.clear()
                v.change(v.unit[0], "integ", sha="b" * 40, source="else/app")  # somebody's own fork, same branch names
                res = v.publish()
                if forge == "gitlab":  # two open ones answer its readback; the next call tells them apart
                    self._partial(v, res, "readback_failed", v.unit[0])
                    res = v.publish()
                self.assertEqual((res["published"], res["change_id"], len(v.creates)), (True, 8, 1), res)

    def _no_second(self, v: _Fork, check: str, *named: str) -> None:
        pushes, before = len(v.pushes), json.dumps(v.changes)
        res = v.publish()
        self.assertEqual((res["check"], res["refused"], res["published"]), (check, True, False), res)
        self.assertEqual((len(v.pushes), len(v.creates), json.dumps(v.changes)), (pushes, 1, before))
        for text in named:
            self.assertIn(text, res["error"])

    def test_a_change_that_was_retargeted_is_never_doubled(self) -> None:
        for forge, config in FORGES.items():
            for early in (False, True):
                with self.subTest(forge=forge, before_readback=early), _fork(config, present=True) as v:
                    if early:
                        v.after["create"] = lambda: v.changes[-1].update(base="trunk")
                    self.assertEqual(v.publish().get("check"), "readback_failed" if early else None)
                    v.after.clear()
                    v.changes[0]["base"] = "trunk"
                    for _ in range(2):  # a refusal does not wear off
                        self._no_second(v, "change_conflict", "7", "'trunk'", "'integ'")
                    v.changes[0]["state"] = "merged"
                    self._no_second(v, "change_settled", "7")
                    v.changes[0].update(state="open", base="integ")
                    again = v.publish()
                    self.assertEqual((again["published"], again["reconciled"], again["change_id"], len(v.creates)),
                                     (True, True, 7, 1), again)

    def _lose_answer(self, v: _Fork, *, listing: bool, **over: Any) -> dict[str, Any]:
        """The creation opens #7 (changed by ``over`` at once), but its answer is lost, and without ``listing`` the next
        read of the Changes too."""
        def late() -> Any:
            v.changes[-1].update(over)
            if not listing:
                v.on["list"] = lambda: _failed("offline")
            return _failed("timed out")

        v.after["create"] = late
        res = v.publish()
        self._partial(v, res, "create_failed", v.unit[0])
        found = (v.changes[-1]["id"], v.url(v.changes[-1])) if listing else (None, None)
        self.assertEqual((res["created"], res["unconfirmed"], res["change_id"], res["url"]), (False, True, *found), res)
        row = v.rows()[-1]["evidence"]
        self.assertEqual((row["unconfirmed"], row["change_id"], row["url"]), (True, *found))
        v.on.clear()
        v.after.clear()
        return res

    def test_a_change_whose_creation_got_no_answer_is_never_doubled(self) -> None:
        for forge, config in FORGES.items():
            for listing in (True, False):
                for state in ("closed", "merged"):
                    with self.subTest(forge=forge, listing=listing, state=state), _fork(config, present=True) as v:
                        self._lose_answer(v, listing=listing)
                        v.changes[0].update(base="trunk", state=state, sha=v.unit[1])
                        for _ in range(2):
                            self._no_second(v, "change_settled", "7", state)

    def test_a_change_settled_elsewhere_before_the_failed_creation_is_read_back_is_kept(self) -> None:
        for forge, config in FORGES.items():
            for over, check in (({"state": "merged"}, "change_settled"), ({}, "change_conflict")):
                with self.subTest(forge=forge, check=check), _fork(config, present=True) as v:
                    self._lose_answer(v, listing=True, base="trunk", sha=v.unit[1], **over)
                    self._no_second(v, check, "7")

    def test_an_open_change_whose_creation_got_no_answer_is_published_once(self) -> None:
        for forge, config in FORGES.items():
            for listing in (True, False):
                with self.subTest(forge=forge, listing=listing), _fork(config, present=True) as v:
                    self._lose_answer(v, listing=listing)
                    again = v.publish()
                    self.assertEqual((again["reconciled"], self._published(v, again)["evidence"]["change_id"]), (True, 7))
                    v.change(v.unit[0], "trunk", state="closed", sha=v.unit[1])  # the lost creation is accounted for
                    self.assertEqual((v.publish()["change_id"], len(v.creates)), (7, 1))

    def test_a_crash_while_creating_the_change_counts_as_an_unanswered_creation(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config, present=True) as v:
                v.after["create"] = mock.Mock(side_effect=RuntimeError("boom"))
                self._partial(v, v.publish(), "interrupted", v.unit[0])
                v.after.clear()
                v.changes[0].update(base="trunk", state="merged", sha=v.unit[1])
                self._no_second(v, "change_settled", "7")

    def test_an_unrelated_closed_change_never_stands_for_a_failed_creation(self) -> None:
        def denied(v: _Fork) -> Any:
            return _failed("HTTP 403: denied")

        def unread(v: _Fork) -> Any:
            v.on["list"] = lambda: _failed("offline")
            return _failed("timed out")

        for forge, config in FORGES.items():
            for fault, unconfirmed in ((denied, False), (unread, True)):
                with self.subTest(forge=forge, unconfirmed=unconfirmed), _fork(config, present=True) as v:
                    v.change(v.unit[0], "trunk", state="closed", sha=v.unit[1])  # there before: nobody's lost creation
                    v.on["create"] = partial(fault, v)
                    res = v.publish()
                    self.assertEqual((res["check"], res["unconfirmed"], res["change_id"]), ("create_failed", unconfirmed, None), res)
                    v.on.clear()
                    if unconfirmed:
                        self._no_second(v, "change_unconfirmed")
                        v.change(v.unit[0], "integ")
                    self.assertEqual(self._published(v, v.publish())["evidence"]["change_id"], 8)

    def test_a_creation_that_may_still_complete_is_awaited_and_never_repeated(self) -> None:
        late: dict[str, tuple[dict[str, Any], Optional[str]]] = {
            "open": ({"base": "integ"}, None), "retargeted": ({"base": "trunk"}, "change_conflict"),
            "closed": ({"base": "trunk", "state": "closed"}, "change_settled"),
            "merged": ({"base": "trunk", "state": "merged"}, "change_settled")}
        answers = itertools.cycle(("timed out after 60 seconds", "HTTP 504: Gateway Timeout", "connection reset by peer", "?"))
        for (forge, config), (name, (over, check)) in itertools.product(FORGES.items(), late.items()):
            with self.subTest(name, forge=forge), _fork(config, present=True) as v:
                v.change(v.unit[0], "trunk", state="closed", sha=v.unit[1])  # there before: nobody's lost creation
                v.on["create"] = partial(_failed, next(answers))
                res = v.publish()  # the listing right after it shows nothing new
                self._partial(v, res, "create_failed", v.unit[0])
                for said in (res, v.rows()[-1]["evidence"]):
                    self.assertEqual((said["unconfirmed"], said["changes_before"], said["change_id"]), (True, [7], None))
                v.on.clear()
                for _ in range(2):  # a refusal does not wear off
                    self._no_second(v, "change_unconfirmed", "'integ'")
                v.change(v.unit[0], sha=v.unit[1], **over)
                if check is None:
                    self.assertEqual((self._published(v, v.publish())["evidence"]["change_id"], len(v.creates)), (8, 1))
                else:
                    self._no_second(v, check, "8")

    def test_a_recorded_change_that_is_no_longer_the_forks_own_is_never_replaced(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config, present=True) as v:
                self.assertTrue(v.publish()["published"])
                v.changes[0]["source"] = "else/app"
                self._no_second(v, "change_unidentified", "7")
                v.changes.clear()
                self._no_second(v, "change_unidentified", "7")

    def test_another_open_change_of_the_same_branch_stops_before_a_push(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                theirs = v.change(v.unit[0], "trunk", sha=v.unit[1])
                self.assertIn("'trunk'", self._refused(v, "change_conflict")["error"])
                theirs["state"] = "closed"  # never recorded as this Unit's: it delivered nothing here
                self.assertEqual(self._published(v, v.publish())["evidence"]["change_id"], 8)

    def test_a_change_from_another_repository_to_another_base_is_not_this_one(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config) as v:
                v.change(v.unit[0], "trunk", sha="b" * 40, source="else/app")
                self.assertEqual(self._published(v, v.publish())["evidence"]["change_id"], 8)

    def test_competing_requests_open_one_change(self) -> None:
        with _fork() as v, ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: v.publish(), range(4)))
            self.assertEqual([r.get("published") for r in results], [True] * 4, results)
            self.assertEqual((sorted(r["reconciled"] for r in results), len(v.changes)), ([False, True, True, True], 1))
            self.assertEqual([branch for _, branch, _ in v.pushes], ["integ", v.unit[0]])

    def test_without_the_delivery_locks_nothing_is_read_or_written(self) -> None:
        with _fork() as v, mock.patch("factonio.repos.pause_gate.repos_store_lock", side_effect=OSError("denied")):
            self._refused(v, "state_unknown")

    def test_a_worker_and_a_paused_workstream_publish_nothing(self) -> None:
        from factonio.orchestrator import pause_workstream

        with _fork() as v:
            with mock.patch.dict("os.environ", {"HERMES_KANBAN_TASK": "t_worker"}):
                self.assertIn("owner-only", self._refused(v, None)["error"])
            pause_workstream(v.ws, why="wait")
            self._refused(v, None)

    def test_a_cleared_binding_ends_fork_publication(self) -> None:
        with _fork() as v:
            self.assertEqual(_run("integration-branch", v.ws, "--clear")[0], 0)
            self._refused(v, None)

    def test_a_direct_publication_never_creates_a_missing_base(self) -> None:
        with _fork(verified=False) as v:
            ws, branch, sha = v.plain()
            v.finish(v.verify(branch, "main", ws=ws))
            v.on["read:main"] = lambda: subprocess.CompletedProcess([], 2, "", "")
            res = self._refused(v, "base_missing", workstream=ws, target=None, branch=branch, expected_head_sha=sha)
            self.assertNotIn("target", res)
            self.assertNotIn("target", v.rows()[-1]["evidence"])