"""Repeating a direct GitHub Publish after an interruption: each write at most once, one receipt, nothing guessed (#949).

The remote is a real bare repository and the forge a stateful stand-in. Attempted pushes and creations are counted where they
are sent, apart from the pull requests that exist and from what the Trail recorded."""

from __future__ import annotations

import contextlib
import itertools
import json
import sqlite3
import subprocess
import threading
import unittest
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests._env import isolated_hermes_home
from tests._repo_fixtures import PublishFixture, _cli, _commit, _git, _git_env, _trail_rows, seed_local_verification

URL = "https://github.com/acme/sample/pull/"
LOST = subprocess.TimeoutExpired(["gh"], 60)


class _Killed(BaseException):
    """The process ends here: nothing after it runs."""


class _World:
    """``pushes`` and ``creates``: every attempt, whatever became of it. ``on[step]`` runs instead of (``push``, ``create``,
    ``view``, ``list``) and gets the real effect; ``row(decision, result)`` runs before a Trail row is written."""

    def __init__(self, home: Path) -> None:
        from factonio import repos, trail

        self.fx = PublishFixture(home)
        self.pushes: list[str] = []
        self.creates: list[dict[str, Any]] = []
        self.prs: list[dict[str, Any]] = []
        self.on: dict[str, Callable[[Callable[[], Any]], Any]] = {}
        self.row: Callable[[str, str], None] = lambda decision, result: None
        self._git, self._append = repos._run_git, trail.log_decision

    def open(self, number: int = 42, **fields: Any) -> dict[str, Any]:
        pr = {"number": number, "url": f"{URL}{number}", "state": "OPEN", "isDraft": False, "baseRefName": "main",
              "headRefName": "feat/x", "headRefOid": self.fx.sha, "isCrossRepository": False,
              "headRepository": {"name": "sample", "nameWithOwner": "acme/sample"},
              "headRepositoryOwner": {"login": "acme"}, "title": "Add x", "body": "Why", **fields}
        self.prs.append(pr)
        return pr

    def _create(self, args: list[str]) -> Any:
        value = {name: args[args.index(name) + 1] for name in ("--head", "--base", "--title", "--body-file")}
        body = Path(value["--body-file"]).read_bytes().decode("utf-8")
        self.creates.append({"title": value["--title"], "body": body})

        def effect() -> Any:
            pr = self.open(42 + len(self.prs), baseRefName=value["--base"], headRefName=value["--head"], body=body,
                           title=value["--title"], isDraft="--draft" in args)
            return subprocess.CompletedProcess(args, 0, pr["url"] + "\n", "")

        return self.on["create"](effect) if "create" in self.on else effect()

    def _read(self, args: list[str]) -> Any:
        if args[1] == "list":
            return subprocess.CompletedProcess(args, 0, json.dumps([p for p in self.prs if p["state"] == "OPEN"]), "")
        found = [p for p in self.prs if str(p["number"]) == args[2]]
        return subprocess.CompletedProcess(args, 0 if found else 1, json.dumps(found[0]) if found else "", "not found")

    def gh(self, args: list[str], **_kw: Any) -> Any:
        if args[1] == "create":
            return self._create(args)
        return self.on.get(args[1], lambda effect: effect())(lambda: self._read(args))

    def git(self, args: list[str], **kw: Any) -> Any:
        if args[0] != "push":
            return self._git(args, **kw)
        self.pushes.append(args[-1])
        return self.on.get("push", lambda effect: effect())(lambda: self._git(args, **kw))

    def append(self, decision: str, **kw: Any) -> Any:
        self.row(decision, kw["result"])
        return self._append(decision, **kw)

    def publish(self, **kw: Any) -> dict[str, Any]:
        from factonio import repos

        return repos.publish_pr("acme/sample", kw.pop("branch", "feat/x"), **{
            "expected_head_sha": self.fx.sha, "title": "Add x", "body": "Why", "workstream": "t-pub", **kw})

    def interrupted(self, **kw: Any) -> None:
        with contextlib.suppress(_Killed):
            self.publish(**kw)
            raise AssertionError("the publication was not interrupted")

    @property
    def sent(self) -> tuple[int, int]:
        return len(self.pushes), len(self.creates)

    @staticmethod
    def receipts() -> list[int]:
        return [r["evidence"]["change_id"] for r in _trail_rows("publish_change") if r["result"] == "published"]


@contextlib.contextmanager
def _world() -> Iterator[_World]:
    from factonio import repos, trail

    with isolated_hermes_home(stores=True) as home, _git_env():
        world = _World(home)
        with mock.patch.object(repos, "_run_gh", world.gh), mock.patch.object(repos, "_run_git", world.git), \
                mock.patch.object(trail, "log_decision", world.append):
            yield world


def _raise(exc: BaseException) -> Any:
    raise exc


def _then(exc: BaseException) -> Callable[[Callable[[], Any]], Any]:
    """The effect happens, its answer is lost."""
    def lose(effect: Callable[[], Any]) -> Any:
        effect()
        raise exc
    return lose


def _failing(*lost: tuple[str, str], exc: Optional[BaseException] = None) -> Callable[[str, str], None]:
    def row(decision: str, result: str) -> None:
        if (decision, result) in lost:
            raise exc or sqlite3.OperationalError("disk I/O error")
    return row


def _stages() -> list[str]:
    return [r["evidence"]["direct_publish"]["step"] for r in reversed(_trail_rows("publish_intent"))]


class _Case(unittest.TestCase):
    def assertStopped(self, world: _World, check: str, *, sent: tuple[int, int], **kw: Any) -> dict[str, Any]:
        """Publishing sends nothing more and leaves neither a receipt nor a changed earlier row."""
        before = _trail_rows("publish_change")
        res = world.publish(**kw)
        self.assertEqual((res["ok"], res["published"], res["check"], world.sent, world.receipts()),
                         (False, False, check, sent, []), res)
        self.assertEqual([r for r in _trail_rows("publish_change") if r in before], before)
        self.assertEqual(world.fx.origin_ref("main"), world.fx.base_sha)
        return res

    def assertRecovered(self, world: _World, res: dict[str, Any], *, sent: tuple[int, int] = (1, 1)) -> None:
        self.assertEqual((res["ok"], res["published"], res["change_id"], res["url"], res["head_sha"]),
                         (True, True, 42, f"{URL}42", world.fx.sha), res)
        self.assertEqual((world.sent, world.receipts(), len(world.prs)), (sent, [42], 1))


class TestSettlement(_Case):
    def test_an_interruption_after_the_forge_named_the_pull_request_is_confirmed_once(self) -> None:
        def view_fails(world: _World) -> None:
            world.on["view"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 502")
            self.assertEqual(world.publish()["check"], "readback_failed")

        def killed_at(step: str) -> Callable[[_World], None]:
            def run(world: _World) -> None:
                world.on[step] = lambda _: _raise(_Killed())
                world.interrupted()
            return run

        def killed_before_the_receipt(world: _World) -> None:
            world.row = _failing(("publish_change", "published"), exc=_Killed())
            world.interrupted()

        def number_only_in_the_outcome(world: _World) -> None:
            world.row = _failing(("publish_intent", "created"))
            view_fails(world)

        def reply_with_an_error(world: _World) -> None:
            def create(effect: Callable[[], Any]) -> Any:
                return subprocess.CompletedProcess([], 1, effect().stdout, "pull request update failed")
            world.on["create"] = create
            view_fails(world)

        for name, interrupt in {"readback fails": view_fails, "killed at the readback": killed_at("view"),
                                "killed after the readback": killed_before_the_receipt,
                                "the number is only in the outcome": number_only_in_the_outcome,
                                "created, then failed": reply_with_an_error}.items():
            with self.subTest(name), _world() as world:
                interrupt(world)
                earlier = _trail_rows("publish_change")
                self.assertEqual((world.sent, world.receipts()), ((1, 1), []))
                world.on.clear()
                world.row = _failing()
                res = world.publish(actor="human")
                self.assertRecovered(world, res)
                self.assertEqual((res["pushed"], res["created"]), (False, False), "it wrote nothing itself")
                newest, *rest = _trail_rows("publish_change")
                self.assertEqual((rest, newest["evidence"]["direct_publish"]["recovered"]), (earlier, True))

    def test_a_receipt_that_cannot_be_written_is_no_publication(self) -> None:
        for wrong in ("raises", "answers nothing"):
            with self.subTest(wrong), _world() as world:
                if wrong == "raises":
                    world.row = _failing(("publish_change", "published"))
                    res = world.publish()
                else:
                    from factonio import trail

                    def silent(decision: str, real: Any = trail.record_transition, **kw: Any) -> Any:
                        return None if kw["result"] == "published" else real(decision, **kw)

                    with mock.patch.object(trail, "record_transition", silent):
                        res = world.publish()
                self.assertEqual([res[k] for k in ("ok", "published", "refused", "check", "pushed", "created", "change_id")],
                                 [False, False, False, "unrecorded", True, True, 42])
                self.assertIn(f"{URL}42", res["error"])
                self.assertEqual((world.receipts(), world.fx.origin_ref("feat/x")), ([], world.fx.sha))
                world.row = _failing()
                self.assertRecovered(world, world.publish())

    def test_the_command_fails_until_the_receipt_is_written(self) -> None:
        with _world() as world:
            argv = ("publish-change", "acme/sample", "feat/x", "--expected-head-sha", world.fx.sha, "--title", "Add x",
                    "--body", "Why", "--workstream", "t-pub", "--json")
            world.row = _failing(("publish_change", "published"))
            code, out, _ = _cli()(*argv)
            self.assertEqual((code, json.loads(out)["check"]), (1, "unrecorded"))
            world.row = _failing()
            code, out, _ = _cli()(*argv)
            self.assertEqual(code, 0)
            self.assertRecovered(world, json.loads(out))

    def test_a_failure_keeps_its_cause_when_the_trail_loses_it_too(self) -> None:
        with _world() as world:
            world.on["view"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 502")
            world.row = _failing(("publish_change", "error"))
            res = world.publish()
            self.assertEqual((res["check"], res["created"]), ("readback_failed", True))
            self.assertRegex(res["error"], "HTTP 502.*could not record")
            world.on.clear()
            self.assertRecovered(world, world.publish())

    def test_a_settled_request_repeats_neither_write_receipt_nor_cleanup(self) -> None:
        from factonio import repos

        with _world() as world:
            self.assertRecovered(world, world.publish())
            self.assertEqual(_stages(), ["push", "create", "created"])
            rows = _trail_rows("publish_change")
            with mock.patch.object(repos, "_branch_housekeeping") as cleanup:
                self.assertRecovered(world, world.publish())
            cleanup.assert_not_called()
            self.assertEqual(_trail_rows("publish_change"), rows)

    def test_a_receipt_whose_commit_was_not_acknowledged_counts_once(self) -> None:
        from factonio import trail

        with _world() as world:
            append = trail.log_decision

            def lost_ack(decision: str, **kw: Any) -> Any:
                row = append(decision, **kw)
                return _raise(sqlite3.OperationalError("disk I/O error")) if kw["result"] == "published" else row

            with mock.patch.object(trail, "log_decision", lost_ack):
                self.assertEqual(world.publish()["check"], "unrecorded")
            self.assertRecovered(world, world.publish())

    def test_concurrent_confirmations_write_one_receipt(self) -> None:
        with _world() as world:
            world.on["view"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 502")
            world.publish()
            world.on.clear()
            results: list[dict[str, Any]] = []
            start = threading.Barrier(4)

            def confirm() -> None:
                start.wait(timeout=30)
                results.append(world.publish())

            threads = [threading.Thread(target=confirm) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
            self.assertEqual(len(results), 4)
            for res in results:
                self.assertRecovered(world, res)

    def test_the_trail_takes_a_reserved_receipt_once(self) -> None:
        """The locks aside: two calls that both saw no receipt."""
        from factonio.repos.publish_change import record_publish
        from factonio.trail import new_decision_id

        with _world() as world:
            row_id = new_decision_id()
            for _ in range(2):
                self.assertTrue(record_publish({"change_id": 42}, outcome="published", reason="published", card_id=None,
                                               repo_slug="acme-sample", workstream="t-pub", actor=None, row_id=row_id))
            self.assertEqual(world.receipts(), [42])


class TestUncertainty(_Case):
    def test_a_creation_without_an_answer_stays_pending_whatever_shows_up(self) -> None:
        silent: dict[str, Callable[[Callable[[], Any]], Any]] = {
            "never sent back": _then(LOST), "not visible yet": lambda _: _raise(LOST),
            "killed": _then(_Killed()), "server error": lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 502"),
            "unknown failure": lambda _: subprocess.CompletedProcess([], 1, "", "pull request already exists"),
            "no address": lambda e: subprocess.CompletedProcess([], 0, "", str(e())),
            "another repository": lambda e: subprocess.CompletedProcess([], 0, e().stdout.replace("acme", "evil"), ""),
            "two addresses": lambda e: subprocess.CompletedProcess([], 0, e().stdout + f"{URL}7\n", "")}
        for name, create in silent.items():
            with self.subTest(name), _world() as world:
                world.on["create"] = create
                with contextlib.suppress(_Killed):
                    self.assertFalse(world.publish()["published"])
                world.on.clear()
                self.assertStopped(world, "change_unconfirmed", sent=(1, 1))
                if not world.prs:
                    world.open()  # the very same branches, commit, title and text
                for _ in range(2):
                    self.assertTrue(self.assertStopped(world, "change_unconfirmed", sent=(1, 1))["refused"])
                self.assertEqual(world.fx.origin_ref("feat/x"), world.fx.sha)

    def test_nothing_in_between_hides_a_pending_creation(self) -> None:
        with _world() as world:
            world.on["create"] = lambda _: _raise(LOST)
            world.publish()
            world.on.clear()
            self.assertStopped(world, "head_drift", sent=(1, 1), expected_head_sha="0" * 40)
            seed_local_verification("acme/sample", "feat/x", world.fx.sha, workstream="t-other")
            for changed in ({"title": "Other"}, {"body": "Other"}, {"draft": True}, {"actor": "human"}, {"card_id": "t_1"},
                            {"workstream": "t-other"}):
                with self.subTest(changed=changed):
                    self.assertStopped(world, "change_unconfirmed", sent=(1, 1), **changed)
            _git(world.fx.local, "checkout", "-q", "feat/x")
            moved = _commit(world.fx.local, {"y.txt": "y\n"}, "more")
            world.fx.verify(sha=moved)
            self.assertStopped(world, "change_unconfirmed", sent=(1, 1), expected_head_sha=moved)

    def test_a_named_pull_request_is_only_confirmed_for_its_own_request(self) -> None:
        with _world() as world:
            world.on["view"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 502")
            world.publish()
            world.on.clear()
            for changed in ({"title": "Other"}, {"body": "Why "}, {"draft": True}):
                with self.subTest(changed=changed):
                    self.assertIn("#42", self.assertStopped(world, "change_unconfirmed", sent=(1, 1), **changed)["error"])
            self.assertRecovered(world, world.publish())

    def test_a_different_pull_request_is_never_adopted(self) -> None:
        with _world() as world:
            world.on["view"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 502")
            world.publish()
            world.on.clear()
            world.prs.clear()
            world.open(43)
            self.assertStopped(world, "readback_failed", sent=(1, 1))

    def test_the_first_confirmation_checks_the_source_too(self) -> None:
        from factonio import repos

        fork = {"name": "sample", "nameWithOwner": "evil/sample"}
        for wrong in ({"headRefName": "feat/y"}, {"isCrossRepository": True, "headRepository": fork},
                      {"headRepository": fork}, {"headRepositoryOwner": {"login": "evil"}},
                      {"headRepository": {"name": "other", "nameWithOwner": "acme/sample"}}, {"isCrossRepository": None}, {"headRepository": None}, {"isDraft": True}):
            with self.subTest(wrong=wrong), _world() as world:
                def view(effect: Callable[[], Any], wrong: dict[str, Any] = wrong) -> Any:
                    return subprocess.CompletedProcess([], 0, json.dumps({**json.loads(effect().stdout), **wrong}), "")

                world.on["view"] = view
                with mock.patch.object(repos, "_branch_housekeeping") as cleanup:
                    self.assertStopped(world, "readback_mismatch", sent=(1, 1))
                    self.assertStopped(world, "readback_mismatch", sent=(1, 1))
                cleanup.assert_not_called()
                world.on.clear()
                self.assertRecovered(world, world.publish())

    def test_a_live_pull_request_that_differs_in_anything_is_not_confirmed(self) -> None:
        wrong: dict[str, Any] = {
            "number": [43, "42", True, None], "url": [f"{URL}43", f"{URL}42/files", None, URL.replace("acme", "evil") + "42",
                                                     URL.replace("github.com", "ghe.example") + "42"],
            "state": ["CLOSED", "MERGED", None], "headRefOid": ["0" * 40, None], "headRefName": ["feat/y", "Feat/x", None],
            "baseRefName": ["develop", None], "isDraft": [True, None], "isCrossRepository": [True, None],
            "headRepository": [None, {"name": "sample", "nameWithOwner": "evil/sample"}, {},
                               {"name": "other", "nameWithOwner": "acme/sample"}, {"name": 7, "nameWithOwner": "acme/sample"}],
            "headRepositoryOwner": [{"login": "evil"}, {"login": 7}, "acme"]}
        with _world() as world:
            world.on["view"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 502")
            world.publish()
            world.on.clear()
            right = dict(world.prs[0])
            for key, value in ((k, v) for k, values in wrong.items() for v in values):
                with self.subTest(key=key, value=value):
                    world.prs[0] = {**right, key: value}
                    world.on["view"] = lambda _: subprocess.CompletedProcess([], 0, json.dumps(world.prs[0]), "")
                    self.assertStopped(world, "readback_mismatch", sent=(1, 1))
            for text in ("", "[]", "{", "null"):
                with self.subTest(text=text):
                    world.on["view"] = lambda _, text=text: subprocess.CompletedProcess([], 0, text, "")
                    self.assertStopped(world, "readback_failed", sent=(1, 1))
            world.on.clear()
            world.prs[0] = {**right, "headRepository": {"name": "sample"}}  # what older versions of gh report
            self.assertRecovered(world, world.publish())
            world.prs[0] = {**right, "headRepositoryOwner": {"login": "evil"}}  # nor does a settled one replay as success
            self.assertEqual((world.publish()["check"], world.sent, world.receipts()), ("readback_mismatch", (1, 1), [42]))

    def test_a_source_is_named_in_full_or_by_owner_and_name(self) -> None:
        from factonio.repos.publish_attempt import readback_problem

        live = {"number": 9, "url": "https://ghe.example/Acme/App/pull/9", "state": "OPEN", "isDraft": False,
                "baseRefName": "main", "headRefName": "b", "headRefOid": "a" * 40, "isCrossRepository": False}
        full, name, owner = {"nameWithOwner": "Acme/App"}, {"name": "app"}, {"login": "ACME"}
        for head, by, right in ((full, None, True), ({**full, **name}, owner, True), (name, owner, True),
                                ({**name, "nameWithOwner": ""}, owner, True), (name, None, False), ({}, owner, False),
                                ({**full, "name": "x"}, owner, False), (full, {"login": "x"}, False),
                                ({**name, "nameWithOwner": "x/app"}, owner, False)):
            with self.subTest(head=head, owner=by):
                problem = readback_problem({**live, "headRepository": head, "headRepositoryOwner": by}, 9, host="ghe.example",
                                           repo="acme/app", branch="b", base="main", head_sha="a" * 40, draft=False)
                self.assertEqual(problem is None, right, problem)

    def test_a_step_the_trail_cannot_announce_is_not_made(self) -> None:
        for step, sent in (("push", (0, 0)), ("create", (1, 0))):
            with self.subTest(step), _world() as world:
                count = itertools.count()

                def row(decision: str, _result: str, step: str = step, count: Any = count) -> None:
                    if decision == "publish_intent" and next(count) == ("push", "create").index(step):
                        raise sqlite3.OperationalError("disk I/O error")

                world.row = row
                res = self.assertStopped(world, "unrecorded", sent=sent)
                self.assertEqual((res["pushed"], res["refused"]), (step == "create", step == "push"))
                world.row = _failing()
                self.assertRecovered(world, world.publish())

    def test_unreadable_or_contradictory_history_stops_before_any_write(self) -> None:
        from factonio import trail
        from factonio.repos import publish_direct

        with _world() as world:
            with mock.patch.object(publish_direct, "query_decisions_in_append_order", side_effect=sqlite3.DatabaseError("bad")):
                self.assertStopped(world, "state_unknown", sent=(0, 0))
            world.on["create"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 403: denied")
            world.publish()
            record = _trail_rows("publish_intent")[0]["evidence"]["direct_publish"]
            trail.log_decision("publish_intent", workstream="t-pub", repo_slug="acme-sample", result="created",
                               evidence={"direct_publish": {**record, "step": "created", "change_id": 42}})
            self.assertStopped(world, "state_unknown", sent=(1, 1))

    def _damage(self, decision: str, step: str, evidence: Optional[str]) -> None:
        """Damage one stored row on disk (``None``: it is gone), past the triggers that keep Factonio from doing so."""
        from factonio.trail.store import resolve_db_path

        (row,) = [r for r in _trail_rows(decision) if r["evidence"]["direct_publish"]["step"] == step]
        with contextlib.closing(sqlite3.connect(resolve_db_path(None))) as conn, conn:
            guards = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").fetchall()
            for name, _ in guards:
                conn.execute(f"DROP TRIGGER {name}")
            if evidence is None:
                conn.execute("DELETE FROM decisions WHERE id = ?", (row["id"],))
            else:
                conn.execute("UPDATE decisions SET evidence_json = ? WHERE id = ?", (evidence, row["id"]))
            for _, sql in guards:
                conn.execute(sql)

    def test_a_stage_that_became_unreadable_never_allows_another_write(self) -> None:
        """The creation got no answer; then one row of its history is damaged on disk."""
        damage = [*itertools.product((False, True), ("push", "create"), ("{}", "not json", "[]", "null")),
                  *((False, step, None) for step in ("push", "create"))]  # a killed call left no outcome that misses it
        for killed, step, evidence in damage:
            with self.subTest(killed=killed, step=step, evidence=evidence), _world() as world:
                world.on["create"] = lambda _, killed=killed: _raise(_Killed() if killed else LOST)
                with contextlib.suppress(_Killed):
                    self.assertEqual(world.publish()["check"], "create_failed")
                world.on.clear()
                self._damage("publish_intent", step, evidence)
                for _ in range(2):
                    self.assertStopped(world, "state_unknown", sent=(1, 1))
                world.open()
                self.assertStopped(world, "state_unknown", sent=(1, 1))
        for decision, step, check in (("publish_change", "unsettled", "change_unconfirmed"),
                                      ("publish_intent", "created", "state_unknown")):
            with self.subTest(decision=decision, step=step), _world() as world:
                world.on["create" if step == "unsettled" else "view"] = lambda _: _raise(LOST)
                world.publish()
                world.on.clear()
                self._damage(decision, step, "{}")
                self.assertStopped(world, check, sent=(1, 1))

    def test_rows_of_other_routes_repositories_and_versions_do_not_stop_a_publication(self) -> None:
        from factonio import trail

        with _world() as world:
            fork = {"attempt_id": "d_1", "target_repo": "me/sample", "base_branch": "integ", "unconfirmed": True}
            old = {"repo": "acme/sample", "branch": "feat/x", "base_branch": "main", "head_sha": world.fx.sha,
                   "gate": {"check": "create_failed", "pushed": True, "created": False, "published": False}}
            for decision, slug, result, evidence in (
                    ("publish_intent", "acme-sample", "started", fork), ("publish_change", "acme-sample", "error", fork),
                    ("publish_change", "acme-sample", "error", old), ("publish_change", "acme-sample", "refused", {}),
                    ("publish_intent", "acme-other", "started", {})):
                trail.log_decision(decision, workstream="t-pub", repo_slug=slug, result=result, evidence=evidence)
            self.assertRecovered(world, world.publish())

    def test_a_push_without_an_answer_is_not_repeated_until_it_shows(self) -> None:
        with _world() as world:
            world.on["push"] = lambda _: _raise(subprocess.TimeoutExpired(["git"], 120))
            self.assertEqual(world.publish()["check"], "push_failed")
            world.on.clear()
            self.assertStopped(world, "push_unconfirmed", sent=(1, 0))
            _git(world.fx.local, "push", "-q", "origin", f"{world.fx.sha}:refs/heads/feat/x")  # it arrives
            self.assertRecovered(world, world.publish())

    def test_an_older_creation_without_a_number_is_not_repeated(self) -> None:
        from factonio import trail

        with _world() as world:
            row = {"repo": "acme/sample", "branch": "feat/x", "base_branch": "main", "head_sha": world.fx.sha}
            gate = {"check": "readback_failed", "pushed": True, "created": True, "published": False}
            trail.log_decision("publish_change", workstream="t-pub", repo_slug="acme-sample", result="error",
                               evidence={**row, "gate": {**gate, "created": False}})
            trail.log_decision("publish_change", workstream="t-pub", repo_slug="acme-sample", result="error",
                               evidence={**row, "head_sha": "0" * 40, "gate": gate})
            world.on["push"] = lambda _: subprocess.CompletedProcess([], 1, "", "! [remote rejected] feat/x (hook declined)")
            self.assertStopped(world, "push_failed", sent=(1, 0))  # neither row says one was opened for this commit
            trail.log_decision("publish_change", workstream="t-pub", repo_slug="acme-sample", result="error",
                               evidence={**row, "gate": gate})
            self.assertStopped(world, "change_unconfirmed", sent=(1, 0))


class TestResumption(_Case):
    def _pushed_only(self, world: _World) -> None:
        world.on["push"] = _then(_Killed())
        world.interrupted()
        world.on.clear()
        self.assertEqual((world.sent, world.fx.origin_ref("feat/x")), ((1, 0), world.fx.sha))

    def test_a_publication_stopped_after_its_push_only_opens_the_pull_request(self) -> None:
        for draft, body in ((False, "Why"), (True, "# Ünï\r\n\n<!-- kept -->  \n")):
            with self.subTest(draft=draft), _world() as world:
                world.on["push"] = _then(_Killed())
                world.interrupted(draft=draft, body=body)
                world.on.clear()
                res = world.publish(draft=draft, body=body)
                self.assertRecovered(world, res)
                self.assertEqual((res["pushed"], res["created"], res["draft"]), (False, True, draft))
                self.assertEqual(world.creates, [{"title": "Add x", "body": body}])

    def test_a_definite_refusal_allows_the_missing_step_again(self) -> None:
        for step, sent in (("push", (2, 1)), ("create", (1, 2))):
            with self.subTest(step), _world() as world:
                said = "! [remote rejected] feat/x (hook declined)" if step == "push" else "HTTP 403: denied"
                world.on[step] = lambda _, said=said: subprocess.CompletedProcess([], 1, "", said)
                self.assertEqual(world.publish()["check"], f"{step}_failed")
                world.on.clear()
                self.assertRecovered(world, world.publish(), sent=sent)

    def test_a_refused_creation_is_not_requested_again_unless_none_is_open(self) -> None:
        many = [{"number": n, "state": "OPEN", "headRefName": "feat/x", "baseRefName": "main", "isCrossRepository": True}
                for n in range(1, 1002)]
        own = {**many[0], "isCrossRepository": False}
        listings: dict[str, tuple[str, str, int]] = {
            "failed": ("change_check_failed", "[]", 1), "not JSON": ("change_check_failed", "[", 0),
            "no list": ("change_check_failed", "{}", 0), "partial row": ("change_check_failed", '[{"number": 7}]', 0),
            **{f"{key}={value!r}": ("change_check_failed", json.dumps([{**own, key: value}]), 0) for key, value in (
                ("state", "UNKNOWN"), ("state", "open"), ("state", None), ("baseRefName", " "), ("baseRefName", "main "),
                ("baseRefName", "\t"), ("baseRefName", None), ("headRefName", " "), ("headRefName", ""),
                ("baseRefName", "main~1"), ("baseRefName", "a..b"), ("baseRefName", "HEAD"), ("headRefName", "feat//x"),
                ("headRefName", "feat/x^"), ("headRefName", "@{-1}"), ("baseRefName", "x.lock"),
                ("isCrossRepository", None), ("isCrossRepository", "false"), ("number", 0), ("number", True))},
            "a conflict after a bad row": ("change_check_failed", json.dumps([{**own, "state": "UNKNOWN"}, own]), 0),
            "too many names": ("change_check_failed", json.dumps([{**own, "baseRefName": f"b{n}"} for n in range(21)]), 0),
            "too many": ("change_check_failed", json.dumps(many), 0),
            "one of somebody": ("change_conflict", json.dumps([own]), 0)}
        with _world() as world:
            world.on["create"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 403: denied")
            world.publish()
            for name, (check, out, code) in listings.items():
                with self.subTest(name):
                    world.on["list"] = lambda _, out=out, code=code: subprocess.CompletedProcess([], code, out, "")
                    res = self.assertStopped(world, check, sent=(1, 1))
                    self.assertEqual(res["refused"], check == "change_conflict")
        absent = {"none": [], "all of forks": many[:1000], "another base": [{**own, "baseRefName": "release/1.x"}],
                  "closed": [{**own, "state": "CLOSED"}]}
        for name, rows in absent.items():
            with self.subTest(name), _world() as world:
                world.on["create"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 403: denied")
                world.publish()
                world.on = {"list": lambda _, rows=rows: subprocess.CompletedProcess([], 0, json.dumps(rows), "")}
                self.assertRecovered(world, world.publish(), sent=(1, 2))

    def test_the_earlier_attempt_is_no_permission(self) -> None:
        from factonio.orchestrator.pause_actions import pause_workstream

        def rejected(world: _World) -> None:
            seed_local_verification("acme/sample", "feat/x", world.fx.sha, verdict="reject")

        spent = {"publish_policy": "ask", "approved_head_sha": None}
        for name, change, terms, check in (
                ("verification", rejected, {}, "local_verification"), ("approval", lambda _: None, spent, "publish_policy"),
                ("pause", lambda _: pause_workstream("t-pub"), {}, "workstream_paused")):
            for step in ("push", "view"):
                with self.subTest(name, step=step), _world() as world:
                    world.on[step] = _then(_Killed())
                    world.interrupted()
                    world.on.clear()
                    change(world)
                    self.assertTrue(self.assertStopped(world, check, sent=world.sent, **terms)["refused"])

    def test_a_target_that_changed_stops_the_creation(self) -> None:
        def move(world: _World) -> None:
            _git(world.fx.origin, "update-ref", "refs/heads/feat/x", world.fx.base_sha)

        def drop_base(world: _World) -> None:
            _git(world.fx.origin, "update-ref", "refs/heads/other", world.fx.base_sha)
            _git(world.fx.origin, "symbolic-ref", "HEAD", "refs/heads/other")
            _git(world.fx.origin, "update-ref", "-d", "refs/heads/main")

        with _world() as world:
            self._pushed_only(world)
            move(world)
            self.assertStopped(world, "push_unconfirmed", sent=(1, 0))
        with _world() as world:
            world.on["create"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 403: denied")
            world.publish()
            move(world)
            self.assertStopped(world, "push_conflict", sent=(1, 1))
            self.assertEqual(world.fx.origin_ref("feat/x"), world.fx.base_sha)
        for name, change, check in (("head", move, "push_conflict"), ("base", drop_base, "base_missing")):
            with self.subTest(name, during="the push"), _world() as world:
                def push(effect: Callable[[], Any], world: _World = world, change: Any = change) -> Any:
                    done = effect()
                    change(world)
                    return done

                world.on["push"] = push
                res = world.publish()
                self.assertEqual((res["check"], res["pushed"], res["refused"], world.sent), (check, True, False, (1, 0)))

    def test_a_new_commit_after_a_settled_publication_is_a_new_request(self) -> None:
        with _world() as world:
            self.assertRecovered(world, world.publish())
            world.prs[0]["state"] = "MERGED"
            _git(world.fx.local, "checkout", "-q", "feat/x")
            moved = _commit(world.fx.local, {"y.txt": "y\n"}, "more")
            world.fx.verify(sha=moved)

            def create(effect: Callable[[], Any]) -> Any:
                done = effect()
                world.prs[-1]["headRefOid"] = moved
                return done

            world.on["create"] = create
            res = world.publish(expected_head_sha=moved)
            self.assertEqual((res["published"], res["change_id"], world.sent), (True, 43, (2, 2)), res)
            self.assertEqual(sorted(world.receipts()), [42, 43])


class TestRecords(unittest.TestCase):
    def test_evidence_names_no_path_text_or_credential(self) -> None:
        with _world() as world:
            world.publish(title="Secret title", body="Secret body")
            for row in _trail_rows("publish_intent") + _trail_rows("publish_change"):
                self.assertNotRegex(json.dumps(row["evidence"]["direct_publish"]), "Secret|" + str(world.fx.origin))

    def test_what_a_request_is_compared_by(self) -> None:
        from factonio.repos.publish_attempt import request_terms

        base: dict[str, Any] = {
            "host": None, "repo": "acme/sample", "branch": "feat/x", "destination": "https://u:one@github.com/acme/sample.git",
            "remote": "origin", "base": "main", "head_sha": "a" * 40, "title": "T", "body": "B", "draft": False,
            "workstream": "w"}
        same = request_terms(**base)
        for change in ({"host": "GitHub.com"}, {"repo": "Acme/Sample"}, {"workstream": " w "},
                       {"destination": "https://u:two@github.com/acme/sample.git"}):
            self.assertEqual(request_terms(**{**base, **change}), same, change)
        for change in ({"host": "ghe.example"}, {"branch": "Feat/x"}, {"repo": "acme/other"}):
            self.assertNotEqual(request_terms(**{**base, **change}).target, same.target, change)
        for change in ({"destination": "/srv/x.git"}, {"remote": "up"}, {"base": "Main"}, {"head_sha": "b" * 40},
                       {"title": "t"}, {"body": "B\n"}, {"draft": True}, {"workstream": None}):
            other = request_terms(**{**base, **change})
            self.assertEqual(other.target, same.target)
            self.assertNotEqual(other.request, same.request, change)

    def test_records_that_do_not_follow_each_other_are_unclear(self) -> None:
        from factonio.repos import publish_attempt as core

        terms = core.Terms("t", "d", "r", "h")
        known: dict[str, Any] = {**terms._asdict(), "attempt_id": "a", "receipt_id": "p", "sent": []}

        def read(*steps: Any) -> core.History:
            return core.read_history([
                {"decision": "publish_intent" if s.get("step") in ("push", "create", "created") else "publish_change",
                 "repo_slug": "a-b", "result": "published" if s.get("step") == "confirmed" else "x",
                 "evidence": {"direct_publish": {**known, **s}}} for s in steps], terms,
                {"slug": "a-b", "repo": "a/b", "branch": "b", "base_branch": "m", "head_sha": "h"})

        asked, named = {"step": "create"}, {"step": "created", "change_id": 1}
        for steps in ([named], [asked, asked], [asked, {**named, "change_id": True}], [asked, {**named, "change_id": 0}],
                      [asked, named, {**named, "change_id": 2}], [asked, named, {"step": "not_opened"}],
                      [asked, {"step": "not_opened"}, named], [asked, {"step": "odd", "change_id": 1}],
                      [{**asked, "receipt_id": None}], [{**asked, "target": ""}], [{"step": None}],
                      [{"step": "unsettled", "sent": ["create"]}], [{"step": "pushed", "sent": ["push"]}],
                      [asked, {"step": "unsettled", "sent": "create"}], [asked, {"step": "unsettled", "sent": None}]):
            with self.subTest(steps=steps):
                self.assertEqual(core.resume(read(*steps), terms), core.UNCLEAR)
        self.assertIsNone(core.resume(read({**asked, "target": "another branch"}), terms))
        self.assertIsNone(core.resume(read(asked, {"step": "not_opened"}), terms))
        self.assertEqual(core.resume(read(asked, {"step": "unsettled"}), terms), core.PENDING)
        settled = core.resume(read(asked, named, {"step": "confirmed", "change_id": 1}), terms)
        assert isinstance(settled, core.Creation)
        self.assertEqual((settled.change_id, settled.state), (1, "confirmed"))


if __name__ == "__main__":
    unittest.main()
