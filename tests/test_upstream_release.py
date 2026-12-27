"""The combined release of a Workstream: one Change from the fork's integration branch into the upstream default branch, its
proof, gate, landing and record. ``-k UpstreamReleaseFlow`` is normal use, ``-k UpstreamReleaseGuard`` refusal, races and
partial failure, ``-k UpstreamReleaseProof`` which recorded evidence proves it.

Real Git histories, offline: the in-memory GitHub or GitLab of `test_fork_land` serves the fork and the upstream, each with
its own Changes, both numbered from 7. A push to the upstream fails the test."""

from __future__ import annotations

import contextlib
import io
import itertools
import json
import sqlite3
import subprocess
import unittest
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Optional
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

from tests._env import WORKER_ORIGINS, worker_origin
from tests._repo_fixtures import _git, _set_repo_field, _trail_rows
from tests.test_fork_land import _Land, _now, LAND, OTHER
from tests.test_fork_publish import _failed, _fork, _losing, _rejected, FORGES, PROJECTS, PUBLISH, ZERO
from tests.test_integration_delivery import _prompting
from tests.test_integration_verify import _checks, PANEL, POLICY
from tests.test_integration_workflow import _Flow, _run, GITHUB
from tests.test_journey_receipts import _hook_result, _journey


def _journeys(base: str, review_by: Optional[date] = None, day: Optional[date] = None) -> Callable[..., dict[str, Any]]:
    """Passing local checks whose journeys were measured on ``day`` (today) against ``base``; with ``review_by`` one only passes
    under a ceiling until that day."""
    from factonio.harness.journey_receipt import journey_receipt_fields

    as_of = (day or datetime.now(timezone.utc).date()).isoformat()
    ceiling = {} if review_by is None else {"verdict": "within_ceiling", "value_ms": 2500.0, "target_met": False,
                                            "ceiling_ms": 3000, "review_by": review_by.isoformat()}
    fields = journey_receipt_fields([_hook_result(_journey("app.cold", **ceiling), as_of=as_of)], base)
    return lambda *_, **__: {**_checks()(), **fields}


def _push(ref: str, before: Any, after: str) -> dict[str, Any]:
    """What GitLab records of one push to a branch."""
    return {"action_name": "pushed to", "push_data": {"action": "pushed", "ref_type": "branch", "ref": ref, "commit_from": before,
                                                      "commit_to": after}}


class _Release(_Land):
    """A `_Land` whose forge also has the upstream. ``books`` holds the Changes of each repository; ``head`` is the commit
    of the integration branch that was verified."""

    def __init__(self, fx: _Flow, present: bool) -> None:
        super().__init__(fx, present)
        self.upstream, self.home = fx.config["upstream"].removeprefix("https://gitlab.com/"), self.repo
        self.books: dict[str, list[dict[str, Any]]] = {self.home: self.changes, self.upstream: [], "you/app": []}
        self.head = self.integ
        self.activity: list[dict[str, Any]] = []  # what GitHub records of each merge into the upstream, newest first
        self.events: list[dict[str, Any]] = []  # what GitLab records of each push to the upstream, newest first

    # --- the forge ---

    def forge(self, args: list[str], **kw: Any) -> Any:
        path = args[3] if args[:2] == ["api", "--method"] else ""
        if args[0] == "api" and "/activity?" in args[1]:
            return self._fault("activity", self.on) or self._activity(args)
        if "POST" in args:
            self._ask(next(name for name, i in PROJECTS.items() if i == json.loads(kw["input_text"])["target_project_id"]))
            return self._open(args, json.loads(kw["input_text"]))
        if "/events?" in path:
            assert self._asked(args, path) == self.upstream and "action=pushed&" in path, path
            asked = parse_qs(urlsplit(path).query)
            size, page = int(asked["per_page"][0]), int(asked["page"][0])
            first = (page - 1) * size
            rows = [{"id": len(self.events) - at, **e} for at, e in enumerate(self.events[first:first + size], first)]
            return self._fault("events", self.on) or self._json(args, rows)
        if "/pipelines/" not in path:  # those of the Change just read
            self._ask(self._asked(args, path))
        if path.count("/") == 1:
            body = {"id": PROJECTS[self.repo], "path_with_namespace": self.repo, "web_url": None,
                    "default_branch": self.fx.fork_default if self.repo == self.home else "main"}
            return self._json(args, body)
        if "/repository/branches/" in path:
            return self._json(args, {"commit": {"id": self.fx.ref(unquote(path.rsplit("/", 1)[1]), self._bare())}})
        if args[:2] == ["pr", "create"] and self.repo == self.upstream:
            owner, _, head = args[args.index("--head") + 1].partition(":")
            assert owner == self.home.split("/")[0], "the head names the fork's owner"
            return self._open(args, {"source_branch": head, "target_branch": args[args.index("--base") + 1],
                                     "title": "Draft: " if "--draft" in args else ""})
        return super().forge(args, **kw)

    def _activity(self, args: list[str]) -> Any:
        """As GitHub: the next page is only reached by the cursor in the ``Link`` header, and ``page`` changes nothing."""
        asked = parse_qs(urlsplit(args[1]).query)
        of_main = args[1].startswith(f"repos/{self.upstream}/activity?ref=refs%2Fheads%2Fmain&activity_type=pr_merge&")
        start, size = int(asked.get("after", ["0"])[0]), int(asked["per_page"][0])
        rows = self.activity[start:start + size] if of_main else []
        link = f'Link: <https://api.github.com/x?after={start + size}>; rel="next"\n' if of_main and self.activity[start + size:] else ""
        head = f"HTTP/2.0 200 OK\n{link}\n" if "--include" in args else ""
        return subprocess.CompletedProcess(args, 0, head + json.dumps(rows), "")

    def git(self, args: list[str], **kw: Any) -> Any:
        done = super().git(args, **kw)
        if args[0] == "fetch" and "origin" in args:  # served from a path, which moves no remote-tracking branch
            _git(self.fx.checkout, "fetch", "-q", str(self.fx.bares["origin"]), "+refs/heads/main:refs/remotes/origin/main")
        return done

    def _ask(self, repo: str) -> None:
        self.repo, self.changes = repo, self.books[repo]

    def _asked(self, args: list[str], path: str) -> str:
        if path:
            name = unquote(path.split("?")[0].split("/")[1])
            return next((repo for repo, i in PROJECTS.items() if str(i) == name), name)
        if args[:2] == ["api", "graphql"]:
            values = dict(a.split("=", 1) for a in args if "=" in a)
            return f"{values['owner']}/{values['name']}"
        named = args[args.index("--repo") + 1] if "--repo" in args else args[2]
        return named.removeprefix("https://gitlab.com/") if args[0] != "api" else self.repo

    def _open(self, args: list[str], asked: dict[str, Any]) -> Any:
        return self._made(args, asked["title"], asked["source_branch"], asked["target_branch"], asked["title"].startswith("Draft: "),
                          (lambda made: self._json(args, self._mr(made))) if args[0] == "api" else None)

    def _mr(self, c: dict[str, Any]) -> dict[str, Any]:
        found = super()._mr(c)
        return {**found, "diff_refs": {**found["diff_refs"], "base_sha": c.get("onto", self.integ)}}

    def merge(self, change: dict[str, Any], squash: bool = True) -> None:
        if self.repo == self.upstream:
            _git(self.fx.bares["origin"], "fetch", "-q", str(self.fx.bares["fork"]), self._sha(change))
            change["onto"] = self.fx.ref("main", self.fx.bares["origin"])
        super().merge(change, squash)
        self._merged(change)

    def _merged(self, change: dict[str, Any]) -> None:
        self.origin = self.fx.remotes()[0]
        if self.repo == self.upstream:
            self.activity.insert(0, {"before": change["onto"], "after": change["merge"]})
            self._pushed(change["onto"])

    def _pushed(self, before: str) -> None:
        self.origin = self.fx.remotes()[0]
        self.events.insert(0, _push("main", before, self.fx.ref("main", self.fx.bares["origin"])))

    def outside(self, shape: str) -> None:
        """Somebody merges the open release in the forge's web page. A fast-forward makes no commit, and GitLab names none."""
        change, seed = self.released, self.fx.seed
        if shape in ("squash", "merge"):
            return self.merge(change, squash=shape == "squash")
        change["onto"] = self.fx.ref("main", self.fx.bares["origin"])
        tip = head = self._sha(change)
        if shape == "rebase":
            _git(seed, "fetch", "-q", "--all")
            _git(seed, "checkout", "-q", "--detach", "origin/main")
            with mock.patch.dict("os.environ", {"GIT_COMMITTER_NAME": "forge"}):  # so even an unmoved base gives new commits
                _git(seed, "cherry-pick", "--empty=drop", f"origin/main..{head}")
            tip = _git(seed, "rev-parse", "HEAD")
        _git(seed, "push", "-q", "origin", f"{tip}:refs/heads/main")
        change.update(state="merged", sha=head, at=_now(), merge=tip if shape == "rebase" else None)
        self._merged(change)

    # --- the caller's side ---

    @property
    def released(self) -> dict[str, Any]:
        """The one upstream Change."""
        self._ask(self.upstream)
        (change,) = self.changes
        return change

    def args(self, **over: Any) -> dict[str, Any]:
        return super().args(**{"target": "upstream", "from_integration": True, "branch": "integ",
                               "expected_head_sha": self.head, "title": "Collected work", **over})

    def land_args(self, **over: Any) -> dict[str, Any]:
        return super().land_args(**{"target": "upstream", "expected_head_sha": self.head, **over})

    def gate(self, **over: Any) -> dict[str, Any]:
        return super().gate(**{"target": "upstream", **over})

    def deliver_unit(self) -> None:
        """The verified Unit goes to the fork and lands there; the owner then moves the local branch."""
        unit = {"target": "integration", "expected_head_sha": self.unit[1]}
        made = self.publish(**unit, from_integration=None, branch=self.unit[0], title="A Unit")
        assert made["published"], made
        landed = self.land(**unit, change_id=made["change_id"])
        assert landed["merged"], landed
        _git(self.fx.checkout, "fetch", "-q", str(self.fx.bares["fork"]), "integ:integ")
        self.head = self.fork("integ")

    def combined(self, verdict: str = "pass", **kw: Any) -> dict[str, Any]:
        res = self.verify("integ", "main", **kw)
        self.finish(res, verdict=verdict)
        return res

    def upstream_round(self, verdict: Optional[str] = "pass", **kw: Any) -> dict[str, Any]:
        """A Verify round of upstream Change 7 itself at its live head; still open without a ``verdict``."""
        from factonio.orchestrator import spawn_verification_pair

        res = spawn_verification_pair(self.fx.slug, self.ws, 7, head_sha=self.fork("integ"), gate_verify_on_ci="never", **kw)
        assert res["ok"], res
        for card in [*res["spawned_cards"], *res.get("specialist_cards", [])] if verdict else []:
            self.fx.finish(card, verdict=verdict, head_sha=self.fork("integ"), repo=self.upstream, pr_number=7,
                           reviewer_id="sdk", reason="checked", findings=[])
        return res

    def mechanical(self, status: str, **target: Any) -> None:
        """Mechanical Verification alone, of upstream Change 7 unless ``target`` names a branch."""
        from factonio.orchestrator import run_mechanical_verify

        res = run_mechanical_verify(self.fx.slug, self.ws, None if target else 7, head_sha=self.fork("integ"), **target,
                                    gate_verify_on_ci="never", run_mechanical_checks_fn=_checks(status), force_rerun=True)
        assert res["status"] == status, res

    def add_work(self) -> str:
        """More work on the fork's integration branch, which the local one follows."""
        self.head = self.fx.advance("fork", "integ", "more", start="fork/integ")
        self.pull()
        return self.head

    def pull(self) -> None:
        _git(self.fx.checkout, "fetch", "-q", str(self.fx.bares["fork"]), "+integ:integ")

    def move_upstream(self, text: str = "elsewhere") -> str:
        """Somebody lands other work upstream."""
        before = self.fx.ref("main", self.fx.bares["origin"])
        sha = self.fx.advance("origin", "main", text, start="origin/main")
        self._pushed(before)
        return sha

    def take_first(self) -> None:
        """The upstream already gets the first commit of the integration branch, by itself."""
        before = self.fx.ref("main", self.fx.bares["origin"])
        _git(self.fx.seed, "push", "-q", "origin", f"{self.integ}:refs/heads/main")
        self._pushed(before)

    def copy_first(self) -> None:
        """As `take_first`, but upstream gets a copy of that commit."""
        seed = self.fx.seed
        _git(seed, "fetch", "-q", "--all")
        _git(seed, "checkout", "-q", "--detach", "origin/main")
        with mock.patch.dict("os.environ", {"GIT_COMMITTER_NAME": "somebody"}):
            _git(seed, "cherry-pick", self.integ)
        before = self.fx.ref("main", self.fx.bares["origin"])
        _git(seed, "push", "-q", "origin", "HEAD:refs/heads/main")
        self._pushed(before)

    def rewrite(self, change: str = "", commits: str = "") -> str:
        """The fork's integration branch (``commits``: that range), rebased onto the upstream by somebody; with ``change`` its
        patch differs too."""
        seed = self.fx.seed
        _git(seed, "fetch", "-q", "--all")
        _git(seed, "checkout", "-q", "--detach", "origin/main")
        _git(seed, "cherry-pick", commits or f"{self.fx.main}..{self.head}")
        if change:
            (seed / f"{change}.txt").write_text(change, encoding="utf-8")
            _git(seed, "add", "-A")
            _git(seed, "commit", "-q", "-m", change)
        _git(seed, "push", "-q", "-f", "fork", "HEAD:refs/heads/integ")
        return _git(seed, "rev-parse", "HEAD")

    def recorded(self, decision: str, result: str) -> list[dict[str, Any]]:
        return [r for r in reversed(_trail_rows(decision)) if r["result"] == result and r["evidence"].get("target") == "upstream"]


@contextlib.contextmanager
def _releasing(config: dict[str, str] = GITHUB, *, policy: str = "auto", verified: bool = True, published: bool = False,
               reviewers: Any = None) -> Iterator[_Release]:
    """An integration branch that is on the fork with work of its own; ``published`` also opens its release."""
    with _fork(config, present=True, verified=False, kind=_Release) as v, mock.patch("factonio.repos._run_gh", v.forge):
        _set_repo_field(v.fx.slug, merge_policy=policy, publish_policy=policy, integration_publish_policy="ask",
                        integration_merge_policy="ask", **({"specialist_reviewers": reviewers} if reviewers else {}))
        if verified:
            v.combined()
        if published:
            res = v.publish()
            assert res["published"], res
        yield v


class _Case(unittest.TestCase):
    def _unpublished(self, v: _Release, check: Optional[str] = None, **over: Any) -> dict[str, Any]:
        """A publication that asked for nothing anywhere and says so."""
        before, creates, rows = v.fx.remotes(), len(v.creates), len(v.recorded("publish_change", "published"))
        res = v.publish(**over)
        self.assertEqual((res["ok"], res.get("published", False), res.get("pushed", False)), (False, False, False), res)
        self.assertEqual((v.fx.remotes(), v.pushes, len(v.creates)), (before, [], creates), res)
        self.assertEqual(len(v.recorded("publish_change", "published")), rows)
        if check is not None:
            self.assertEqual((res.get("check"), res.get("refused")), (check, True), res)
        return res

    def _unlanded(self, v: _Release, check: Optional[str] = None, **over: Any) -> dict[str, Any]:
        """A landing that asked for no merge and says so."""
        before, merges = v.fx.remotes(), len(v.merges)
        res = v.land(**over)
        self.assertEqual((res["ok"], res.get("merged", False)), (False, False), res)
        self.assertEqual((v.fx.remotes(), len(v.merges), v.recorded("land_change", "merged")), (before, merges, []), res)
        if check is not None:
            self.assertEqual((res.get("check"), res.get("refused")), (check, True), res)
        return res

    def _unsettled(self, v: _Release, **over: Any) -> dict[str, Any]:
        """A landing that found the Change merged, asked for no merge and records none."""
        merges = len(v.merges)
        res = v.land(**over)
        self.assertEqual((res["ok"], res["merged"], res["check"]), (False, True, "verify_state"), res)
        self.assertEqual((v.recorded("land_change", "merged"), len(v.merges)), ([], merges))
        return res

    def _published(self, v: _Release, res: dict[str, Any]) -> dict[str, Any]:
        self.assertEqual((res["ok"], res["published"], res["pushed"], res.get("check"), v.pushes), (True, True, False, None, []), res)
        row = v.recorded("publish_change", "published")[-1]
        want = {"target": "upstream", "from_integration": True, "repo": v.upstream, "target_repo": v.upstream,
                "source_repo": v.home, "source_branch": "integ", "branch": "integ", "base_branch": "main", "base_sha": v.fx.main,
                "workstream": v.ws, "binding_revision": v.fx.status(v.ws)["binding_revision"], "head_sha": v.head,
                "change_id": 7, "url": v.url(v.released)}
        self.assertEqual({k: row["evidence"][k] for k in want}, want)
        self.assertEqual({k: row["evidence"]["verification"][k] for k in ("verified", "stage", "round_id")},
                         {"verified": True, "stage": "combined", "round_id": _trail_rows("spawn_verify")[0]["id"]})
        return row

    def _landed(self, v: _Release, res: dict[str, Any], *, head: str = "", verified: str = "") -> dict[str, Any]:
        self.assertEqual((res["ok"], res["merged"], res["unconfirmed"], res["error"]), (True, True, False, None), res)
        self.assertEqual((v.released["state"], v.fork("integ") != ""), ("merged", True))
        (row,) = v.recorded("land_change", "merged")
        want = {"target": "upstream", "target_repo": v.upstream, "source_repo": v.home, "source_branch": "integ",
                "base_branch": "main", "workstream": v.ws, "binding_revision": v.fx.status(v.ws)["binding_revision"],
                "change_id": 7, "head_sha": head or v.head, "verified_head_sha": verified or v.head,
                "landed_sha": v.released["merge"] or head or v.head}
        self.assertEqual({k: row["evidence"][k] for k in want}, want)
        self.assertIs(row["evidence"]["verification"]["verified"], True)
        return row


class TestUpstreamReleaseFlow(_Case):
    def test_several_units_become_one_verified_upstream_change_that_lands(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config, present=True, kind=_Release) as v, \
                    mock.patch("factonio.repos._run_gh", v.forge):
                _set_repo_field(v.fx.slug, integration_merge_policy="auto", specialist_reviewers=POLICY)
                v.deliver_unit()
                v.unit = v.commit(v.fx.build(v.ws, "two")["branch_name"], "second")
                v.finish(v.verify(unit="two"))
                v.deliver_unit()
                v.pushes.clear()
                self._unpublished(v, "local_verification")
                v.combined()
                self._published(v, v.publish())
                self.assertEqual([c["id"] for c in v.books[v.home]], [7, 8])
                gate = v.gate()
                self.assertTrue(gate["ready_to_merge"], gate)
                self.assertEqual((gate["target"], gate["target_repo"], gate["head_repository"], gate["merge_restriction"]["policy_field"]),
                                 ("upstream", v.upstream, v.home, "merge_policy"))
                merges = len(v.merges)
                res = v.land()
                row = self._landed(v, res)
                self.assertEqual(row["evidence"]["specialist_review"]["state"], "pass")
                (argv,) = v.merges[merges:]
                self.assertIn(f"sha={v.head}" if forge == "gitlab" else v.head, argv)
                self.assertFalse([a for a in argv if a in ("--delete-branch", "should_remove_source_branch=true")])
                self.assertEqual((res["local_synced"], v.fx.ref("main"), v.fx.ref("integ")), (True, v.released["merge"], v.head))
                self.assertEqual(sorted(_git(v.fx.bares["origin"], "ls-tree", "--name-only", "main").splitlines()),
                                 ["collected.txt", "init.txt", "second.txt", "work.txt"])

    def test_ask_needs_an_approval_of_exactly_the_release_for_each_step(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _prompting() as approve, _releasing(config, policy="ask") as v:
                _set_repo_field(v.fx.slug, integration_publish_policy="auto", integration_merge_policy="auto")
                self.assertIn("--target upstream --from-integration", self._unpublished(v)["error"])
                approve(PUBLISH, v.args())
                self.assertIn("one-shot", self._unpublished(v, title="Another title")["error"])
                self._published(v, v.publish())
                self.assertEqual(v.gate()["merge_restriction"]["policy"], "ask")
                self.assertIn("one-shot", self._unlanded(v)["error"], "neither publishing nor reading the gate is consent")
                approve(LAND, v.land_args())
                self.assertIn("one-shot", self._unlanded(v, method="merge")["error"])
                self._landed(v, v.land())
                self.assertIn("one-shot", v.land()["error"])
                self.assertEqual((len(v.creates), len(v.merges)), (1, 1))

    def test_publishing_again_records_the_open_change_and_opens_no_second(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config, published=True) as v:
                again = v.publish()
                self._published(v, again)
                self.assertEqual((again["reconciled"], again["created"], len(v.creates)), (True, False, 1))

    def test_a_clean_rebase_lands_at_its_live_head_only_with_patch_continuity(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config, published=True) as v:
                v.move_upstream()
                live = v.rewrite()
                self._unlanded(v, "head_mismatch", expected_head_sha=live)
                self._unlanded(v, "head_mismatch", allow_patch_continuity=True)  # names the commit before the rebase
                self._landed(v, v.land(expected_head_sha=live, allow_patch_continuity=True), head=live)

    def test_a_fresh_round_of_the_change_proves_its_moved_head(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config, published=True, reviewers=POLICY) as v:
                v.move_upstream()
                live = v.rewrite(change="edited")
                self._unlanded(v, None, expected_head_sha=live, allow_patch_continuity=True)
                v.upstream_round()
                row = self._landed(v, v.land(expected_head_sha=live), head=live, verified=live)
                self.assertEqual(row["evidence"]["verification"]["round_id"], _trail_rows("spawn_verify")[0]["id"])
                self.assertEqual(row["evidence"]["specialist_review"]["state"], "pass")

    def test_a_landing_without_an_answer_is_finished_by_the_next_one(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config, published=True) as v:
                v.after["merge"] = lambda v=v: v.on.update(view=_failed) or _failed("timeout")
                res = v.land()
                self.assertEqual((res["ok"], res["merged"], res["unconfirmed"]), (False, False, True), res)
                self.assertEqual(v.recorded("land_change", "merged"), [])
                v.on.clear()
                again = v.land()
                self._landed(v, again)
                self._landed(v, v.land())
                self.assertEqual((again["reconciled"], len(v.merges)), (True, 1))

    def test_the_owner_cli_releases_and_names_the_repository_it_really_changed(self) -> None:
        from tests import test_cli_and_tools as cli_tests

        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config, policy="ask") as v:
                v.fx.fork_default = "main"  # as in most forks: only its integration branch must be another one
                where = ("--target", "upstream", "--workstream", v.ws)
                publish = ("publish-change", v.fx.slug, "integ", "--expected-head-sha", v.head, "--title", "Collected work")
                for argv in ((*publish, *where), (*publish, "--from-integration", "--workstream", v.ws)):
                    code, res = _run(*argv)
                    self.assertEqual((code, res["ok"], v.creates), (1, False, []), res)
                printed = []
                for argv in ((*publish, *where, "--from-integration"), ("change-gate", v.fx.slug, "7", *where),
                             ("land-change", v.fx.slug, "7", "--expected-head-sha", v.head, *where)):
                    code, out, err = cli_tests.TestUpdateCli._cli()(*argv)
                    self.assertEqual(code, 0, out + err)
                    printed.append(out)
                self.assertEqual([f"{v.upstream}#7" in out for out in printed], [True] * 3, printed)
                self.assertNotIn(f" {v.home}#", "".join(printed))
                self.assertEqual(self._landed(v, {**_run(*argv)[1]})["actor"], "cli")

    def test_a_unit_result_still_names_the_fork(self) -> None:
        from factonio.entrypoints.commands_workstreams import print_land, print_publish

        for target in ("me/app", "acme/app"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                print_publish({"published": True, "repo": "acme/app", "target_repo": target, "change_id": 7, "url": "u",
                               "branch": "b", "base_branch": "main", "head_sha": OTHER})
                print_land({"merged": True, "repo": "acme/app", "target_repo": target}, "acme-app", 7)
            self.assertEqual(out.getvalue().count(f"{target}#7"), 2)

    def test_an_unbound_workstream_still_publishes_its_branch_directly(self) -> None:
        from factonio.repos import publish_pr

        with _releasing() as v:
            ws, branch, sha = v.plain()
            v.finish(v.verify(branch, "main", ws=ws))
            asked: list[list[str]] = []

            def git(args: list[str], **kw: Any) -> Any:
                if args[0] == "push":
                    asked.append(args)
                    return _failed("fatal: unreachable")
                return v.git(args, **kw)

            with mock.patch("factonio.repos._run_git", git):
                res = publish_pr(v.fx.slug, branch, expected_head_sha=sha, title="Direct", workstream=ws)
            self.assertEqual((res["check"], "target" in res, res["remote"]), ("push_failed", False, "origin"), res)
            self.assertEqual([a[-2:] for a in asked], [[v.fx.config["origin"], f"{sha}:refs/heads/{branch}"]])


class TestUpstreamReleaseGuard(_Case):
    def test_only_a_current_combined_pass_can_be_published(self) -> None:
        def unit_only(v: _Release) -> None:
            v.finish(v.verify())

        def other_binding(v: _Release) -> None:
            v.combined()
            for flag in (("--clear",), ("--set", "integ")):
                self.assertEqual(_run("integration-branch", v.ws, *flag)[0], 0)

        def low_rigor(v: _Release) -> None:
            v.combined()
            _set_repo_field(v.fx.slug, default_rigor="high", models={"verify_panel": PANEL})

        def upstream_moved(v: _Release) -> None:
            v.combined()
            v.move_upstream()

        for name, prepare in {"nothing": lambda v: None, "Unit passes": unit_only, "open": lambda v: v.verify("integ", "main"),
                              "rejected": lambda v: v.combined("reject"), "another binding": other_binding,
                              "below the Repository's rigor": low_rigor, "upstream moved": upstream_moved}.items():
            with self.subTest(name), _releasing(verified=False) as v:
                prepare(v)
                self._unpublished(v, "local_verification")

    def test_stale_journeys_of_a_passing_round_stop_the_publication(self) -> None:
        today = datetime.now(timezone.utc).date()
        tomorrow = mock.patch("factonio.repos.publish_verify.utc_today", return_value=today + timedelta(days=1))

        def refused(v: _Release, creates: int) -> None:
            res = self._unpublished(v, "local_verification")
            self.assertIn("stale journey evidence", res["error"])
            self.assertIs(res["verification"]["verified"], False)
            self.assertEqual((len(v.creates), len(v.recorded("publish_change", "published"))), (creates, creates))

        for forge, config in FORGES.items():
            with self.subTest("expired", forge=forge), _releasing(config, verified=False) as v:
                v.combined(run_mechanical_checks_fn=_journeys(v.fx.main, review_by=today))
                with tomorrow:
                    refused(v, 0)
                self._published(v, v.publish())  # its last day
                with tomorrow:
                    refused(v, 1)
                self._landed(v, v.land())
                self.assertEqual((len(v.creates), len(v.merges)), (1, 1))
            with self.subTest("no journeys", forge=forge), _releasing(config) as v, tomorrow:
                self._published(v, v.publish())
                self._landed(v, v.land())
                self.assertEqual((len(v.creates), len(v.merges)), (1, 1))

    def test_required_specialists_block_publishing_and_landing(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config, verified=False, reviewers=POLICY) as v:
                res = v.verify("integ", "main")
                v.finish({**res, "specialist_cards": []})
                self._unpublished(v, "specialist_review")
                v.finish({**res, "spawned_cards": []}, verdict="reject")
                self._unpublished(v, "specialist_review")
            with self.subTest("another policy", forge=forge), _releasing(config, published=True, reviewers=POLICY) as v:
                _set_repo_field(v.fx.slug, specialist_reviewers=[{**POLICY[0], "brief": "Another brief."}])
                self._unlanded(v, "specialist_review")
                self._unpublished(v, "specialist_review")

    def test_patch_continuity_never_waives_a_required_specialist(self) -> None:
        with _releasing(published=True, reviewers=POLICY) as v:
            v.move_upstream()
            self._unlanded(v, "specialist_review", expected_head_sha=v.rewrite(), allow_patch_continuity=True)

    def test_a_fork_or_upstream_that_is_not_as_verified_gets_no_change_and_no_push(self) -> None:
        def ahead(v: _Release) -> None:
            v.fx.advance("fork", "integ", "more", start="fork/integ")

        def behind(v: _Release) -> None:
            v.place("integ", v.fx.main)

        def no_upstream(v: _Release) -> None:
            v.on["read:main"] = lambda: subprocess.CompletedProcess([], 2, "", "")

        def unread(name: str) -> Callable[[_Release], None]:
            return lambda v: v.on.update({f"read:{name}": _failed})

        for forge, config in FORGES.items():
            for name, prepare, check in (("fork ahead", ahead, "fork_head"), ("fork behind", behind, "fork_head"),
                                         ("fork branch gone", lambda v: v.drop("integ"), "fork_head"),
                                         ("fork unread", unread("integ"), "branch_check_failed"),
                                         ("upstream base missing", no_upstream, "base_missing"),
                                         ("upstream base unread", unread("main"), "base_check_failed")):
                with self.subTest(name, forge=forge), _releasing(config) as v:
                    prepare(v)
                    self._unpublished(v, check)

    def test_requests_that_are_no_release_are_refused(self) -> None:
        with _releasing(published=True) as v:
            for name, over in {"no flag": {"from_integration": None}, "a Unit": {"branch": v.unit[0]}, "no Workstream":
                               {"workstream": None}, "another base": {"base_branch": "trunk"}, "a remote": {"remote": "origin"},
                               "to the fork": {"target": "integration"}}.items():
                with self.subTest(name):
                    self._unpublished(v, None, **over)
            for name, over in {"a stack": {"allow_stacked_merge": True}, "never published": {"change_id": 8},
                               "no Workstream": {"workstream": None}, "no target": {"target": None}}.items():
                with self.subTest(name):
                    self._unlanded(v, None, **over)
            self.assertFalse(v.gate(change_id=8)["ready_to_merge"])
            self.assertIn("no publication", v.gate(change_id=8)["error"])

    def test_a_change_read_back_differently_is_no_publication(self) -> None:
        for forge, config in FORGES.items():
            for name, over in {"another fork": {"source": "you/app"}, "the upstream itself": {"source": config["upstream"].removeprefix("https://gitlab.com/")}, "another base": {"base": "trunk"},
                               "another commit": {"sha": OTHER}}.items():
                with self.subTest(name, forge=forge), _releasing(config) as v:
                    v.after["create"] = lambda v=v, over=over: v.released.update(over)
                    res = v.publish()
                    self.assertEqual((res["ok"], res["published"], res["created"], res["check"]), (False, False, True, "readback_failed"), res)
                    self.assertEqual((res["change_id"], v.recorded("publish_change", "published")), (7, []))
                    v.after.clear()
                    self.assertFalse(v.publish()["published"])
                    self.assertEqual((len(v.creates), v.pushes), (1, []))

    def test_a_creation_without_an_answer_is_never_repeated_blindly(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest("it opened one", forge=forge), _releasing(config) as v:
                v.after["create"] = lambda: _failed("timeout")
                res = v.publish()
                self.assertEqual((res["published"], res["unconfirmed"], res["change_id"]), (False, True, 7), res)
                v.after.clear()
                self._published(v, v.publish())
                self.assertEqual(len(v.creates), 1)
            with self.subTest("nothing is there yet", forge=forge), _releasing(config) as v:
                v.on["create"] = lambda: _failed("timeout")
                self.assertTrue(v.publish()["unconfirmed"])
                v.on.clear()
                self._unpublished(v, "change_unconfirmed")
            with self.subTest("refused", forge=forge), _releasing(config) as v:
                v.on["create"] = _rejected
                res = v.publish()
                self.assertEqual((res["published"], res["unconfirmed"], res["check"]), (False, False, "create_failed"), res)
                v.on.clear()
                self._published(v, v.publish())

    def test_a_change_of_somebody_elses_fork_is_never_taken_for_this_one(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config) as v:
                v._ask(v.upstream)
                v.change("integ", "main", source="you/app", sha=OTHER)
                res = v.publish()
                self.assertEqual((res["published"], res["change_id"], len(v.creates)), (True, 8, 1), res)

    def test_a_publication_the_trail_cannot_record_does_not_count(self) -> None:
        with _releasing() as v:
            with _losing("publish_intent"):
                self._unpublished(v, "unrecorded")
            with _losing("publish_change"):
                res = v.publish()
            self.assertEqual((res["published"], res["recorded"], len(v.creates)), (False, False, 1), res)
            self._unlanded(v)
            self._published(v, v.publish())
            self.assertEqual(len(v.creates), 1)

    def test_a_worker_and_a_paused_or_unknown_owner_stop_both_steps(self) -> None:
        from factonio.orchestrator import pause_workstream
        from factonio.repos.pause_gate import delivery_held

        with _releasing(published=True) as v:
            for kind in WORKER_ORIGINS:
                with self.subTest(kind), worker_origin(kind):
                    self.assertIn("owner-only", self._unpublished(v)["error"])
                    self.assertIn("owner-only", self._unlanded(v)["error"])
        for forge, config in FORGES.items():
            with self.subTest("another owner of the branch", forge=forge), _releasing(config, published=True) as v:
                other = str(v.fx.start("Other")["workstream"])
                with mock.patch("factonio.repos.pause_gate.board_builds", side_effect=sqlite3.OperationalError("locked")):
                    self.assertIn("state_unknown", self._unpublished(v)["error"])
                    self.assertIn("state_unknown", self._unlanded(v)["error"])
                held = lambda refuse, other=other: (pause_workstream(other, actor="cli"), delivery_held(refuse))[1]
                with mock.patch("factonio.repos.delivery_target.delivery_held", held):  # paused once it was cleared
                    self.assertIn(other, self._unpublished(v, "workstream_paused")["error"])
                self.assertIn(other, self._unlanded(v)["error"])

    def test_terms_that_change_before_the_write_stop_it(self) -> None:
        from factonio.repos.pause_gate import delivery_held

        for field in ({"integration_repo": "me/elsewhere"}, {"publish_policy": "ask", "merge_policy": "ask"}):
            for step in ("_unpublished", "_unlanded"):
                with self.subTest(step, field=field), _releasing(published=True) as v:
                    held = lambda refuse, v=v, field=field: (_set_repo_field(v.fx.slug, **field), delivery_held(refuse))[1]
                    with mock.patch("factonio.repos.delivery_target.delivery_held", held):
                        getattr(self, step)(v)
        for name, race in (("base", lambda v: v.move_upstream()), ("head", lambda v: v.rewrite(change="x"))):
            with self.subTest(name), _releasing(published=True) as v:
                v.on["gate"] = lambda v=v, race=race: (v.on.pop("gate"), race(v), None)[-1]
                res = v.land()
                self.assertEqual((res["ok"], res["merged"], v.merges), (False, False, []), res)

    def test_the_upstream_gate_decides(self) -> None:
        for forge, config in FORGES.items():
            with _releasing(config, published=True) as v:
                for name, facts, check in (("failing", {"ci": "fail"}, "merge_gate"), ("pending", {"ci": "pending"}, "merge_gate"),
                                           ("changes requested", {"approved": False}, "merge_gate"),
                                           ("a thread on the last page", {"thread": True}, "merge_gate"),
                                           ("a conflict", {"mergeable": False}, "conflict"),
                                           ("unknown mergeability", {"mergeable": None}, "merge_gate")):
                    with self.subTest(name, forge=forge):
                        v.facts = facts
                        self.assertFalse(v.gate()["ready_to_merge"])
                        self._unlanded(v, check)
                v.facts = {}
                for name, over in {"draft": {"draft": True}, "another base": {"base": "trunk"}, "another fork": {"source": "you/app"},
                                   "another branch": {"head": v.unit[0]}}.items():
                    with self.subTest(name, forge=forge):
                        kept = dict(v.released)
                        v.place(v.unit[0], v.unit[1])
                        v.released.update({**over, "sha": v.head})
                        self.assertFalse(v.gate()["ready_to_merge"])
                        self._unlanded(v)
                        v.released.clear()
                        v.books[v.upstream][0].update(kept)
                self._landed(v, v.land())

    def test_a_fork_change_of_the_same_number_satisfies_nothing_upstream(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _prompting() as approve, _fork(config, present=True, kind=_Release) as v, \
                    mock.patch("factonio.repos._run_gh", v.forge):
                _set_repo_field(v.fx.slug, merge_policy="ask", integration_merge_policy="ask")
                unit = {"target": "integration", "expected_head_sha": v.unit[1]}
                self.assertEqual(v.publish(**unit, from_integration=None, branch=v.unit[0])["change_id"], 7)
                self._unlanded(v, expected_head_sha=v.unit[1])
                self.assertFalse(v.gate()["ready_to_merge"])
                approve(LAND, v.land_args(**unit))
                v.combined()
                v.pushes.clear()
                self._published(v, v.publish())
                self.assertIn("one-shot", self._unlanded(v)["error"], "the approval names the fork")
                self.assertEqual((v.gate()["head_sha"], v.gate(target="integration")["head_sha"]), (v.head, v.unit[1]))

    def test_the_newest_round_of_the_change_replaces_the_combined_one(self) -> None:
        for forge, config in FORGES.items():
            for verdict in ("reject", None):
                with self.subTest(forge=forge, verdict=verdict), _releasing(config, published=True) as v:
                    v.upstream_round(verdict)
                    self._unlanded(v, "verify_state")
                    self._published_again(v)
                    self._unlanded(v, "verify_state")

    def _published_again(self, v: _Release) -> None:
        self.assertTrue(v.publish()["published"], "the local proof is still the combined pass")

    def test_an_edited_head_needs_its_own_round(self) -> None:
        with _releasing(published=True) as v:
            v.move_upstream()
            live = v.rewrite(change="edited")
            for over in ({}, {"allow_patch_continuity": True}):
                self._unlanded(v, "head_mismatch", expected_head_sha=live, **over)
            v.upstream_round("reject")
            self._unlanded(v, "verify_state", expected_head_sha=live)

    def test_an_approval_never_covers_a_later_head(self) -> None:
        with _prompting() as approve, _releasing(published=True) as v:
            _set_repo_field(v.fx.slug, merge_policy="ask")
            approve(LAND, v.land_args(allow_patch_continuity=True))
            v.move_upstream()
            live = v.rewrite()
            self._unlanded(v, "head_mismatch", allow_patch_continuity=True)
            self.assertIn("one-shot", self._unlanded(v, expected_head_sha=live, allow_patch_continuity=True)["error"])

    def test_a_merge_that_is_not_the_judged_one_settles_nothing(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest("queued", forge=forge), _releasing(config, published=True) as v:
                v.on["merge"] = lambda: subprocess.CompletedProcess([], 0, "{}", "")
                res = v.land()
                self.assertEqual((res["ok"], res["merged"], res["unconfirmed"]), (False, False, True), res)
            for name, over in {"another base": {"base": "trunk"}, "another fork": {"source": "you/app"}}.items():
                with self.subTest(name, forge=forge), _releasing(config, published=True) as v:
                    v.after["merge"] = lambda v=v, over=over: v.released.update(over)
                    res = v.land()
                    self.assertEqual((res["ok"], res["merged"], res["check"]), (False, True, "readback_mismatch"), res)
                    self.assertEqual((v.land()["ok"], v.recorded("land_change", "merged"), len(v.merges)), (False, [], 1))

    def test_a_merge_by_somebody_else_settles_only_what_was_verified(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest("verified", forge=forge), _releasing(config, published=True) as v:
                v.merge(v.released)
                with mock.patch("factonio.repos.bound_proof.read_landing_round", side_effect=sqlite3.OperationalError("locked")):
                    res = v.land()
                self.assertEqual((res["ok"], res["check"], v.recorded("land_change", "refused")), (False, "state_unknown", []), res)
                self._landed(v, v.land())
                self.assertEqual(v.merges, [])
            with self.subTest("rejected since", forge=forge), _releasing(config, published=True) as v:
                v.upstream_round("reject")
                v.merge(v.released)
                self._unsettled(v)
            with self.subTest("another commit", forge=forge), _releasing(config, published=True) as v:
                v.move_upstream()
                live = v.rewrite(change="extra")
                v.merge(v.released)
                self._unsettled(v, expected_head_sha=live)
            with self.subTest("no specialist pass", forge=forge), _releasing(config, published=True, reviewers=POLICY) as v:
                _set_repo_field(v.fx.slug, specialist_reviewers=[{**POLICY[0], "brief": "Another brief."}])
                v.merge(v.released)
                self._unsettled(v)


class TestUpstreamReleaseProof(_Case):
    """Which recorded evidence proves the open upstream Change."""

    def test_after_a_rejection_of_the_change_only_its_own_pass_counts(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config, published=True) as v:
                v.upstream_round("reject")
                self._unlanded(v, "verify_state")
                v.combined()
                self._unlanded(v, "verify_state")
                self._published(v, v.publish())
                self._unlanded(v, "verify_state")
                v.upstream_round()
                own = _trail_rows("spawn_verify")[0]["id"]
                self.assertEqual(self._landed(v, v.land())["evidence"]["verification"]["round_id"], own)
                self.assertEqual(len(v.merges), 1)

    def test_a_round_of_the_change_that_names_no_binding_does_not_count(self) -> None:
        from factonio.trail import query_decisions_in_append_order as read

        def legacy(*args: Any, **kw: Any) -> list[dict[str, Any]]:
            return [{**r, "evidence": {k: x for k, x in r["evidence"].items() if k not in ("stage", "binding_revision")}}
                    if r["decision"] == "spawn_verify" and r["evidence"].get("pr_number") else r for r in read(*args, **kw)]

        with _releasing(published=True) as v:
            v.upstream_round()
            with mock.patch("factonio.repos.round_scope.query_decisions_in_append_order", legacy):
                self.assertIn("integration branch changed", self._unlanded(v, "verify_state")["error"])
            self._landed(v, v.land())

    def test_new_content_needs_a_round_of_the_change_whatever_is_published_again(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config, published=True) as v:
                old, new = v.head, v.add_work()
                self._unlanded(v, "head_mismatch", expected_head_sha=old)
                v.combined()
                self._unlanded(v, "head_mismatch")
                self._published(v, v.publish())
                for over in ({}, {"allow_patch_continuity": True}):
                    self._unlanded(v, "head_mismatch", **over)
                v.upstream_round()
                self._landed(v, v.land(), verified=new)
                self.assertEqual(len(v.merges), 1)

    def test_a_later_combined_round_of_the_commit_never_proves_but_can_hold(self) -> None:
        with _releasing(published=True) as v:
            opened = _trail_rows("spawn_verify")[0]["id"]
            v.combined()
            self.assertEqual(self._landed(v, v.land())["evidence"]["verification"]["round_id"], opened)
        for name, lane in (("a check", "spawned_cards"), ("a required specialist", "specialist_cards")):
            with self.subTest(name), _releasing(published=True, reviewers=POLICY) as v:
                res = v.verify("integ", "main")
                for cards in ("spawned_cards", "specialist_cards"):
                    v.finish({"spawned_cards": [], **{k: res[k] for k in (cards, "head_sha", "branch", "base_branch")}},
                             verdict="reject" if cards == lane else "pass")
                self._unlanded(v, "verify_state")
                v.upstream_round()
                self._landed(v, v.land())

    def test_a_failing_mechanical_verification_of_the_change_holds_it_until_it_passes(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest("the combined round governs", forge=forge), _releasing(config, published=True) as v:
                v.mechanical("fail")
                self._unlanded(v, "verify_state")
                v.mechanical("pass")
                v.mechanical("fail", branch="integ", base_branch="main")
                self._unlanded(v, "verify_state")
                v.mechanical("pass", branch="integ", base_branch="main")
                self._landed(v, v.land())
            with self.subTest("its own round governs", forge=forge), _releasing(config, published=True) as v:
                v.move_upstream()
                live = v.rewrite(change="edited")
                v.gate()  # brings the live head into the checkout
                v.upstream_round()
                v.mechanical("fail")
                self._unlanded(v, "verify_state", expected_head_sha=live)
                v.mechanical("pass")
                self._landed(v, v.land(expected_head_sha=live), head=live, verified=live)
            with self.subTest("a clean rebase", forge=forge), _releasing(config, published=True) as v:
                v.move_upstream()
                rebased = {"expected_head_sha": v.rewrite(), "allow_patch_continuity": True}
                v.mechanical("fail")
                self._unlanded(v, "verify_state", **rebased)
                v.mechanical("pass")
                self._landed(v, v.land(**rebased), head=rebased["expected_head_sha"])

    def test_journeys_are_judged_against_the_live_upstream_in_the_governing_round(self) -> None:
        for forge, config in FORGES.items():
            for pulled in (False, True):
                with self.subTest(forge=forge, pulled=pulled), self._measured(config) as v:
                    new = v.move_upstream()
                    if pulled:
                        _git(v.fx.checkout, "pull", "-q", "--ff-only", str(v.fx.bares["origin"]), "main")
                    self.assertIn("stale journey evidence", self._unlanded(v, "verify_state")["error"])
                    v.upstream_round(run_mechanical_checks_fn=_journeys(new))
                    self._landed(v, v.land())
            with self.subTest("upstream unmoved", forge=forge), self._measured(config) as v:
                self._landed(v, v.land())
            with self.subTest("the round of the Change is stale", forge=forge), self._measured(config) as v:
                v.upstream_round(run_mechanical_checks_fn=_journeys(v.fx.main))
                v.move_upstream()
                self.assertIn("stale journey evidence", self._unlanded(v, "verify_state")["error"])

    @contextlib.contextmanager
    def _measured(self, config: dict[str, str], commits: int = 1, review_by: Optional[date] = None) -> Iterator[_Release]:
        """A published release whose combined round measured its journeys against the upstream of that moment."""
        with _releasing(config, verified=False) as v:
            if commits == 2:
                v.add_work()
            v.combined(run_mechanical_checks_fn=_journeys(v.fx.main, review_by))
            self._published(v, v.publish())
            yield v

    def test_a_merge_does_not_make_its_own_journeys_stale(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest("without an answer", forge=forge), self._measured(config) as v:
                v.after["merge"] = lambda v=v: v.on.update(view=_failed) or _failed("timeout")
                self.assertTrue(v.land()["unconfirmed"])
                v.on.clear()
                self._landed(v, v.land())

    def test_a_merge_onto_an_upstream_that_just_moved_is_not_recorded_as_verified(self) -> None:
        for forge, config in FORGES.items():
            for race in (False, True):
                with self.subTest(forge=forge, race=race), self._measured(config) as v:
                    if race:
                        v.on["merge"] = lambda v=v: (v.on.pop("merge"), v.move_upstream(), None)[-1]
                        res = v.land()
                        self.assertEqual((res["ok"], res["merged"], res["check"], res["verification"]["verified"]),
                                         (False, True, "verify_state", False), res)
                        self.assertIn("stale journey evidence", res["error"])
                        self._stale(v)
                    else:
                        for _ in range(2):
                            self._landed(v, v.land())
                    self.assertEqual(len(v.merges), 1)

    def test_a_merge_whose_proof_cannot_be_read_right_after_it_is_continued(self) -> None:
        from factonio.repos.integration_mirror import IntegrationRefused

        for forge, config in FORGES.items():
            with self.subTest(forge=forge), self._measured(config) as v:
                with mock.patch("factonio.repos.land_fork._base_before", side_effect=IntegrationRefused("conflict", "offline")):
                    res = v.land()
                self.assertEqual((res["ok"], res["merged"], res["check"]), (False, True, "unconfirmed"), res)
                self.assertEqual(v.recorded("land_change", "merged"), [])
                self._landed(v, v.land())
                self.assertEqual(len(v.merges), 1)

    def test_a_journey_ceiling_is_judged_on_the_day_of_the_merge(self) -> None:
        today = datetime.now(timezone.utc).date()
        tomorrow = mock.patch("factonio.repos.publish_verify.utc_today", return_value=today + timedelta(days=1))

        def lost(v: _Release) -> None:
            v.after["merge"] = lambda: v.on.update(view=_failed) or _failed("timeout")
            self.assertTrue(v.land()["unconfirmed"])
            v.on.clear()

        for forge, config in FORGES.items():
            for name, merge, asked in (("own", lost, 1), ("somebody else's", lambda v: v.outside("squash"), 0)):
                with self.subTest(name, forge=forge), self._measured(config, review_by=today) as v:
                    merge(v)
                    with tomorrow:
                        self._landed(v, v.land())
                    self.assertEqual(len(v.merges), asked)
                with self.subTest(name, forge=forge, merged="after it expired"), self._measured(config, review_by=today) as v:
                    merge(v)
                    v.released["at"] = f"{today + timedelta(days=1)}T00:30:00Z"
                    self._stale(v)
                    v.released["at"] = f"{today + timedelta(days=1)}T00:30:00+01:00"  # still the last day in UTC
                    self._landed(v, v.land())
                with self.subTest(name, forge=forge, merged="on an unknown day"), self._measured(config, review_by=today) as v:
                    merge(v)
                    v.released["at"] = "soon"
                    with tomorrow:
                        self._stale(v)
            with self.subTest("open", forge=forge), self._measured(config, review_by=today) as v, tomorrow:
                self.assertIn("stale journey evidence", self._unlanded(v, "verify_state")["error"])
            with self.subTest("moved upstream", forge=forge), self._measured(config, review_by=today) as v:
                v.move_upstream()
                v.outside("squash")
                with tomorrow:
                    self._stale(v)

    def test_the_stored_diff_of_gitlab_never_tells_the_upstream_before_a_fast_forward(self) -> None:
        for refreshed in (False, True):
            for fresh in (False, True):
                with self.subTest(refreshed=refreshed, fresh=fresh), self._measured(FORGES["gitlab"], 2) as v:
                    v.take_first()
                    self.assertIn("stale journey evidence", self._unlanded(v, "verify_state")["error"])
                    if fresh:
                        v.upstream_round(run_mechanical_checks_fn=_journeys(v.integ))
                    v.outside("fast-forward")
                    stored = v.integ if refreshed else v.fx.main
                    real = v._mr
                    with mock.patch.object(v, "_mr", lambda c, real=real, stored=stored: {
                            **real(c), "diff_refs": {"head_sha": v.head, "base_sha": stored}}):
                        for _ in range(2):
                            if fresh:
                                self._landed(v, v.land())
                            else:
                                self._stale(v)
                    self.assertEqual(v.merges, [])

    def test_a_fast_forward_that_gitlab_lists_no_push_of_waits_for_it(self) -> None:
        for commits in (1, 2):
            with self.subTest(commits=commits), self._measured(FORGES["gitlab"], commits) as v:
                v.outside("fast-forward")
                v.on["events"] = _failed
                self._stale(v)
                v.on.clear()
                events, v.events = v.events, []
                self._stale(v)
                self.assertIn("land it again", v.land()["error"])
                v.events = events
                self._landed(v, v.land())
                self.assertEqual(v.merges, [])

    def test_later_history_never_hides_the_upstream_before_a_merge(self) -> None:
        # GitHub's last count puts the merge first on page 501. GitLab's put its push last on a full page 50, then on page 51.
        for forge, counts in (("github", (99, 100, 250, 49_999, 50_000)), ("gitlab", (99, 100, 250, 4_998, 4_999, 5_000))):
            for later in counts:
                for moved in (False, True) if later == counts[-1] else (False,):
                    with self.subTest(forge=forge, later=later, moved=moved), self._buried(forge, later, moved) as v:
                        for _ in range(2):
                            if moved:
                                self._stale(v)
                            else:
                                self._landed(v, v.land())
                        self.assertEqual(v.merges, [])

    @contextlib.contextmanager
    def _buried(self, forge: str, later: int, moved: bool = False) -> Iterator[_Release]:
        """A release of two commits that somebody merged without a merge commit, before ``later`` others; ``moved``: onto an
        upstream that its journeys were not measured against."""
        with self._measured(FORGES[forge], 2) as v:
            if moved:
                v.take_first()
            v.outside("rebase" if forge == "github" else "fast-forward")
            v.activity[:0] = [{"before": OTHER, "after": OTHER}] * later
            v.events[:0] = [_push("other", OTHER, v.head)] * later
            yield v

    def test_history_that_cannot_be_followed_to_the_merge_names_no_upstream(self) -> None:
        def on_page(v: _Release, name: str, number: int, answer: Any) -> None:
            asked = itertools.count(1)
            v.on[name] = lambda: answer if next(asked) == number else None

        def looping(v: _Release, name: str) -> None:
            asked = itertools.count(1)

            def same() -> Any:
                self.assertLess(next(asked), 9, "the search goes round in circles")
                rows = json.dumps([_push("other", OTHER, v.head)] * 100)
                head = 'HTTP/2.0 200 OK\nLink: <https://api.github.com/x?after=100>; rel="next"\n\n' if name == "activity" else ""
                return subprocess.CompletedProcess([], 0, head + rows, "")

            v.on[name] = same

        for forge, name, head in (("github", "activity", "HTTP/2.0 200 OK\n\n"), ("gitlab", "events", "")):
            with self.subTest(forge=forge), self._buried(forge, 250) as v:
                for broken in (_failed(), *(subprocess.CompletedProcess([], 0, head + body, "") for body in ("{", "{}", "[1]"))):
                    with self.subTest(broken=broken.stdout or broken.stderr):
                        on_page(v, name, 2, broken)
                        self._stale(v)
                with self.subTest("the same page again"):
                    looping(v, name)
                    self._stale(v)
                v.on.clear()
                self._landed(v, v.land())
                self.assertEqual(v.merges, [])

    def test_a_merge_with_two_starts_or_none_names_no_upstream(self) -> None:
        for forge, later in (("github", 0), ("gitlab", 250)):
            for start in (OTHER, ZERO, "soon", None):
                with self.subTest("a second start", forge=forge, start=start), self._buried(forge, 0) as v:
                    # GitLab's second record of the landing is on a later page.
                    v.activity.append({**v.activity[0], "before": start})
                    v.events += [*[_push("other", OTHER, v.head)] * later, _push("main", start, v.head)]
                    self._stale(v)
                    v.activity.pop()
                    v.events.pop()
                    self._landed(v, v.land())
            for start in (ZERO, "soon", None):
                with self.subTest("no start", forge=forge, start=start), self._buried(forge, 0) as v:
                    v.activity[0]["before"] = v.events[0]["push_data"]["commit_from"] = start
                    self._stale(v)

    def test_the_search_of_github_ends_only_past_the_days_of_the_merge(self) -> None:
        with self._buried("github", 0) as v:
            day = datetime.now(timezone.utc).date()
            older = {"before": OTHER, "after": OTHER, "timestamp": f"{day - timedelta(days=9)}T12:00:00Z"}
            landing, asked = v.activity[0], []
            v.on["activity"] = lambda: asked.append(1)
            v.activity[:] = [older] * 350
            self._stale(v)
            self.assertEqual(len(asked), 1, "nothing before that page can be the merge")
            v.activity[:] = [*[older] * 99, {**older, "timestamp": f"{day}T12:00:00Z"}, landing]
            self._landed(v, v.land())

    def test_a_merge_by_somebody_else_is_held_to_the_upstream_before_it(self) -> None:
        shapes = {"github": (("squash", 2), ("rebase", 1), ("rebase", 2)),
                  "gitlab": (("squash", 2), ("merge", 2), ("fast-forward", 1), ("fast-forward", 2))}
        for forge, config in FORGES.items():
            for shape, commits in shapes[forge]:
                with self.subTest(shape, forge=forge, commits=commits), self._measured(config, commits) as v:
                    v.outside(shape)
                    for _ in range(2):
                        self._landed(v, v.land())
                    self.assertEqual(v.merges, [])
            with self.subTest("squash", forge=forge, upstream="moved"), self._measured(config, 2) as v:
                v.move_upstream()
                v.outside("squash")
                self._stale(v)
        for name, move in (("moved", _Release.move_upstream), ("took the first commit", _Release.take_first)):
            with self.subTest("rebase", upstream=name), self._measured(GITHUB, 2) as v:
                move(v)
                v.outside("rebase")
                self._stale(v)
        with self.subTest("rebase", upstream="moved, then verified again"), self._measured(GITHUB, 2) as v:
            v.upstream_round(run_mechanical_checks_fn=_journeys(v.move_upstream()))
            v.outside("rebase")
            self._landed(v, v.land())

    def test_what_upstream_already_had_of_the_release_did_not_arrive_with_it(self) -> None:
        for forge, config in FORGES.items():
            for had, shape in ((_Release.take_first, "squash"), (_Release.copy_first, "squash"),
                               *(((_Release.take_first, "rebase"), (_Release.copy_first, "rebase")) if forge == "github" else
                                 ((_Release.take_first, "fast-forward"), (_Release.take_first, "merge")))):
                for fresh in (False, True):
                    with self.subTest(had.__name__, forge=forge, shape=shape, fresh=fresh), self._measured(config, 2) as v:
                        had(v)
                        if fresh:
                            v.gate()  # brings the upstream commit into the checkout
                            v.upstream_round(run_mechanical_checks_fn=_journeys(v.fx.ref("main", v.fx.bares["origin"])))
                        v.outside(shape)
                        if fresh:
                            self._landed(v, v.land())
                        else:
                            self._stale(v)
                        self.assertEqual(v.merges, [])

    def test_an_attempt_that_merged_nothing_vouches_for_no_later_merge(self) -> None:
        for forge, config in FORGES.items():
            for name, answer in (("refused", _rejected), ("no answer", lambda: _failed("timeout"))):
                for upstream in ("unmoved", "moved", "moved, then verified again"):
                    with self.subTest(name, forge=forge, upstream=upstream), self._measured(config) as v:
                        v.on["merge"] = answer
                        self.assertFalse(v.land()["merged"])
                        v.on.clear()
                        if upstream != "unmoved":
                            new = v.move_upstream()
                            self.assertIn("stale journey evidence", self._unlanded(v, "verify_state")["error"])
                        if upstream == "moved, then verified again":
                            v.upstream_round(run_mechanical_checks_fn=_journeys(new))
                        v.outside("squash")
                        if upstream == "moved":
                            self._stale(v)
                            continue
                        row = self._landed(v, v.land())
                        self.assertEqual(row["evidence"]["attempt_id"] is not None, upstream == "unmoved")
                        self.assertEqual(len(v.merges), 1)

    def test_a_merge_is_recorded_with_the_commit_its_governing_round_is_about(self) -> None:
        for forge, config in FORGES.items():
            for again in (False, True):
                with self.subTest(forge=forge, again=again), _releasing(config, published=True) as v:
                    v.move_upstream()
                    live = v.rewrite()
                    rebased = {"expected_head_sha": live, "allow_patch_continuity": True}
                    v.on["merge"] = lambda: _failed("timeout")
                    attempt = v.land(**rebased)
                    self.assertTrue(attempt["unconfirmed"])
                    v.on.clear()
                    if again:
                        v.upstream_round()
                    v.outside("squash")
                    row = self._landed(v, v.land(**rebased), head=live, verified=live if again else v.head)
                    self.assertEqual((row["evidence"]["verification"]["round_id"], row["evidence"]["attempt_id"]),
                                     (_trail_rows("spawn_verify")[0]["id"], None if again else attempt["attempt_id"]))

    def test_without_a_base_from_github_only_the_first_parent_counts(self) -> None:
        for shape, commits, settles in (("squash", 2, True), ("rebase", 1, True), ("rebase", 2, False)):
            with self.subTest(shape, commits=commits), self._measured(GITHUB, commits) as v:
                v.outside(shape)
                v.on["activity"] = _failed
                if settles:
                    self._landed(v, v.land())
                    continue
                self._stale(v)
                v.on.clear()
                self._landed(v, v.land())

    def test_a_fast_forward_is_held_to_the_upstream_its_round_was_verified_against(self) -> None:
        for fresh in (True, False):
            with self.subTest(fresh=fresh), self._measured(FORGES["gitlab"]) as v:
                old, new = v.fx.main, v.move_upstream()
                live = v.rewrite()
                v.gate()  # brings the live head into the checkout
                v.upstream_round(run_mechanical_checks_fn=_journeys(new if fresh else old))
                v.outside("fast-forward")
                if fresh:
                    v.move_upstream("later")
                    self._landed(v, v.land(expected_head_sha=live), head=live, verified=live)
                else:
                    self._stale(v, expected_head_sha=live)

    def _stale(self, v: _Release, **over: Any) -> None:
        self.assertIn("stale journey evidence", self._unsettled(v, **over)["error"])

    def test_what_holds_a_rebased_release_while_open_holds_it_once_merged(self) -> None:
        def rejected(v: _Release) -> None:
            _git(v.fx.checkout, "pull", "-q", "--ff-only", str(v.fx.bares["origin"]), "main")
            v.pull()
            v.combined("reject")

        for forge, config in FORGES.items():
            for name, hold in (("nothing", None), ("its checks fail", lambda v: v.mechanical("fail")),
                               ("a later combined round rejects", rejected)):
                with self.subTest(name, forge=forge), _releasing(config, published=True) as v:
                    v.move_upstream()
                    live = v.rewrite()
                    rebased = {"expected_head_sha": live, "allow_patch_continuity": True}
                    v.on["merge"] = lambda: _failed("timeout")
                    self.assertTrue(v.land(**rebased)["unconfirmed"])
                    v.on.clear()
                    if hold is not None:
                        hold(v)
                        self.assertEqual((v.land(**rebased)["check"], v.recorded("land_change", "merged")), ("verify_state", []))
                    v.outside("squash")  # or the late merge arrives
                    asked = len(v.merges)
                    if hold is not None:
                        self._unsettled(v, **rebased)
                    if name == "its checks fail":
                        v.mechanical("pass")
                    if hold is not rejected:
                        for _ in range(2):
                            self._landed(v, v.land(**rebased), head=live)
                    self.assertEqual(len(v.merges), asked)

    def test_the_gate_compares_the_patch_from_the_base_of_the_governing_round(self) -> None:
        def continuity(gate: dict[str, Any]) -> tuple[Any, bool]:
            found = gate["patch_continuity"]
            return found["continuous"], bool(found["verified_patch_id"]) and found["verified_patch_id"] == found["head_patch_id"]

        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config, published=True) as v:
                base = v.move_upstream()
                v.rewrite()
                self.assertEqual(continuity(v.gate(verified_head_sha=v.head)), (True, True), "the opening round governs")
                verified = v.rewrite(change="edited")
                self.assertEqual(continuity(v.gate(verified_head_sha=v.head)), (False, False))
                v.upstream_round()
                v.move_upstream("elsewhere too")
                v.rewrite(change="edited again", commits=f"{base}..{verified}")
                self.assertEqual(continuity(v.gate(verified_head_sha=verified)), (False, False))
                live = v.rewrite(commits=f"{base}..{verified}")
                self.assertEqual(continuity(v.gate(verified_head_sha=verified)), (True, True))
                res = v.land(expected_head_sha=live, allow_patch_continuity=True)
                self._landed(v, res, head=live, verified=verified)
                self.assertEqual(continuity(res["gate"]), (True, True))

    def test_a_recorded_merge_by_somebody_else_outlives_a_later_policy(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _releasing(config, published=True, reviewers=POLICY) as v:
                v.merge(v.released)
                row = self._landed(v, v.land())
                self.assertEqual((row["evidence"]["attempt_id"], row["evidence"]["specialist_review"]["state"]), (None, "pass"))
                _set_repo_field(v.fx.slug, specialist_reviewers=[{**POLICY[0], "brief": "Another brief."}])
                again = v.land()
                self.assertEqual(self._landed(v, again), row)
                self.assertEqual((again["verification"], v.merges), (row["evidence"]["verification"], []))
                for over in ({"verification": {"verified": False}}, {"verified_head_sha": None}, {"reconciled": False}):
                    with self.subTest(over=over), mock.patch(
                            "factonio.repos.land_fork.query_decisions_in_append_order", side_effect=self._altered(row, over)):
                        self.assertEqual(v.land()["check"], "verify_state")

    @staticmethod
    def _altered(row: dict[str, Any], over: dict[str, Any]) -> Callable[..., Any]:
        from factonio.trail import query_decisions_in_append_order as read

        return lambda names, **kw: [{**row, "evidence": {**row["evidence"], **over}}] if names == ("land_change",) else read(names, **kw)


if __name__ == "__main__":
    unittest.main()
