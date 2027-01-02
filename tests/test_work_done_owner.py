"""`POST /v2/work/done` for an admitted owner, over the real router and disposable stores: one confirmation closes exactly what
was reviewed, says what became of each name, and never closes twice or closes again what new work reopened. A worker's
refusal and the review itself: `tests.test_work_done_review`. Skipped in a Kanban worker; CI (``FACTONIO_REQUIRE_OWNER_CLI_TESTS=1``)
fails instead."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests.test_v2_workstreams import API, _client
from tests._repo_fixtures import seed_plan
from tests.test_work_active import DAG, ONE, REPO, _build, _forge, _insert, _merge, _start, _store
from tests.test_work_done_review import _other_notes, rows_read

from factonio import trail  # isort: skip
from factonio.config import config  # isort: skip
from factonio.orchestrator import workstream_done  # isort: skip
from factonio.projections import memo, work_done  # isort: skip

IN_WORKER = config.in_worker_context  # the real check: `_store` answers it for an owner
REVIEW, DONE = f"{API}/v2/work/done-review", f"{API}/v2/work/done"
NAMES = ("fin-a", "fin-b", "fin-c")
STILL = "It is still finished: review it again."


def _finish(home: Path, name: str, number: int, **row: Any) -> None:
    """A Workstream with one merged Unit and nothing left."""
    _start(name)
    _insert(home, name, [_build(f"t_{name}", number, **row)])
    _merge(name, number)


def _trail_db(home: Path) -> Path:
    return home / "plugin-data" / "factonio" / "ledger.db"


def _dump(home: Path) -> tuple[list[str], ...]:
    """Every row of both stores."""
    out = []
    for path in (home / "kanban.db", _trail_db(home)):
        with contextlib.closing(sqlite3.connect(path)) as conn:
            out.append(list(conn.iterdump()))
    return tuple(out)


def _bytes(home: Path) -> dict[str, bytes]:
    """Both stores byte for byte, with whatever SQLite keeps beside them (``-wal``, ``-shm``, ``-journal``)."""
    return {str(p): p.read_bytes() for db in (home / "kanban.db", _trail_db(home)) for p in sorted(db.parent.glob(f"{db.name}*")) if p.is_file()}


def _closures(home: Path) -> Counter[str]:
    """The Done decisions by Workstream."""
    from factonio import ledger
    return Counter(event.stream for event in ledger.commands(["done"]))


def _api() -> Any:
    """`dashboard/plugin_api.py` as loaded."""
    return _client()[0]


def _card(home: Path, workstream: str, **row: Any) -> None:
    """One more Card, and the next read finds it, as after the event Hermes records with it."""
    _insert(home, workstream, [{**_build("t_new", None), **row}])
    memo.clear()


DESIGN = {"title": "[design] Flow", "skill": "factonio:design", "offset": 5}
DEFINE = {"title": "[define] More", "skill": "factonio:define"}


class Owner(unittest.TestCase):
    client: Any

    def setUp(self) -> None:
        if IN_WORKER():
            if os.environ.get("FACTONIO_REQUIRE_OWNER_CLI_TESTS") == "1":
                self.fail("FACTONIO_REQUIRE_OWNER_CLI_TESTS=1 requires running outside Kanban worker context")
            self.skipTest("an owner confirms outside Kanban worker context (enforced in CI)")

    @contextlib.contextmanager
    def store(self, *names: str) -> Iterator[Path]:
        """`_store` (``ws-fin`` is finished) and ``names``, finished too."""
        with _store() as home:
            for i, name in enumerate(names or NAMES):
                _finish(home, name, 900 + i)
            memo.clear()
            self.client = _client()[1]
            yield home

    def review(self, **params: str) -> dict[str, Any]:
        res = self.client.get(REVIEW, params=params)
        self.assertEqual(res.status_code, 200, res.text)
        return dict(res.json())

    def post(self, body: Any) -> Any:
        return self.client.post(DONE, json=body)

    def confirm(self, review: dict[str, Any]) -> dict[str, Any]:
        res = self.post({"review": review["review"], "entries": review["entries"], "confirmed": True})
        self.assertEqual(res.status_code, 200, res.text)
        body = dict(res.json())
        self.assertEqual([(r["workstream"], r["title"]) for r in body["results"]], [(e["workstream"], e["title"]) for e in review["entries"]])
        return body

    def outcomes(self, body: dict[str, Any]) -> dict[str, tuple[str, Optional[str]]]:
        return {r["workstream"]: (r["outcome"], r["reason"]) for r in body["results"]}


class TestConfirm(Owner):
    def test_each_reviewed_name_gets_its_own_human_decision_and_leaves_active(self) -> None:
        with self.store() as home:
            review = self.review()
            self.assertEqual(set(self.outcomes(self.confirm(review)).values()), {("done", None)})
            self.assertEqual(_closures(home), Counter({"ws-done": 1, "ws-fin": 1, **dict.fromkeys(NAMES, 1)}))
            for name in NAMES:
                from factonio import ledger
                [row] = ledger.commands(["done"], [name])
                self.assertEqual((row.actor, row.type, row.data["kind"], row.data["repo"], row.data["card_ids"]),
                                 ("owner", "decision.made", "done", "acme/api", [f"t_{name}"]))
            active = self.client.get(f"{API}/v2/work/active").json()
            self.assertEqual([g["count"] for g in active["groups"] if g["kind"] == "finished"], [0])
            done = self.client.get(f"{API}/v2/work/all", params={"status": "done"}).json()
            self.assertEqual(done["total_count"], 5)
            self.assertEqual(self.client.get(f"{API}/v2/workstreams/fin-a").json()["status"], "done")

    def test_a_newly_finished_workstream_is_never_closed_by_an_earlier_review(self) -> None:
        with self.store() as home:
            review = self.review()
            _finish(home, "fin-late", 950)
            self.assertTrue(self.confirm(review)["complete"])
            self.assertNotIn("fin-late", _closures(home))
            self.assertEqual([e["workstream"] for e in self.review()["entries"]], ["fin-late"])

    def test_a_filtered_review_closes_only_its_repository(self) -> None:
        from factonio.repos import add_repo

        with self.store() as home:
            (home / "dev" / "web").mkdir()
            add_repo("acme/web", local_path=str(home / "dev" / "web"), clone=False, inspect_remote=False)
            _start("web-one")
            _insert(home, "web-one", [{**_build("t_web", 7), "meta": {"repo": "acme/web", "pr_number": 7}}])
            from tests._landing import landing
            landing(workstream="web-one", repo_slug="acme/web", phase="merge", why="merged",
                               evidence={"change_id": 7}, result="merged")
            memo.clear()
            whole, web = self.review(), self.review(repo="acme-web")
            self.assertEqual(([e["workstream"] for e in web["entries"]], whole["count"]), (["web-one"], 5))
            crossed = self.post({"review": web["review"], "entries": whole["entries"], "confirmed": True})
            self.assertEqual(crossed.status_code, 409)
            self.assertTrue(self.confirm(web)["complete"])
            self.assertEqual(set(_closures(home)), {"ws-done", "web-one"})


class TestChangedSince(Owner):
    """One change between the review and the write each: its own outcome and reason, and every peer still closed."""

    def after(self, change: Callable[[Path], Any], outcome: str, reason: Optional[str], *, count: int = 0,
              planned: bool = False) -> None:
        """``count``: the Done decisions of ``fin-b`` afterwards."""
        with self.store(*(("fin-a", "fin-c") if planned else NAMES)) as home:
            if planned:
                # Settled but not merged: a merged last planned Unit is already Done without a review.
                _start("fin-b")
                _insert(home, "fin-b", [_build("t_fin-b", 903, body="- Unit: `core`\n")])
                _forge("fin-b", 903, "CLOSED")
                seed_plan("fin-b", ONE)
            review = self.review()
            undo = change(home)
            try:
                body = self.confirm(review)
            finally:
                if callable(undo):
                    undo()
            said = self.outcomes(body)
            self.assertEqual(said.pop("fin-b"), (outcome, reason))
            self.assertEqual(set(said.values()), {("done", None)})
            self.assertEqual(body["complete"], outcome in ("done", "already_done"))
            self.assertEqual(_closures(home), Counter({k: n for k, n in {"ws-done": 1, "ws-fin": 1, "fin-a": 1, "fin-c": 1, "fin-b": count}.items() if n}))

    def test_a_new_card(self) -> None:
        self.after(lambda home: _card(home, "fin-b", **{**DEFINE, "status": "running"}), "refused", "1 Card is not finished.")

    def test_a_new_card_that_already_ended(self) -> None:
        self.after(lambda home: _card(home, "fin-b", **DEFINE), "changed", f"It changed since the review. {STILL}")

    def test_a_pending_decision(self) -> None:
        from factonio.orchestrator.decisions import ask

        def pending(home: Path) -> None:
            _card(home, "fin-b", **DESIGN)
            facts = dict(stream="fin-b", slug="acme-api", repository=REPO, unit=None, card_id="t_new",
                         run_id=1, key="abcdef123456", names=["DESIGN.md"], version=None)
            self.assertTrue(ask("fin-b", "design", facts, None)["ok"])

        self.after(pending, "changed", "A decision waits for you.")

    def test_a_card_that_no_cached_view_knows_of_yet(self) -> None:
        for row in (DEFINE, DESIGN):
            self.after(lambda home, row=row: _insert(home, "fin-b", [{**_build("t_new", None), **row}]), "changed", work_done.CARDS_CHANGED)

    def test_a_pause(self) -> None:
        from factonio import orchestrator

        def pause(_home: Path) -> None:
            self.assertTrue(orchestrator.pause_workstream("fin-b", actor="owner")["ok"])

        self.after(pause, "changed", "It is paused.")

    def test_a_plan_with_more_to_do_or_only_other_words(self) -> None:
        self.after(lambda _: seed_plan("fin-b", DAG), "changed", "Its plan does not match the started Units.")
        for revised in ({**ONE, "units": [{**ONE["units"][0], "title": "The revised core"}]},
                        {**ONE, "non_goals": ["No import."]}):
            with self.subTest(revised=revised):
                self.after(lambda _, spec=revised: seed_plan("fin-b", spec),
                           "changed", f"It changed since the review. {STILL}", planned=True)

    def test_a_plan_that_cannot_be_read(self) -> None:
        self.after(lambda _: seed_plan("fin-b", ONE).unlink(), "unreadable", "Its plan could not be read.", planned=True)

    def test_a_change_that_reopens(self) -> None:
        with self.store() as home:
            _start("shut")
            _insert(home, "shut", [_build("t_shut", 970)])
            _forge("shut", 970, "CLOSED")
            review = self.review()
            self.assertIn("shut", [e["workstream"] for e in review["entries"]])
            _forge("shut", 970, "OPEN")
            # Reopened and handed over again, not just an old gate snapshot.
            _insert(home, "shut", [_build("t_reopened", 970)])
            said = self.outcomes(self.confirm(review))
            self.assertEqual(said.pop("shut"), ("refused", "1 Unit has a Change that is neither merged nor closed."))
            self.assertEqual((set(said.values()), _closures(home)["shut"]), ({("done", None)}, 0))

    def test_a_new_unit_whose_change_is_open(self) -> None:
        self.after(lambda home: _insert(home, "fin-b", [_build("t_again", 977)]), "refused", "1 Unit has a Change that is neither merged nor closed.")

    def test_a_generated_name_does_not_change_the_reviewed_title(self) -> None:
        from factonio import summaries

        self.after(lambda _home: self.assertIsNotNone(summaries.put_ready_sync("workstream_name", "fin-b", {"title": "x"}, {"name": "Lantern census"})),
                   "done", None, count=1)

    def test_already_marked_done_by_hand(self) -> None:
        self.after(lambda _home: self.assertTrue(workstream_done.mark_workstream_done("fin-b", actor="human")["done"]), "already_done", None, count=1)

    def test_one_that_is_gone(self) -> None:
        def remove(home: Path) -> None:
            with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
                conn.execute("DELETE FROM tasks WHERE id = 't_fin-b'")

        self.after(remove, "not_found", work_done.GONE)

    def test_a_decision_that_only_the_trail_holds(self) -> None:
        self.after(lambda _home: trail.log_decision("note", workstream="fin-b", why="Look at this again."), "changed", f"It changed since the review. {STILL}")

    def test_another_workstream_or_a_repository_setting_is_no_change(self) -> None:
        with self.store() as home:
            review = self.review()
            _insert(home, "elsewhere", [_build("t_else", 990, status="running")])
            trail.log_decision("note", workstream="ws-run", why="Elsewhere.")
            self.assertEqual([e["pin"] for e in self.review()["entries"]], [e["pin"] for e in review["entries"]])
            self.assertTrue(self.confirm(review)["complete"])


class TestStoresAndRaces(Owner):
    def test_a_store_that_fails_for_one_target_leaves_its_peers_alone_and_the_next_request_reads_it_again(self) -> None:
        api = _api()
        real = api._projection_workstreams.load_scope
        for error in (api._work._watermark.StoreUnavailableError("locked"), sqlite3.OperationalError("database is locked"), RuntimeError("/home/owner/x")):
            with self.subTest(error=type(error).__name__), self.store() as home:
                def read(*args: Any, only: Optional[str] = None, error: Exception = error, **kw: Any) -> Any:
                    if only == "fin-b":
                        raise error
                    return real(*args, only=only, **kw)

                review = self.review()
                with mock.patch.object(api._projection_workstreams, "load_scope", read):
                    said = self.outcomes(self.confirm(review))
                self.assertEqual(said.pop("fin-b"), ("unreadable", workstream_done.UNCONFIRMED))
                self.assertEqual(set(said.values()), {("done", None)})
                self.assertNotIn("fin-b", _closures(home))
                [left] = self.review()["entries"]
                self.assertEqual(self.outcomes(self.confirm(self.review())), {left["workstream"]: ("done", None)})

    def test_an_unexpected_error_on_one_target_is_logged_by_its_kind_alone(self) -> None:
        api = _api()
        real = api._projection_workstreams.load_scope

        def read(*args: Any, only: Optional[str] = None, **kw: Any) -> Any:
            if only == "fin-b":
                raise RuntimeError("/home/owner/holdout/kestrel.md")
            return real(*args, only=only, **kw)

        with self.store() as home:
            review = self.review()
            with mock.patch.object(api._projection_workstreams, "load_scope", read), self.assertLogs("factonio.orchestrator", "WARNING") as logs:
                said = self.outcomes(self.confirm(review))
            self.assertEqual([r.getMessage() for r in logs.records], ["factonio mark Done of fin-b not confirmed: RuntimeError"])
            self.assertEqual([r.exc_info for r in logs.records], [None])
            self.assertEqual(said.pop("fin-b"), ("unreadable", workstream_done.UNCONFIRMED))
            self.assertEqual((set(said.values()), _closures(home)["fin-b"]), ({("done", None)}, 0))

    def test_a_store_nothing_can_be_read_from_confirms_nothing(self) -> None:
        with self.store() as home:
            review = self.review()
            before = _dump(home)
            with contextlib.closing(sqlite3.connect(_trail_db(home), isolation_level=None)) as held, \
                    mock.patch("factonio.ledger.store._WAIT", 0.02):
                held.execute("BEGIN IMMEDIATE")
                body = self.confirm(review)
                held.execute("ROLLBACK")
            self.assertEqual((body["complete"], {o for o, _ in self.outcomes(body).values()}), (False, {"unreadable"}))
            self.assertEqual(_dump(home), before)
            self.assertTrue(self.confirm(self.review())["complete"])

    def test_a_change_after_the_review_was_checked_and_before_the_targets_own_transaction(self) -> None:
        real = workstream_done.look
        for change, outcome in ((lambda home: _insert(home, "fin-b", [_build("t_race", None, status="todo")]), "refused"),
                                (lambda _home: trail.log_decision("note", workstream="fin-b", why="Wait."), "changed")):
            with self.subTest(outcome=outcome), self.store() as home:
                def raced(*args: Any, change: Any = change, **kw: Any) -> Any:
                    if args[0] == "fin-b":
                        change(home)
                    return real(*args, **kw)

                review = self.review()
                with mock.patch.object(workstream_done, "look", raced):
                    said = self.outcomes(self.confirm(review))
                self.assertEqual(said.pop("fin-b")[0], outcome)
                self.assertEqual(set(said.values()), {("done", None)})
                self.assertNotIn("fin-b", _closures(home))

    def test_the_reviewed_state_is_read_inside_the_write_transaction(self) -> None:
        api = _api()
        held: list[bool] = []
        real = api._projection_workstreams.load_scope

        def read(*args: Any, only: Optional[str] = None, **kw: Any) -> Any:
            if only is not None:
                with contextlib.closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as other:
                    try:
                        other.execute("BEGIN IMMEDIATE")
                        held.append(False)
                    except sqlite3.OperationalError:
                        held.append(True)
            return real(*args, only=only, **kw)

        with self.store() as home:
            path = _trail_db(home)
            review = self.review()
            with mock.patch.object(api._projection_workstreams, "load_scope", read):
                self.confirm(review)
            self.assertEqual(held, [True] * 4)


class TestRepeats(Owner):
    def test_the_same_confirm_again_writes_nothing_and_says_already_done(self) -> None:
        with self.store() as home:
            review = self.review()
            first = self.confirm(review)
            before = _dump(home)
            again = self.confirm(review)
            self.assertEqual((again["complete"], {o for o, _ in self.outcomes(again).values()}), (True, {"already_done"}))
            self.assertEqual([r["decision_id"] for r in again["results"]], [r["decision_id"] for r in first["results"]])
            self.assertEqual(_dump(home), before)

    def test_a_repeat_after_the_owner_looks_again_uses_the_fresh_review_only(self) -> None:
        with self.store() as home:
            old = self.review()
            _card(home, "fin-b", **DEFINE)
            self.assertEqual(self.outcomes(self.confirm(old))["fin-b"][0], "changed")
            self.assertEqual(self.outcomes(self.confirm(self.review())), {"fin-b": ("done", None)})
            again = self.outcomes(self.confirm(old))
            self.assertEqual(set(again.values()), {("already_done", None)})
            self.assertEqual(set(_closures(home).values()), {1})

    def test_two_confirms_at_once_close_each_name_once(self) -> None:
        with self.store() as home:
            review = self.review()
            gate = threading.Barrier(2)

            def send(_: int) -> dict[str, Any]:
                gate.wait()
                return self.confirm(review)

            with ThreadPoolExecutor(2) as pool:
                bodies = list(pool.map(send, range(2)))
            for name in (*NAMES, "ws-fin"):
                self.assertEqual(sorted(self.outcomes(b)[name][0] for b in bodies), ["already_done", "done"], name)
            self.assertEqual(set(_closures(home).values()), {1})

    def test_a_resend_after_a_lost_answer_never_closes_what_new_work_reopened(self) -> None:
        with self.store() as home:
            review = self.review()
            self.confirm(review)  # its answer is lost
            _insert(home, "fin-b", [_build("t_more", 978)])
            _merge("fin-b", 978)  # reopened by new work, and that is finished too
            for _ in range(2):
                body = self.confirm(review)
                said = self.outcomes(body)
                self.assertEqual(said.pop("fin-b"), ("changed", work_done.REOPENED))
                self.assertEqual((body["complete"], {o for o, _ in said.values()}), (False, {"already_done"}))
            self.assertEqual(set(_closures(home).values()), {1})
            self.assertEqual([e["workstream"] for e in self.review()["entries"]], ["fin-b"])
            self.assertTrue(self.confirm(self.review())["complete"])
            self.assertEqual(_closures(home)["fin-b"], 2)

    def test_a_repeat_tells_gone_open_closed_and_unread_apart(self) -> None:
        api = _api()
        real = api._projection_workstreams.load_scope

        def read(*args: Any, only: Optional[str] = None, **kw: Any) -> Any:
            if only == "fin-d":
                raise api._work._watermark.StoreUnavailableError("locked")
            return real(*args, only=only, **kw)

        with self.store("fin-a", "fin-b", "fin-c", "fin-d") as home:
            review = self.review()
            ids = {r["workstream"]: r["decision_id"] for r in self.confirm(review)["results"]}
            with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
                conn.execute("DELETE FROM tasks WHERE id = 't_fin-a'")
            for name, number in (("fin-b", 978), ("fin-c", 979)):  # both reopened, and the plan of the second is unreadable
                _insert(home, name, [_build(f"t_more_{name}", number)])
                _merge(name, number)
            seed_plan("fin-c", DAG).unlink()
            before = _dump(home)
            with mock.patch.object(api._projection_workstreams, "load_scope", read):
                body = self.confirm(review)
            self.assertEqual({r["workstream"]: (r["outcome"], r["reason"], r["decision_id"]) for r in body["results"]}, {
                "fin-a": ("not_found", work_done.GONE, None), "fin-b": ("changed", work_done.REOPENED, None),
                "fin-c": ("unreadable", "Its plan could not be read.", None), "fin-d": ("unreadable", workstream_done.UNCONFIRMED, None),
                "ws-fin": ("already_done", None, ids["ws-fin"])})
            self.assertEqual((body["complete"], _dump(home)), (False, before))

    def test_a_repeat_names_the_done_decision_now_in_force(self) -> None:
        def later_review() -> str:
            [said] = self.confirm(self.review())["results"]
            return str(said["decision_id"])

        def single() -> str:
            return str(workstream_done.mark_workstream_done("fin-b", actor="cli")["decision_id"])

        for close_again in (later_review, single):
            with self.subTest(way=close_again.__name__), self.store() as home:
                review = self.review()
                first = {r["workstream"]: r["decision_id"] for r in self.confirm(review)["results"]}
                _insert(home, "fin-b", [_build("t_more", 978)])
                _merge("fin-b", 978)
                self.assertEqual(self.outcomes(self.confirm(review))["fin-b"], ("changed", work_done.REOPENED))
                now = close_again()
                self.assertNotEqual(now, first["fin-b"])
                before = _dump(home)
                again = self.confirm(review)
                self.assertEqual({r["workstream"]: (r["outcome"], r["decision_id"]) for r in again["results"]},
                                 {name: ("already_done", decision) for name, decision in {**first, "fin-b": now}.items()})
                self.assertEqual((again["complete"], _dump(home)), (True, before))

    def test_a_repeat_with_only_a_missing_workstream_is_not_complete(self) -> None:
        with self.store() as home:
            review = self.review()
            self.assertTrue(self.confirm(review)["complete"])
            with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
                conn.execute("DELETE FROM tasks WHERE id = 't_fin-b'")
            before = _dump(home)
            body = self.confirm(review)
            said = self.outcomes(body)
            self.assertEqual((said.pop("fin-b"), set(said.values())), (("not_found", work_done.GONE), {("already_done", None)}))
            self.assertEqual((body["complete"], _dump(home)), (False, before))

    def test_a_repeat_without_its_board_is_refused_not_read_as_gone(self) -> None:
        with self.store() as home:
            review = self.review()
            self.confirm(review)
            (home / "kanban.db").rename(home / "away.db")
            res = self.post({"review": review["review"], "entries": review["entries"], "confirmed": True})
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "conflict"))

    def test_a_done_marked_by_hand_and_reopened_is_not_closed_by_the_older_review(self) -> None:
        with self.store() as home:
            review = self.review()
            workstream_done.mark_workstream_done("fin-b", actor="cli")
            _insert(home, "fin-b", [_build("t_more", 978)])
            _merge("fin-b", 978)
            self.assertEqual(self.outcomes(self.confirm(review))["fin-b"], ("changed", f"It changed since the review. {STILL}"))
            self.assertEqual(_closures(home)["fin-b"], 1)


class TestTampering(Owner):
    """Each refusal comes before a store is opened, so it leaves the stores' files as they were, not only their rows."""

    @contextlib.contextmanager
    def untouched(self, home: Path) -> Iterator[None]:
        before = _bytes(home)
        yield
        after = _bytes(home)
        self.assertEqual(sorted(name for name in {*before, *after} if before.get(name) != after.get(name)), [])

    def test_a_review_whose_random_part_has_only_digits_can_be_confirmed(self) -> None:
        with self.store():
            with mock.patch("secrets.token_hex", lambda size: "1234567890123456"[:size * 2]):
                review = self.review()
            res = self.post({"review": review["review"], "entries": review["entries"], "confirmed": True})
            self.assertEqual(res.status_code, 200, res.text)

    def test_anything_but_the_served_review_writes_nothing(self) -> None:
        with self.store() as home:
            review = self.review()
            token, entries = review["review"], review["entries"]
            good = {"review": token, "entries": entries, "confirmed": True}
            first, rest = entries[0], entries[1:]
            unlisted = {**first, "workstream": "ws-run"}
            repository, nonce, mac = token.split(":")
            conflict = {
                "reordered": {"entries": entries[::-1]}, "shortened": {"entries": rest}, "extended": {"entries": [*entries, unlisted]},
                "replaced": {"entries": [unlisted, *rest]}, "another pin": {"entries": [{**first, "pin": "0" * 64}, *rest]},
                "swapped pins": {"entries": [{**first, "pin": rest[0]["pin"]}, {**rest[0], "pin": first["pin"]}, *rest[1:]]},
                "another title": {"entries": [{**first, "title": "Mine"}, *rest]}, "another repo": {"entries": [{**first, "repo": None}, *rest]},
                "another filter": {"review": f"acme-api:{nonce}:{mac}"}, "a made up review": {"review": f"{repository}:{nonce}:{'0' * 64}"},
                "no filter mark": {"review": mac}, "upper case": {"review": token.upper()}}
            malformed = {
                "duplicated": {"entries": [*entries, first]}, "empty": {"entries": []}, "no list": {"entries": {}}, "names only": {"entries": ["fin-a"]},
                "extra field": {"repo": "acme-api"}, "extra entry field": {"entries": [{**first, "why": "x"}, *rest]},
                "missing pin": {"entries": [{k: v for k, v in first.items() if k != "pin"}, *rest]}, "bad pin": {"entries": [{**first, "pin": "x"}, *rest]},
                "bad slug": {"entries": [{**first, "workstream": "../x"}, *rest]}, "NUL": {"entries": [{**first, "title": "a\x00b"}, *rest]},
                "blank title": {"entries": [{**first, "title": "  "}, *rest]}, "number": {"entries": [{**first, "title": 3}, *rest]},
                "not confirmed": {"confirmed": False}, "one": {"confirmed": 1}, "text": {"confirmed": "true"}, "null": {"confirmed": None},
                "blank review": {"review": ""}, "null review": {"review": None}, "long review": {"review": "x" * 401}, "a lone surrogate": {"review": "\ud800"}}
            with self.untouched(home):
                for status, code, cases in ((409, "conflict", conflict), (422, "invalid_request", malformed)):
                    for name, change in cases.items():
                        with self.subTest(name=name):
                            res = self.client.post(DONE, content=json.dumps({**good, **change}), headers={"content-type": "application/json"})
                            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (status, code), res.text)
                            self.assertNotIn("../x", res.text)
                for name, raw in {"no body": b"", "no JSON": b"{", "NaN": b'{"review": NaN}', "a list": b"[]", "twice": b'{"review": "a", "review": "b"}',
                                  "bytes": b"\xff"}.items():
                    with self.subTest(name=name):
                        res = self.client.post(DONE, content=raw, headers={"content-type": "application/json"})
                        self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"), res.text)
                self.assertEqual(self.client.post(f"{DONE}?repo=acme-api", json=good).status_code, 422)
            self.assertTrue(self.confirm(review)["complete"])  # the same review, untouched, still holds

    def test_a_review_of_another_profile_or_process_is_refused(self) -> None:
        api = _api()
        with self.store():
            review = self.review()
        with self.store() as home:
            body = {"review": review["review"], "entries": review["entries"], "confirmed": True}
            with self.untouched(home):
                self.assertEqual(self.post(body).status_code, 409)
            mine = self.review()
            with self.untouched(home), mock.patch.object(api._work, "_SECRET", b"another process"):
                self.assertEqual(self.post({**mine, "confirmed": True} | {"count": 1}).status_code, 422)
                self.assertEqual(self.post({"review": mine["review"], "entries": mine["entries"], "confirmed": True}).status_code, 409)


class TestManyNames(Owner):
    def test_more_than_fifty_names_get_one_result_and_one_decision_each(self) -> None:
        names = tuple(f"many-{i:02}" for i in range(55))
        with self.store(*names) as home:
            review = self.review()
            self.assertEqual(review["count"], 56)
            self.assertTrue(self.confirm(review)["complete"])
            closed = _closures(home)
            self.assertEqual({n: closed[n] for n in names}, dict.fromkeys(names, 1))

    def test_a_confirm_projects_each_reviewed_workstream_alone_whatever_else_there_is(self) -> None:
        def cost(finished: int, busy: int) -> tuple[int, int, int]:
            with self.store(*(f"fin-{i}" for i in range(finished))) as home:
                for i in range(busy):
                    _start(f"busy-{i}")
                    _insert(home, f"busy-{i}", [_build(f"t_b{i}", None, status="running")])
                memo.clear()
                body = self.review()
                api, names, statements = _client()[0], list[str](), [0]
                scope, real, connect = api._projection_workstreams, api._projection_workstreams._project_batch, sqlite3.connect

                def project(own: list[str], *args: Any) -> Any:
                    names.extend(own)
                    return real(own, *args)

                def opened(*args: Any, **kw: Any) -> Any:
                    conn = connect(*args, **kw)
                    conn.set_trace_callback(lambda _: statements.__setitem__(0, statements[0] + 1))
                    return conn

                with mock.patch.object(scope, "_project_batch", project), mock.patch.object(sqlite3, "connect", opened):
                    res = self.client.post(DONE, json={"review": body["review"], "entries": body["entries"], "confirmed": True})
                self.assertTrue(res.json().get("complete"), res.text)
                self.assertTrue(set(names) <= {e["workstream"] for e in body["entries"]})
                return len(names), statements[0], len(body["entries"])

        (_, few, a), (_, more, b), (_, crowded, c) = cost(4, 0), cost(16, 0), cost(16, 60)
        self.assertEqual((a, b, c), (5, 17, 17))
        per_name = (more - few) / 12
        self.assertLess(abs(few - a * per_name), 2 * per_name)  # each name costs the same at both sizes
        self.assertLess(crowded - more, per_name)  # and nothing for each other Workstream

    def test_a_confirm_reads_no_more_of_a_longer_trail(self) -> None:
        def cost(finished: int, others: int) -> int:
            with self.store(*(f"fin-{i}" for i in range(finished))):
                _other_notes(others)
                review = self.review()
                with rows_read() as rows:
                    self.assertTrue(self.confirm(review)["complete"])
                return rows[0]

        for finished in (3, 12):
            with self.subTest(finished=finished):
                self.assertEqual(cost(finished, 300), cost(finished, 6_000))

    def test_a_title_a_response_hides_part_of_is_confirmed_as_it_was_served(self) -> None:
        with self.store() as home:
            from factonio.orchestrator.run_documents import record_request
            record_request("hid", None, mode=None, first_card=True, title="hid", request="Read holdout/kestrel.md first",
                           repo="acme-api", repository=REPO)
            trail.record_transition("start_workstream", workstream="hid", phase="build", why="Read holdout/kestrel.md first", result="spawned")
            _insert(home, "hid", [_build("t_h", 77)])
            _merge("hid", 77)
            memo.clear()
            self.assertTrue(self.confirm(self.review())["complete"])


class TestExistingCallers(Owner):
    def test_a_mark_done_without_a_review_answers_as_before(self) -> None:
        with _store() as home:
            res = workstream_done.mark_workstream_done("ws-fin", actor="cli", idempotency_key="k1")
            again = workstream_done.mark_workstream_done("ws-fin", actor="cli", idempotency_key="k1")
            self.assertEqual((set(res), res), (set(again), again))
            self.assertEqual(set(res), set(workstream_done._result("ws-fin")))
            self.assertEqual(_closures(home)["ws-fin"], 1)
