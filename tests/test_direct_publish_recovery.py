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
from tests._repo_fixtures import (
    PublishFixture, _cli, _commit, _git, _git_env, _sent_body, _trail_rows, seed_local_verification,
)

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
                           headRefOid=self.fx.origin_ref(value["--head"]), title=value["--title"], isDraft="--draft" in args)
            return subprocess.CompletedProcess(args, 0, pr["url"] + "\n", "")

        return self.on["create"](effect) if "create" in self.on else effect()

    def _read(self, args: list[str]) -> Any:
        self.assert_reads_only(args)
        if args[1] == "list":
            head, state = args[args.index("--head") + 1], args[args.index("--state") + 1]
            fields = args[args.index("--json") + 1].split(",")
            rows = [{key: p[key] for key in fields if key in p} for p in self.prs
                    if p["headRefName"] == head and (state == "all" or p["state"] == state.upper())]
            return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
        found = [p for p in self.prs if str(p["number"]) == args[2]]
        return subprocess.CompletedProcess(args, 0 if found else 1, json.dumps(found[0]) if found else "", "not found")

    @staticmethod
    def assert_reads_only(args: list[str]) -> None:
        assert args[:2] in (["pr", "list"], ["pr", "view"]), f"unexpected write {args}"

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
    def test_a_creation_that_its_marker_does_not_prove_stays_pending_whatever_shows_up(self) -> None:
        """Nothing opened yet, or an answer that names something else than what the marker shows."""
        silent: dict[str, Callable[[Callable[[], Any]], Any]] = {
            "not visible yet": lambda _: _raise(LOST), "killed": lambda _: _raise(_Killed()), "server error": lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 502"),
            "unknown failure": lambda _: subprocess.CompletedProcess([], 1, "", "pull request already exists"),
            "an unreadable address": lambda e: subprocess.CompletedProcess([], 0, str(e()), ""),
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
            refused = "Kept origin/feat/x. GitHub denied permission to open a pull request on acme/sample."
            for decision, slug, result, evidence in (
                    ("publish_intent", "acme-sample", "started", fork), ("publish_change", "acme-sample", "error", fork),
                    ("publish_change", "acme-sample", "error", old), ("publish_change", "acme-sample", "refused", {}),
                    ("publish_intent", "acme-other", "started", {})):
                trail.log_decision(decision, workstream="t-pub", repo_slug=slug, result=result,
                                   evidence={**evidence, "remote": "origin"}, why=refused)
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


    def test_an_older_creation_that_may_have_arrived_is_not_requested_again(self) -> None:
        from factonio import trail
        from factonio.repos.publish_rules import CREATE_CAUSES, NOT_OPENED, create_failed_error

        def old(world: _World, why: Optional[str]) -> None:
            trail.log_decision("publish_change", workstream="t-pub", repo_slug="acme-sample", result="error", why=why, evidence={
                "repo": "acme/sample", "branch": "feat/x", "base_branch": "main", "head_sha": world.fx.sha, "remote": "origin",
                "gate": {"check": "create_failed", "pushed": True, "created": False, "published": False}})

        def said(code: str) -> str:
            return create_failed_error((code, 422), github=True, repo="acme/sample", base="main", remote="origin", branch="feat/x")

        with _world() as world:
            for code in sorted(NOT_OPENED):
                old(world, said(code))
            self.assertRecovered(world, world.publish())
        for why in (*(said(code) for code in sorted(set(CREATE_CAUSES) - NOT_OPENED)), None, "gh pr create failed: denied",
                    said("denied") + " " + said("timeout")):
            with self.subTest(why=why), _world() as world:
                old(world, why)
                self.assertStopped(world, "change_unconfirmed", sent=(0, 0))
                world.open()
                self.assertStopped(world, "change_unconfirmed", sent=(0, 0))


class TestAttribution(_Case):
    """The creation took effect, its answer never arrived, and only the marker it carried can tell which one it is."""

    def _lost(self, world: _World, answer: Any = None, **terms: Any) -> dict[str, Any]:
        world.on["create"] = answer or _then(LOST)
        with contextlib.suppress(_Killed):
            self.assertFalse(world.publish(**terms)["published"])
        world.on.clear()
        self.assertEqual((world.sent, world.receipts(), len(world.prs)), ((1, 1), [], 1))
        return world.prs[0]

    def assertConfirmedOnce(self, world: _World, **terms: Any) -> None:
        earlier, live = _trail_rows("publish_change"), json.dumps(world.prs)
        res = world.publish(**terms)
        self.assertRecovered(world, res)
        self.assertEqual((res["pushed"], res["created"]), (False, False), "it wrote nothing itself")
        newest, *rest = _trail_rows("publish_change")
        self.assertEqual((rest, newest["evidence"]["direct_publish"]["recovered"]), (earlier, True))
        self.assertRecovered(world, world.publish(**terms))
        self.assertEqual((_trail_rows("publish_change"), json.dumps(world.prs)), ([newest, *rest], live))

    def test_a_lost_answer_is_recovered_by_the_marker_once(self) -> None:
        answers: dict[str, Any] = {
            "timeout": _then(LOST), "killed": _then(_Killed()),
            "server error": lambda e: (e(), subprocess.CompletedProcess([], 1, "", "HTTP 502"))[1],
            "unknown failure": lambda e: (e(), subprocess.CompletedProcess([], 1, "", "odd"))[1],
            "empty answer": lambda e: (e(), subprocess.CompletedProcess([], 0, "\n", ""))[1],
            "an answer outside the output": lambda e: subprocess.CompletedProcess([], 0, "", str(e()))}
        for name, answer in answers.items():
            with self.subTest(name), _world() as world:
                self._lost(world, answer)
                self.assertConfirmedOnce(world)

    def test_drafts_delays_and_later_edits_are_recovered_too(self) -> None:
        with self.subTest("draft"), _world() as world:
            self._lost(world, draft=True)
            self.assertConfirmedOnce(world, draft=True)
        with self.subTest("delayed"), _world() as world:
            pr = self._lost(world)
            world.prs.clear()
            for _ in range(2):
                self.assertStopped(world, "change_unconfirmed", sent=(1, 1))
            world.prs.append(pr)
            self.assertConfirmedOnce(world)
        copied = "Why\n\n<!-- factonio-publish: " + "0" * 32 + " -->"  # the text of an earlier pull request, reused
        edits: dict[str, tuple[str, Callable[[str], str]]] = {
            "bot footer": ("Why", lambda b: b + "\n\n<!-- bot:footer -->\n---\n<a href='https://x.example'>x</a>\n"),
            "bot header": ("Why", lambda b: "> summary\n\n" + b), "prose": ("Why", lambda b: b.replace("Why", "Because")),
            "prose removed": ("Why", lambda b: b.removesuffix("\n\nWhy")), "line ends": ("Why", lambda b: b.replace("\n", "\r\n")),
            "a marker in the text": (copied, lambda b: b), "the text's marker removed": (copied, lambda b: b.replace(copied, ""))}
        for name, (body, edit) in edits.items():
            with self.subTest(name), _world() as world:
                pr = self._lost(world, body=body)
                pr.update(title="Edited on GitHub", body=edit(pr["body"]))
                self.assertConfirmedOnce(world, body=body)

    def test_the_whole_description_is_a_link_recorded_before_a_blank_line_and_the_text(self) -> None:
        for from_file, body in ((False, "Why"), (False, ""), (True, "# Ünï\r\n\n<!-- kept -->  \n"), (True, "no line end"),
                                (True, "```\nopen fence"), (False, "Why\n\n~~~~ text\nopen fence\n"), (True, "<!-- factonio-publish: caller -->\n")):
            with self.subTest(body=body, from_file=from_file), _world() as world:
                (world.fx.local / "body.md").write_bytes(body.encode("utf-8"))
                terms = {"body": None, "body_file": "body.md"} if from_file else {"body": body}
                recorded: list[str] = []

                def create(effect: Callable[[], Any], body: str = body, recorded: list[str] = recorded) -> Any:
                    recorded.append(_sent_body(body))  # already in the Trail when the request leaves
                    effect()
                    raise LOST

                self._lost(world, create, **terms)
                self.assertEqual(world.creates, [{"title": "Add x", "body": recorded[0]}])
                # On the first line, where nothing in the text can turn the comment into visible code.
                self.assertRegex(recorded[0], r"\A<!-- factonio-publish: [0-9a-f]{32} -->\n\n")
                self.assertEqual(recorded[0].split("\n\n", 1)[1], body)
                self.assertConfirmedOnce(world, **terms)

    def test_every_request_has_a_link_of_its_own(self) -> None:
        with _world() as world:
            world.on["create"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 403: denied")
            world.publish()
            world.on.clear()
            world.publish()
            self.assertEqual(len({create["body"] for create in world.creates}), 2)

    def test_evidence_that_does_not_prove_the_pull_request_stops(self) -> None:
        with _world() as world:
            right = dict(self._lost(world))
            sent, marker = right["body"], right["body"].removesuffix("\n\nWhy")
            other = {**right, "number": 43, "url": f"{URL}43"}
            fork = {**other, "isCrossRepository": True, "headRepository": {"name": "sample", "nameWithOwner": "evil/sample"},
                    "headRepositoryOwner": {"login": "evil"}}
            changed = marker[:-5] + ("0" if marker[-5] != "0" else "1") + marker[-4:]
            unproven: dict[str, list[dict[str, Any]]] = {
                "missing": [{**right, "body": "Why"}], "changed": [{**right, "body": f"Why\n\n{changed}"}],
                "upper case": [{**right, "body": sent.replace(marker, marker.upper())}],
                "cut": [{**right, "body": sent.replace(" -->", "")}], "twice": [{**right, "body": f"{sent}\n\n{marker}"}],
                "twice, once cut": [{**right, "body": f"{sent}\n\n{marker[:-4]}"}],
                "beside another": [{**right, "body": f"{sent}\n\n{changed}"}],
                "copied": [right, {**other, "body": f"Mine\n\n{marker}"}],
                "copied to another base": [right, {**other, "baseRefName": "release"}], "copied to a fork": [right, fork],
                "only on a fork": [fork],
                "a lookalike beside it": [right, {**other, "body": "Why"}], "only a lookalike": [{**other, "body": "Why"}],
                "an earlier closed one": [{**other, "state": "CLOSED", "body": ""}, right],
                "an earlier merged one to another base": [{**other, "state": "MERGED", "baseRefName": "release", "body": ""}, right],
                "closed, its text gone and copied": [{**right, "state": "CLOSED", "body": ""}, {**other, "body": sent}],
                "copied, both on other bases": [{**right, "baseRefName": "a"}, {**other, "baseRefName": "b"}]}
            wrong: dict[str, dict[str, Any]] = {
                "closed": {"state": "CLOSED"}, "merged": {"state": "MERGED"}, "other base": {"baseRefName": "release"},
                "other commit": {"headRefOid": "0" * 40}, "draft": {"isDraft": True}, "no address": {"url": None},
                "other host": {"url": right["url"].replace("github.com", "ghe.example")},
                "other repository": {"url": right["url"].replace("acme", "evil")},
                "other source": {"headRepository": {"name": "sample", "nameWithOwner": "evil/sample"}}}
            unread: dict[str, list[dict[str, Any]]] = {
                "no description": [{k: v for k, v in right.items() if k != "body"}], "null description": [{**right, "body": None}],
                "no description elsewhere": [right, {**fork, "body": None}], "unknown state": [{**right, "state": "?"}],
                "too many": [right, *({**fork, "number": n, "body": ""} for n in range(100, 1100))]}
            for check, cases in (("change_unconfirmed", unproven), ("change_check_failed", unread),
                                 ("readback_mismatch", {name: [{**right, **fields}] for name, fields in wrong.items()})):
                for name, prs in cases.items():
                    with self.subTest(name):
                        world.prs[:] = [dict(pr) for pr in prs]
                        self.assertStopped(world, check, sent=(1, 1))
            world.prs[:] = [right]
            self.assertConfirmedOnce(world)

    def test_a_listing_that_shows_one_number_twice_proves_nothing(self) -> None:
        """The second row would drop out as somebody else's, but both cannot be true of one pull request."""
        from factonio import repos

        with _world() as world:
            right = dict(self._lost(world))

            def listed(*rows: dict[str, Any]) -> Any:
                return lambda _: subprocess.CompletedProcess([], 0, json.dumps(rows), "")

            sources: tuple[dict[str, Any], ...] = ({"isCrossRepository": True}, {"headRefName": "feat/y"})
            others = [{**right, "body": "Unrelated", **source, **also} for source in sources
                      for also in ({}, {"state": "CLOSED"}, {"baseRefName": "release"})]
            with mock.patch.object(repos, "_branch_housekeeping") as cleanup:
                for other in (*others, right):
                    for rows in ((right, other), (other, right)):
                        with self.subTest(rows=rows):
                            world.on["list"] = listed(*rows)
                            self.assertFalse(self.assertStopped(world, "change_check_failed", sent=(1, 1))["refused"])
                cleanup.assert_not_called()
            world.on["list"] = listed({**others[0], "number": 43}, right)  # a fork's own pull request contradicts nothing
            self.assertConfirmedOnce(world)

    def test_reads_that_fail_or_disagree_stop(self) -> None:
        with _world() as world:
            right = dict(self._lost(world))

            def answers(text: str, code: int = 0) -> Any:
                return lambda _: subprocess.CompletedProcess([], code, text, "")

            for step, check, answer in (
                    ("list", "change_check_failed", answers("[]", 1)), ("list", "change_check_failed", answers("[{")),
                    ("list", "change_check_failed", lambda _: _raise(LOST)), ("view", "readback_failed", answers("", 1)),
                    ("view", "readback_failed", lambda _: _raise(LOST)),
                    ("view", "readback_mismatch", answers(json.dumps({**right, "number": 43}))),
                    ("view", "readback_mismatch", answers(json.dumps({**right, "state": "CLOSED"}))),
                    ("view", "readback_mismatch", answers(json.dumps({**right, "body": "Why"}))),
                    ("view", "readback_mismatch", answers(json.dumps({k: v for k, v in right.items() if k != "body"})))):
                with self.subTest(step=step, check=check):
                    world.on = {step: answer}
                    self.assertStopped(world, check, sent=(1, 1))
            world.on.clear()
            self.assertConfirmedOnce(world)

    def test_only_the_same_request_to_the_same_target_is_confirmed(self) -> None:
        with _world() as world:
            self._lost(world)
            for changed in ({"title": "Other"}, {"body": "Why "}, {"body": world.creates[0]["body"]}, {"draft": True}):
                with self.subTest(changed=changed):
                    self.assertStopped(world, "change_unconfirmed", sent=(1, 1), **changed)
            moved = world.fx.origin.with_name("moved.git")
            _git(world.fx.local, "clone", "-q", "--bare", str(world.fx.origin), str(moved))
            _git(world.fx.local, "remote", "set-url", "origin", str(moved))
            self.assertStopped(world, "change_unconfirmed", sent=(1, 1))
            _git(world.fx.local, "remote", "set-url", "origin", str(world.fx.origin))
            self.assertConfirmedOnce(world)

    def test_a_recovery_that_cannot_be_recorded_is_no_publication(self) -> None:
        with _world() as world:
            self._lost(world)
            world.row = _failing(("publish_change", "published"))
            res = self.assertStopped(world, "unrecorded", sent=(1, 1))
            self.assertIn(f"{URL}42", res["error"])
            world.row = _failing()
            self.assertConfirmedOnce(world)


class TestResumption(_Case):
    def test_a_step_that_was_announced_but_never_sent_is_made_once(self) -> None:
        """The Trail stored the intent and failed to say so, so the call stopped before the write and recorded that."""
        from factonio import trail

        for step, sent in (("push", (0, 0)), ("create", (1, 0))):
            for outcome_kept in (True, False):
                with self.subTest(step, outcome_kept=outcome_kept), _world() as world:
                    append = trail.log_decision

                    def lost_ack(decision: str, step: str = step, kept: bool = outcome_kept, append: Any = append, **kw: Any) -> Any:
                        if decision == "publish_change" and not kept:
                            raise OSError("disk I/O error")
                        row = append(decision, **kw)
                        return _raise(OSError("disk I/O error")) if kw["evidence"]["direct_publish"]["step"] == step else row

                    with mock.patch.object(trail, "log_decision", lost_ack):
                        self.assertEqual((world.publish()["check"], world.sent), ("unrecorded", sent))
                    self.assertEqual(_stages()[-1], step)
                    if outcome_kept:
                        world.open(77)
                        self.assertStopped(world, "change_conflict", sent=sent)
                        world.prs.clear()
                        self.assertRecovered(world, world.publish())
                    else:  # nothing durable tells this from a call that died after the write
                        self.assertStopped(world, f"{step}_unconfirmed".replace("create", "change"), sent=sent)

    def test_a_push_announced_but_never_sent_leaves_the_push_before_it_in_force(self) -> None:
        from factonio.repos import publish_attempt as core

        terms = core.Terms("t", "d", "r", "h")
        known = {**terms._asdict(), "receipt_id": None}
        rows = [{"decision": "publish_change" if step in ("pushed", "unsettled") else "publish_intent", "repo_slug": "a-b", "result": "x",
                 "evidence": {"direct_publish": {**known, "attempt_id": attempt, "step": step, "sent": sent}}}
                for attempt, step, sent in (("a", "push", []), ("a", "pushed", ["push"]), ("b", "push", []), ("b", "unsettled", []))]
        push = core.read_history(rows, terms, {"slug": "a-b", "repo": "a/b", "branch": "b", "base_branch": "m", "head_sha": "h"}).push
        assert push is not None
        self.assertEqual((push.attempt_id, push.state), ("a", core.PUSHED))

    def test_a_push_that_never_reached_a_server_is_sent_again(self) -> None:
        lookup = "fatal: unable to access 'https://github.com/acme/sample.git/': Could not resolve host: github.com"
        for said, recovers in ((lookup, True), ("error: failed to push some refs to 'origin'", False)):
            with self.subTest(said), _world() as world:
                world.on["push"] = lambda _, said=said: subprocess.CompletedProcess([], 128, "", said + "\n")
                self.assertEqual(world.publish()["check"], "push_failed")
                world.on.clear()
                if recovers:
                    self.assertRecovered(world, world.publish(), sent=(2, 1))
                else:
                    self.assertStopped(world, "push_unconfirmed", sent=(1, 0))

    def test_only_a_failed_name_lookup_alone_proves_that_nothing_was_pushed(self) -> None:
        from factonio.repos.publish_rules import push_never_sent

        https = "fatal: unable to access 'https://github.com/a/b.git/': Could not resolve host: github.com"
        ssh = ("ssh: Could not resolve hostname github.com: Name or service not known\r\nfatal: Could not read from remote "
               "repository.\n\nPlease make sure you have the correct access rights\nand the repository exists.\n")
        for text in (https, f"\n{https}\n", https.replace("host:", "proxy:"), f"{https} (Could not contact DNS servers)", ssh):
            self.assertTrue(push_never_sent(128, text), text)
            self.assertFalse(push_never_sent(1, text), text)
            self.assertFalse(push_never_sent(-9, text), text)
        for text in ("", "Could not resolve host: github.com", f"remote: {https}", f"{https}\nerror: failed to push some refs to 'x'",
                     f"remote: ok\n{https}", "error: RPC failed; curl 6 Could not resolve host: github.com", ssh.split("\r\n")[0],
                     f"To origin\n{ssh}", https.replace("Could not resolve host: github.com", "Connection timed out"),
                     https.replace("Could not resolve host: github.com", "Failed to connect to github.com port 443")):
            self.assertFalse(push_never_sent(128, text), text)

    def test_a_refused_draft_can_be_requested_as_an_ordinary_pull_request(self) -> None:
        said = "Draft pull requests are not supported in this repository. (createPullRequest)"
        for text, recovers in ((said, True), (f"{said}\nPost: unexpected EOF", False)):
            with self.subTest(text), _world() as world:
                world.on["create"] = lambda _, text=text: subprocess.CompletedProcess([], 1, "", text)
                self.assertEqual(world.publish(draft=True)["check"], "create_failed")
                world.on.clear()
                if recovers:
                    self.assertRecovered(world, world.publish(), sent=(1, 2))
                else:
                    self.assertStopped(world, "change_unconfirmed", sent=(1, 1))

    def test_only_the_exact_refusal_of_the_terms_proves_that_none_was_opened(self) -> None:
        from factonio.repos.publish_attempt import creation_cause
        from factonio.repos.publish_rules import NOT_OPENED, failed_cause

        draft, prefix = "Draft pull requests are not supported in this repository. (createPullRequest)", "pull request create failed: GraphQL: "
        for text, code in ((draft, "no_drafts"), (f"{prefix}{draft}\n", "no_drafts"),
                           (f"{prefix}Body is too long (maximum is 65536 characters) (createPullRequest)", "too_long"),
                           (f"{prefix}Title is too long (maximum is 256 characters) (createPullRequest)", "too_long")):
            self.assertEqual(creation_cause(1, "", text), (code, None))
            self.assertEqual(failed_cause(1, text), ("unknown", 1), "the other routes read it as before")
            for returncode, stdout in ((1, f"{URL}42"), (2, ""), (-15, "")):
                self.assertNotIn(creation_cause(returncode, stdout, text)[0], NOT_OPENED)
        for text in (draft.replace("Request)", "Request.pullRequest)"), draft.replace(" (createPullRequest)", ""), f"warning: {draft}",
                     f"{draft}\n{draft}", f"{prefix}Something went wrong, {draft}", "Draft pull requests failed (createPullRequest)"):
            self.assertNotIn(creation_cause(1, "", text)[0], NOT_OPENED, text)
        self.assertEqual(creation_cause(1, "", "HTTP 403: denied"), ("denied", 403))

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
                self.assertEqual(world.creates, [{"title": "Add x", "body": _sent_body(body)}])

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
        released = {**own, "baseRefName": "release/1.x"}
        listings: dict[str, tuple[str, str, int]] = {
            "failed": ("change_check_failed", "[]", 1), "not JSON": ("change_check_failed", "[", 0),
            "no list": ("change_check_failed", "{}", 0), "partial row": ("change_check_failed", '[{"number": 7}]', 0),
            **{f"{key}={value!r}": ("change_check_failed", json.dumps([{**own, key: value}]), 0) for key, value in (
                ("state", "UNKNOWN"), ("state", "open"), ("state", None), ("baseRefName", " "), ("baseRefName", "main "),
                ("baseRefName", "\t"), ("baseRefName", None), ("headRefName", " "), ("headRefName", ""),
                ("baseRefName", "main~1"), ("baseRefName", "a..b"), ("baseRefName", "HEAD"), ("headRefName", "feat//x"),
                ("headRefName", "feat/x^"), ("headRefName", "@{-1}"), ("baseRefName", "x.lock"),
                ("isCrossRepository", None), ("isCrossRepository", "false"), ("number", 0), ("number", True))},
            "a conflict after a bad row": ("change_check_failed", json.dumps([{**own, "state": "UNKNOWN"}, {**own, "number": 2}]), 0),
            "too many names": ("change_check_failed", json.dumps([{**own, "number": n, "baseRefName": f"b{n}"} for n in range(1, 22)]), 0),
            "too many": ("change_check_failed", json.dumps(many), 0),
            **{f"one number, two pull requests: {rows}": ("change_check_failed", json.dumps(rows), 0) for rows in (
                [released, many[0]], [many[0], released], [released, {**released, "headRefName": "feat/y"}], [released, released])},
            "one of somebody": ("change_conflict", json.dumps([own]), 0)}
        with _world() as world:
            world.on["create"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 403: denied")
            world.publish()
            for name, (check, out, code) in listings.items():
                with self.subTest(name):
                    world.on["list"] = lambda _, out=out, code=code: subprocess.CompletedProcess([], code, out, "")
                    res = self.assertStopped(world, check, sent=(1, 1))
                    self.assertEqual(res["refused"], check == "change_conflict")
            world.on.clear()
            self.assertRecovered(world, world.publish(), sent=(1, 2))
        absent = {"none": [], "all of forks": many[:1000], "another base": [released], "another base and a fork": [released, many[1]],
                  "closed": [{**own, "state": "CLOSED"}]}
        for name, rows in absent.items():
            with self.subTest(name), _world() as world:
                world.on["create"] = lambda _: subprocess.CompletedProcess([], 1, "", "HTTP 403: denied")
                world.publish()
                world.on = {"list": lambda _, rows=rows: subprocess.CompletedProcess([], 0, json.dumps(rows), "")}
                self.assertRecovered(world, world.publish(), sent=(1, 2))

    def test_a_push_is_only_repeated_when_no_pull_request_is_in_its_way(self) -> None:
        """Somebody else put an earlier commit on the branch and opened #77 from it: a refusal after the push is too late."""
        refused = {"hook": ("push", 1, "! [remote rejected] feat/x (hook declined)"), "branch gone": ("create", 1, "HTTP 403: denied"),
                   "no name lookup": ("push", 128, "fatal: unable to access 'https://github.com/a/b.git/': Could not resolve host: github.com")}
        for name, (step, code, said) in refused.items():
            with _world() as world:
                _git(world.fx.local, "checkout", "-q", "feat/x")
                tip = _commit(world.fx.local, {"y.txt": "y\n"}, "more")
                world.fx.verify(sha=tip)
                world.on[step] = lambda _, code=code, said=said: subprocess.CompletedProcess([], code, "", said)
                self.assertEqual(world.publish(expected_head_sha=tip)["check"], f"{step}_failed")
                there = None if step == "create" else world.fx.sha
                _git(world.fx.origin, "update-ref", "-d", "refs/heads/feat/x")
                if there:
                    _git(world.fx.local, "push", "-q", "origin", f"{there}:refs/heads/feat/x")
                sent, theirs = world.sent, world.open(77)
                fork = {**theirs, "isCrossRepository": True}
                for check, rows, status in (("change_conflict", [theirs], 0), ("change_conflict", [{**theirs, "baseRefName": "release"}], 0),
                                            ("change_check_failed", [], 1),
                                            ("change_check_failed", [{**theirs, "baseRefName": "release"}, fork], 0)):
                    with self.subTest(name, check=check, rows=rows):
                        world.on = {"list": lambda _, rows=rows, status=status: subprocess.CompletedProcess(
                            [], status, json.dumps(rows), "")}
                        res = self.assertStopped(world, check, sent=sent, expected_head_sha=tip)
                        self.assertEqual((res["pushed"], res["refused"], world.fx.origin_ref("feat/x")),
                                         (False, check == "change_conflict", there))
                with self.subTest(name, rows="only a fork's own"):
                    world.on.clear()
                    theirs.update(fork)
                    res = world.publish(expected_head_sha=tip)
                    self.assertEqual((res["published"], res["pushed"], res["head_sha"], world.sent), (True, True, tip, (2, sent[1] + 1)), res)
                    self.assertEqual((world.fx.origin_ref("feat/x"), world.prs[-1]["headRefOid"], world.receipts()), (tip, tip, [res["change_id"]]))

    def test_a_pull_request_opened_during_a_repeated_push_stops_the_creation(self) -> None:
        with _world() as world:
            world.on["push"] = lambda _: subprocess.CompletedProcess([], 1, "", "! [remote rejected] feat/x (hook declined)")
            world.publish()
            world.on["push"] = lambda effect: (effect(), world.open(77))[0]
            self.assertTrue(self.assertStopped(world, "change_conflict", sent=(2, 0))["pushed"])

    def test_the_earlier_attempt_is_no_permission(self) -> None:
        from factonio.orchestrator.pause_actions import pause_workstream

        def rejected(world: _World) -> None:
            seed_local_verification("acme/sample", "feat/x", world.fx.sha, verdict="reject")

        spent = {"publish_policy": "ask", "approved_head_sha": None}
        for name, change, terms, check in (
                ("verification", rejected, {}, "local_verification"), ("approval", lambda _: None, spent, "publish_policy"),
                ("pause", lambda _: pause_workstream("t-pub"), {}, "workstream_paused")):
            for step in ("push", "create", "view"):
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
        self.assertEqual(core.resume(read(asked, {"step": "unsettled", "sent": ["create"]}), terms), core.PENDING)
        self.assertIsNone(core.resume(read(asked, {"step": "unsettled"}), terms), "it was announced and never sent")
        linked = {**asked, "link": "a" * 32}
        again = {**linked, "attempt_id": "b"}
        self.assertEqual(core.resume(read(linked), terms), core.Creation("a", "r", "p", "a" * 32))
        for steps, stop in (([linked, {**again, "link": "b" * 32}], core.PENDING), ([linked, again], core.UNCLEAR),
                            ([{**linked, "request": "other"}], core.PENDING), ([{**asked, "link": "A" * 32}], core.UNCLEAR),
                            ([{**asked, "link": 7}], core.UNCLEAR), ([{**asked, "link": "a" * 31}], core.UNCLEAR),
                            ([linked, {"step": "misnamed", "sent": ["create"]}], core.PENDING),
                            ([linked, {"step": "unsettled"}, named], core.UNCLEAR)):
            with self.subTest(steps=steps):
                self.assertEqual(core.resume(read(*steps), terms), stop)
        settled = core.resume(read(asked, named, {"step": "confirmed", "change_id": 1}), terms)
        assert isinstance(settled, core.Creation)
        self.assertEqual((settled.change_id, settled.state), (1, "confirmed"))


if __name__ == "__main__":
    unittest.main()
