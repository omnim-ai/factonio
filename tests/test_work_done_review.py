"""`GET /v2/work/done-review` and what refuses `POST /v2/work/done`: the review is the whole Finished group or says why nothing
can be confirmed, and a worker is refused before its body or a store is read. The owner's writes: `tests.test_work_done_owner`."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import WORKER_ORIGINS, worker_origin
from tests.test_v2_workstreams import API, _client
from tests.test_work_active import DAG, _build, _entry, _insert, _item, _merge, _start, _store

from factonio.config import config  # isort: skip
from factonio.foundation import vocabulary  # isort: skip
from factonio.orchestrator import workstream_done  # isort: skip
from factonio.projections import memo, pins, work, work_done  # isort: skip

REVIEW, DONE = f"{API}/v2/work/done-review", f"{API}/v2/work/done"
IN_WORKER = config.in_worker_context  # the real check: `_store` answers it for an owner
EMPTY = "No finished Workstream waits to be marked Done."


def _known(name: str, *items: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return _entry(name, *items, **{"reviewed": f"r-{name}", "cards": f"c-{name}", "name_readable": True, **kw})


def _stand(entry: dict[str, Any], paused: Optional[bool] = False) -> work_done.Standing:
    return work.standing(entry, paused, 2_000)


class TestReviewCore(unittest.TestCase):
    def review(self, *entries: dict[str, Any], paused: Optional[dict[str, Any]] = None, repo: Optional[work.RepoFilter] = None, is_worker: bool = False) -> Any:
        states = {**{e["id"]: False for e in entries}, **(paused or {})}
        return work.done_review(work.WorkIndex(list(entries), []), states, 2_000, repo, is_worker)

    def test_it_is_the_finished_group_in_its_order(self) -> None:
        entries, reason = self.review(_known("b", created=5), _known("a", created=5), _known("new", created=9), _known("busy", live=True),
                                      _known("asks", _item("q")), _known("done", closed=True))
        self.assertEqual(([e["workstream"] for e in entries], reason), (["new", "a", "b"], None))
        self.assertEqual({k: v for k, v in entries[0].items() if k != "pin"}, {"workstream": "new", "title": "New", "repo": "acme/api"})

    def test_an_empty_partial_or_workers_review_says_why_it_confirms_nothing(self) -> None:
        fin, api = _known("fin"), work.RepoFilter("api", "acme/api")
        for name, want, kw in (
                ("whole", (["fin"], None), {}), ("empty", ([], EMPTY), {"entries": ()}),
                ("empty filter", ([], "No finished Workstream in this Repository waits to be marked Done."), {"entries": (_known("x", repo="acme/web"),), "repo": api}),
                ("unread plan", (["fin"], work_done.PARTIAL_REASON), {"entries": (fin, _known("w", plan="unreadable"))}),
                ("unknown pause", (["fin"], work_done.PARTIAL_REASON), {"entries": (fin, _known("w")), "paused": {"w": None}}),
                ("unread name", (["fin"], work_done.PARTIAL_REASON), {"entries": (_known("fin", name_readable=False),)}),
                ("unread elsewhere", (["fin"], None), {"entries": (fin, _known("w", repo="acme/web", plan="unreadable")), "repo": api}),
                ("worker", (["fin"], work_done.WORKER_REASON), {"is_worker": True}), ("empty worker", ([], work_done.WORKER_REASON), {"entries": (), "is_worker": True})):
            with self.subTest(name=name):
                entries, reason = self.review(*kw.pop("entries", (fin,)), **kw)
                self.assertEqual(([e["workstream"] for e in entries], reason), want)

    def test_a_pin_follows_its_own_workstream_alone(self) -> None:
        [[one], _] = self.review(_known("a"))
        [[same, _other], _] = self.review(_known("a"), _known("b"))
        self.assertEqual(one, same)
        for name, change in {"evidence": {"reviewed": "x"}, "created": {"created": 7}, "activity": {"active": 7}, "repo": {"repo": "acme/web"}}.items():
            with self.subTest(name=name):
                self.assertNotEqual(self.review(_known("a", **change))[0][0]["pin"], one["pin"])

    def test_a_review_holds_only_for_its_entries_order_filter_stores_and_server(self) -> None:
        entries = self.review(_known("a"), _known("b"))[0]
        secret, stores = b"s", ("home", "k", "t")
        for repo in (None, "acme-api"):
            given = work_done.bind(secret, stores, repo, entries, "n1")
            self.assertTrue(work_done.is_bound(secret, stores, given, entries))
            mac = given.rpartition(":")[2]
            for name, args in {
                    "secret": (b"x", stores, given, entries), "stores": (secret, ("home", "k", "u"), given, entries),
                    "order": (secret, stores, given, entries[::-1]), "short": (secret, stores, given, entries[:1]),
                    "long": (secret, stores, given, [*entries, entries[0]]), "filter": (secret, stores, f"other:n1:{mac}", entries), "another reading": (secret, stores, f"{repo or ''}:n2:{mac}", entries),
                    "bare": (secret, stores, mac, entries), "blank": (secret, stores, "", entries), "not ASCII": (secret, stores, "\u00e9\ud800", entries),
                    **{k: (secret, stores, given, [{**entries[0], k: "x"}, entries[1]]) for k in work_done.ENTRY_KEYS}}.items():
                with self.subTest(repo=repo, name=name):
                    self.assertFalse(work_done.is_bound(*args))
        self.assertNotEqual(work_done.target_key("r", "a"), work_done.target_key("r", "b"))
        self.assertNotEqual(work_done.target_key("r", "a"), work_done.target_key("s", "a"))

    def test_a_target_is_as_reviewed_or_says_what_keeps_it_open(self) -> None:
        reviewed = self.review(_known("a"))[0][0]
        again = "It is still finished: review it again."
        for name, now, want in (
                ("same", _stand(_known("a")), None), ("gone", None, ("not_found", work_done.GONE)),
                ("pause unread", _stand(_known("a"), None), ("unreadable", "Its pause state could not be read.")),
                ("plan unread", _stand(_known("a", plan="unreadable")), ("unreadable", "Its plan could not be read.")),
                ("name unread", _stand(_known("a", name_readable=False)), ("unreadable", "Its name could not be read.")),
                ("decision", _stand(_known("a", _item("q"))), ("changed", "A decision waits for you.")),
                ("paused", _stand(_known("a"), True), ("changed", "It is paused.")),
                ("more to do", _stand(_known("a", plan="left")), ("changed", "Its plan has work that has not started.")),
                ("other plan", _stand(_known("a", plan="unproven")), ("changed", "Its plan does not match the started Units.")),
                ("at work", _stand(_known("a", live=True)), ("changed", "It is no longer finished.")),
                ("renamed", _stand({**_known("a"), "title": "B"}), ("changed", f"It was renamed since the review. {again}")),
                ("moved", _stand(_known("a", repo="acme/web")), ("changed", f"Its Repository changed since the review. {again}")),
                ("other evidence", _stand(_known("a", reviewed="x")), ("changed", f"It changed since the review. {again}"))):
            with self.subTest(name=name):
                self.assertEqual(work_done.judge(reviewed, now, "c-a"), want)
        self.assertEqual(work_done.judge(reviewed, _stand(_known("a")), "other"), ("changed", work_done.CARDS_CHANGED))

    def test_a_target_closed_before_is_reopened_only_when_it_was_read_and_is_open(self) -> None:
        for name, now, want in (
                ("gone", None, ("not_found", work_done.GONE)), ("closed", _stand(_known("a", closed=True)), None),
                ("closed, a part unread", _stand(_known("a", closed=True, plan="unreadable"), None), None),
                ("open", _stand(_known("a")), ("changed", work_done.REOPENED)), ("at work", _stand(_known("a", live=True)), ("changed", work_done.REOPENED)),
                ("pause unread", _stand(_known("a"), None), ("unreadable", "Its pause state could not be read.")),
                ("plan unread", _stand(_known("a", plan="unreadable")), ("unreadable", "Its plan could not be read.")),
                ("name unread", _stand(_known("a", name_readable=False)), ("unreadable", "Its name could not be read."))):
            with self.subTest(name=name):
                self.assertEqual(work_done.judge_repeat(now), want)

    def test_each_target_gets_its_own_answer_and_an_unexpected_error_is_logged_by_its_kind_alone(self) -> None:
        """What `mark_reviewed_done` makes of each closure; the closure itself is replaced, so no store is opened."""
        kept = {"gone": ("not_found", work_done.GONE), "open": ("changed", work_done.REOPENED), "closed": None}

        def close(name: str, **_: Any) -> dict[str, Any]:
            if name.startswith("holdout") or name == "broken":
                raise RuntimeError("/home/owner/holdout/kestrel.md")
            return {**workstream_done._result(name), "ok": True, "done": True, "decision_id": f"d-{name}", "replayed": name != "new"}

        names = ("gone", "broken", "open", "holdout/kestrel.md", "closed", "new")
        checks = workstream_done.Checks(lambda *_: None, kept.__getitem__, str)
        with mock.patch.object(workstream_done, "mark_workstream_done", close), self.assertLogs("factonio.orchestrator", "WARNING") as logs:
            body = workstream_done.mark_reviewed_done([{"workstream": n, "title": n} for n in names], checks)
        unconfirmed = ("unreadable", workstream_done.UNCONFIRMED, None)
        self.assertEqual([(r["outcome"], r["reason"], r["decision_id"]) for r in body["results"]], [
            ("not_found", work_done.GONE, None), unconfirmed, ("changed", work_done.REOPENED, None), unconfirmed,
            ("already_done", None, "d-closed"), ("done", None, "d-new")])
        self.assertFalse(body["complete"])
        said = [r.getMessage() for r in logs.records]
        self.assertEqual((len(said), said[0], [r.exc_info for r in logs.records]), (2, "factonio mark Done of broken not confirmed: RuntimeError", [None, None]))
        self.assertEqual(vocabulary.scrub_public(said), said)

    def test_the_cards_of_two_reads_are_compared_by_what_they_hold_not_their_order(self) -> None:
        a, b = {"id": "a", "status": "done", "title": "A", "created_at": 1, "completed_at": 2}, {"id": "b", "status": "done"}
        same = pins.cards_digest([a, b])
        self.assertEqual(pins.cards_digest([b, {**a, "model": "x"}]), same)
        for change in ({"status": "todo"}, {"title": "B"}, {"created_at": 2}, {"completed_at": None}, {"id": "c"}):
            with self.subTest(change=change):
                self.assertNotEqual(pins.cards_digest([{**a, **change}, b]), same)

    def test_a_refusal_counts_what_is_open(self) -> None:
        for live, units, want in ((1, 0, "1 Card is not finished."), (2, 1, "2 Cards are not finished; 1 Unit has a Change that is neither merged nor closed."),
                                  (0, 2, "2 Units have Changes that are neither merged nor closed."), (0, 0, "Its own words.")):
            with self.subTest(want=want):
                self.assertEqual(workstream_done._refusal({"live_card_ids": ["t"] * live, "open_unit_keys": ["u"] * units, "error": "Its own words."}), want)


class Route(unittest.TestCase):
    client: Any

    @contextlib.contextmanager
    def store(self) -> Iterator[Path]:
        with _store() as home:
            self.client = _client()[1]
            yield home

    def review(self, **params: str) -> dict[str, Any]:
        res = self.client.get(REVIEW, params=params)
        self.assertEqual(res.status_code, 200, res.text)
        return dict(res.json())

    def finished(self, **params: str) -> list[dict[str, Any]]:
        body = self.client.get(f"{API}/v2/work/active", params=params).json()
        return [r for g in body["groups"] if g["kind"] == "finished" for r in g["rows"]]


class TestReviewRoute(Route):
    def test_it_equals_the_finished_group_of_the_same_filter(self) -> None:
        with self.store() as home:
            for i in range(60):
                _start(f"fin-{i:02}")
                _insert(home, f"fin-{i:02}", [_build(f"t_{i}", 200 + i, age_days=i % 7)])
                _merge(f"fin-{i:02}", 200 + i)
            memo.clear()
            for params in ({}, {"repo": "acme-api"}):
                with self.subTest(params=params):
                    body, rows = self.review(**params), self.finished(**params)
                    self.assertEqual([[e[k] for k in ("workstream", "title", "repo")] for e in body["entries"]], [[r[k] for k in ("workstream", "title", "repo")] for r in rows])
                    self.assertEqual((body["count"], len(rows), body["disabled_reason"]), (61, 61, None))
            self.assertNotEqual(self.review()["review"], self.review(repo="acme-api")["review"])
            first, second = self.review(), self.review()
            self.assertEqual(first["entries"], second["entries"])
            self.assertNotEqual(first["review"], second["review"])  # each reading is its own

    def test_nothing_finished_or_a_part_unread_gives_no_review_and_says_why(self) -> None:
        with self.store() as home:
            spec = home / "plugin-data" / "factonio" / "runs" / "ws-fin" / "spec.md"
            spec.mkdir(parents=True)
            body = self.review()
            self.assertEqual((body["entries"], body["review"], body["disabled_reason"]), ([], None, work_done.PARTIAL_REASON))
            spec.rmdir()
            spec.write_text(DAG, encoding="utf-8")  # read, and not finished
            body = self.review()
            self.assertEqual((body["count"], body["review"], body["disabled_reason"]), (0, None, EMPTY))
            spec.unlink()
            with mock.patch("factonio.summaries.store.open_summaries_ro", return_value=None), \
                    mock.patch("factonio.trail.store.busy_timeout_ms", return_value=20):
                from factonio import summaries

                summaries.put_ready_sync("workstream_name", "ws-fin", {"title": "x"}, {"name": "Lantern"})
                body = self.review()
                self.assertEqual((body["count"], body["review"], body["disabled_reason"]), (1, None, work_done.PARTIAL_REASON))
            body = self.review()
            self.assertEqual((body["entries"][0]["title"], body["disabled_reason"]), ("Lantern", None))

    def test_a_bad_query_and_an_unreadable_store_are_never_an_empty_review(self) -> None:
        with self.store() as home:
            for url in ("repo=nope", "repo=", "x=1", "repo=acme-api&repo=acme-api"):
                with self.subTest(url=url):
                    res = self.client.get(f"{REVIEW}?{url}")
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"))
            for name in ("kanban.db", "plugin-data/factonio/trail.db"):
                path = home / name
                path.chmod(0)
                try:
                    res = self.client.get(REVIEW)
                finally:
                    path.chmod(0o600)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"), name)
                self.assertEqual(self.review()["count"], 1)

    def test_a_title_a_response_hides_part_of_is_bound_as_it_is_served(self) -> None:
        from factonio import trail

        with self.store() as home:
            trail.record_transition("start_workstream", workstream="hid", phase="build", why="Read holdout/kestrel.md first", result="spawned")
            _insert(home, "hid", [_build("t_h", 77)])
            _merge("hid", 77)
            memo.clear()
            body = self.review()
            self.assertEqual((body["count"], "kestrel" in json.dumps(body)), (2, False))
            self.assertTrue(_client()[0]._reviewed.is_served(body["review"], body["entries"]))


class TestWorker(Route):
    BODIES = {"malformed": b"{", "empty": b"", "not UTF-8": b"\xff", "a made up review": b'{"review": "x", "entries": [], "confirmed": true}'}

    def test_a_worker_is_refused_before_its_body_is_read_or_a_store_is_opened(self) -> None:
        with self.store() as home:
            served = self.review()
            real = json.dumps({"review": served["review"], "entries": served["entries"], "confirmed": True}).encode()
            stores = [home / "kanban.db", home / "plugin-data" / "factonio" / "trail.db"]
            before = [p.read_bytes() for p in stores]
            shell = _client()[0]._v2_writes
            for origin in WORKER_ORIGINS:
                for name, body in {**self.BODIES, "the served review": real}.items():
                    for query in ("", "?x=1"):
                        with self.subTest(origin=origin, name=name, query=query), worker_origin(origin), mock.patch.object(config, "in_worker_context", IN_WORKER), \
                                mock.patch.object(sqlite3, "connect", side_effect=AssertionError("a store was opened")), \
                                mock.patch.object(shell, "json_body", side_effect=AssertionError("the body was read")):
                            res = self.client.post(f"{DONE}{query}", content=body, headers={"content-type": "application/json"})
                        self.assertEqual((res.status_code, res.json()["detail"]["code"]), (403, "forbidden"))
            self.assertEqual([p.read_bytes() for p in stores], before)

    def test_a_workers_review_shows_the_list_and_nothing_to_confirm(self) -> None:
        with self.store():
            for origin in WORKER_ORIGINS:
                with self.subTest(origin=origin), worker_origin(origin), mock.patch.object(config, "in_worker_context", IN_WORKER):
                    body = self.review()
                    self.assertEqual((body["count"], body["review"], body["disabled_reason"]), (1, None, work_done.WORKER_REASON))


class TestScale(Route):
    def _seed(self, home: Path, finished: int) -> None:
        for i in range(finished):
            _start(f"fin-{i}")
            _insert(home, f"fin-{i}", [_build(f"t_f{i}", 300 + i)])
            _merge(f"fin-{i}", 300 + i)
        memo.clear()

    def test_the_review_reads_what_active_reads_whatever_the_size(self) -> None:
        def cost(finished: int, url: str) -> tuple[int, ...]:
            with self.store() as home:
                self._seed(home, finished)
                self.client.get(url)  # what a first request imports is not a read of this one
                memo.clear()
                api = _client()[0]
                scope, shell = api._projection_workstreams, api._orchestrator
                with mock.patch.object(sqlite3, "connect", side_effect=sqlite3.connect) as opened, mock.patch.object(Path, "open", autospec=True, side_effect=Path.open) as files, \
                        mock.patch.object(scope, "load_scope", side_effect=scope.load_scope) as scopes, mock.patch.object(shell, "listed_paused", side_effect=shell.listed_paused) as paused:
                    self.assertEqual(self.client.get(url).status_code, 200)
                return scopes.call_count, paused.call_count, opened.call_count, files.call_count

        small, large = cost(3, REVIEW), cost(55, REVIEW)
        self.assertEqual((small, small[:2]), (large, (1, 1)))
        self.assertEqual(large, cost(55, f"{API}/v2/work/active"))

    def test_the_review_looks_at_each_workstream_a_fixed_number_of_times(self) -> None:
        class Counted(dict[str, Any]):
            reads = 0

            def __getitem__(self, key: str) -> Any:
                Counted.reads += 1
                return super().__getitem__(key)

        def cost(n: int) -> int:
            index = work.WorkIndex([Counted(_known(f"w{i}", created=i)) for i in range(n)], [])
            Counted.reads = 0
            entries, _ = work.done_review(index, {f"w{i}": False for i in range(n)}, 2_000, None, False)
            work_done.is_bound(b"s", (), work_done.bind(b"s", (), None, entries, "n"), entries)
            self.assertEqual(len(entries), n)
            return Counted.reads

        self.assertEqual(cost(400) - cost(300), cost(200) - cost(100))
