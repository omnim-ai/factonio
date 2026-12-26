"""`GET /v2/work/all` and the Work tab's All view: every Workstream once by the week it was created, found by what a
response serves of it, in pages that add up to the whole result or are refused; and, in Chromium, what each visit of the
page restores."""

from __future__ import annotations

import contextlib
import sqlite3
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock
from zoneinfo import ZoneInfo

from tests.test_v2_workstreams import API, _client
from tests.test_work_active import DAG, REPO, _build, _insert, _merge, _start, _store, inbox_fx

from factonio.projections import memo, work, work_all  # isort: skip

ALL = f"{API}/v2/work/all"


def _at(home: Path, times: dict[str, Optional[float]]) -> None:
    """When each Workstream was created (epoch seconds; ``None``: no store says)."""
    with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(tasks)")]
        name = next(c for c in ("workstream", "tenant") if c in columns)
        for workstream, at in times.items():
            conn.execute(f"UPDATE tasks SET created_at = ?, started_at = ?, completed_at = ? WHERE {name} = ?",
                         (at if at is not None else 0, at, None if at is None else at + 5, workstream))
    memo.clear()


def _add(home: Path, times: dict[str, Optional[float]], first: int = 500) -> None:
    for i, name in enumerate(times):
        _insert(home, name, [_build(f"t_{name}", first + i)])
    _at(home, times)


def _utc(*parts: int) -> float:
    return datetime(*parts, tzinfo=timezone.utc).timestamp()  # type: ignore[arg-type,misc]


def _names(body: dict[str, Any]) -> list[str]:
    return [r["workstream"] for w in body["weeks"] for r in w["rows"]]


class Route(unittest.TestCase):
    client: Any

    def get(self, **params: Any) -> dict[str, Any]:
        res = self.client.get(ALL, params=params)
        self.assertEqual(res.status_code, 200, res.text)
        return dict(res.json())

    def refused(self, url: str, status: int = 422, code: str = "invalid_request") -> str:
        res = self.client.get(f"{ALL}?{url}" if url else ALL)
        self.assertEqual((res.status_code, res.json()["detail"]["code"]), (status, code), url)
        return str(res.json()["detail"]["message"])

    def pages(self, limit: int, **params: Any) -> list[dict[str, Any]]:
        out = [self.get(limit=limit, **params)]
        while out[-1]["has_more"]:
            out.append(self.get(limit=limit, before=out[-1]["next_cursor"], **params))
        return out


@contextlib.contextmanager
def _named(case: Route) -> Iterator[Path]:
    """`_store`, and Workstreams whose titles, Unit titles, plan and Changes a search tells apart."""
    from factonio import trail

    with _store() as home:
        _insert(home, "copper-kettle", [_build("t_c1", 70421, title="[build] Copper Finch"), _build("t_c2", 70422, title="[build] Copper Finch again")])
        _insert(home, "rates", [_build("t_r1", 31, title="[build] 100%_done. Straße")])
        _insert(home, "ratesx", [_build("t_r2", 32, title="[build] 100 and done")])
        trail.record_transition("start_workstream", workstream="tides", phase="build", why="Rebuild the tide tables", result="spawned")
        _insert(home, "tides", [_build("t_t1", 33)])
        memo.clear()
        case.client = _client()[1]
        yield home


class TestSearch(Route):
    def found(self, q: str, **params: Any) -> set[str]:
        body = self.get(q=q, **params)
        names = _names(body)
        self.assertEqual((len(set(names)), body["total_count"]), (len(names), len(names)))
        return set(names)

    def test_a_workstream_is_found_by_title_slug_unit_planned_unit_and_change_number(self) -> None:
        with _named(self):
            for q, want in (("tide TABLES", {"tides"}), ("per-kett", {"copper-kettle"}), ("Copper Finch", {"copper-kettle"}), ("copper", {"copper-kettle"}),
                            ("DOCS", {"ws-left"}), ("70421", {"copper-kettle"}), ("#70421", {"copper-kettle"}), ("#7042", {"copper-kettle"}),
                            ("  cOpPeR fInCh ", {"copper-kettle"}), ("STRASSE", {"rates"}), ("#copper", set()), ("##70421", set()), ("no such river", set())):
                with self.subTest(q=q):
                    self.assertEqual(self.found(q), want)

    def test_every_character_is_literal(self) -> None:
        with _named(self):
            for q, want in (("100%", {"rates"}), ("%_d", {"rates"}), ("done.", {"rates"}), ("100", {"rates", "ratesx"}), (".*", set()), ("[", set()), ("\\", set())):
                with self.subTest(q=q):
                    self.assertEqual(self.found(q), want)

    def test_filters_intersect_and_each_keeps_the_whole_count(self) -> None:
        with _named(self):
            everything = self.get()["total_count"]
            self.assertEqual(self.found("ws-", status="done"), {"ws-done"})
            self.assertEqual(self.found("ws-", status="done", repo="acme-api"), {"ws-done"})
            self.assertNotIn("ws-ask", self.found("ws-", repo="acme-api"))  # its Repository is not known
            listed = self.client.get(f"{API}/v2/workstreams").json()
            for status, count in listed["counts"].items():
                with self.subTest(status=status):
                    self.assertEqual(self.get(status=status)["total_count"], count)
            self.assertEqual(everything, listed["total_count"])

    def test_a_search_has_one_to_two_hundred_characters_besides_its_spaces(self) -> None:
        with _named(self):
            for good in ("x" * 200, f"  {'x' * 200}  ", "\u00e9" * 200):
                self.assertEqual(self.get(q=good)["total_count"], 0)
            for bad in ("x" * 201, "", "   ", "a%00b"):
                with self.subTest(length=len(bad)):
                    self.assertNotIn("xx", self.refused(f"q={bad}"))

    def test_a_search_never_tells_what_a_response_hides(self) -> None:
        with _named(self) as home:
            _insert(home, "ws-hid", [_build("t_h", 77, title="[build] read holdout/kestrel.md")])
            memo.clear()
            self.assertNotIn("kestrel", self.client.get(f"{API}/v2/workstreams/ws-hid").text)
            self.assertEqual(self.found("kestrel"), set())
            self.assertEqual(self.found("ws-hid"), {"ws-hid"})

    def test_the_only_match_past_the_first_page_is_found(self) -> None:
        with _named(self) as home:
            _at(home, {"copper-kettle": _utc(2020, 1, 1)})
            self.assertNotIn("copper-kettle", _names(self.get(limit=3)))
            body = self.get(limit=3, q="#70421")
            self.assertEqual((_names(body), body["total_count"], body["has_more"]), (["copper-kettle"], 1, False))


class TestPages(Route):
    def test_the_pages_add_up_to_the_whole_order_with_ties_split_weeks_and_undated_last(self) -> None:
        with _store() as home:
            monday = _utc(2026, 11, 2)
            times: dict[str, Optional[float]] = {f"w-{i:02}": monday + (i // 3) * 3600 for i in range(12)}  # ties by three
            _add(home, {**times, "w-old": _utc(2019, 5, 5), "w-lost": None, "w-also-lost": None})
            self.client = _client()[1]
            whole = self.get(limit=200)
            names = _names(whole)
            self.assertEqual((whole["total_count"], len(names), whole["has_more"], whole["next_cursor"]), (len(names), len(set(names)), False, None))
            self.assertEqual(names[-3:], ["w-old", "w-also-lost", "w-lost"])
            tied = [n for n in names if n[2:].isdigit()]
            self.assertEqual(tied, [f"w-{i:02}" for hour in (3, 2, 1, 0) for i in range(hour * 3, hour * 3 + 3)])
            counts = {w["start"]: w["count"] for w in whole["weeks"]}
            self.assertEqual((counts["2026-11-02"], counts[None]), (12, 2))
            for limit in (1, 5, 7):
                with self.subTest(limit=limit):
                    pages = self.pages(limit)
                    self.assertEqual([n for p in pages for n in _names(p)], names)
                    self.assertTrue(all(len(_names(p)) == limit for p in pages[:-1]))
                    self.assertEqual({(w["start"], w["count"]) for p in pages for w in p["weeks"]}, set(counts.items()))
                    self.assertEqual({p["total_count"] for p in pages}, {len(names)})
            self.assertEqual(len(_names(self.get())), min(50, len(names)))
            split = self.pages(9, q="w-")
            self.assertEqual([n for p in split for n in _names(p)], [n for n in names if n.startswith("w-")])

    def test_a_cursor_serves_only_its_own_filters_and_result(self) -> None:
        with _store() as home:
            _add(home, {f"w-{i}": _utc(2026, 11, 2 + i) for i in range(6)})
            self.client = _client()[1]
            cursor = self.get(limit=2, q="w-")["next_cursor"]
            self.assertEqual(len(_names(self.get(limit=3, q=" W- ", before=cursor))), 3)  # the same search, another page size
            for other in ("q=w", "", "q=w-&status=waiting", "q=w-&repo=acme-api", "q=w-&tz=Europe/Lisbon"):
                with self.subTest(other=other):
                    self.refused(f"{other}&before={cursor}")
            offset, rest = cursor.split(".", 1)
            for bad in ("", "x", f"{int(offset) + 1}.{rest}", f"0.{rest}", cursor.upper() + "A", f"{cursor} ", "9" * 400):
                with self.subTest(bad=bad[:12]):
                    self.refused(f"q=w-&before={bad}")
            _add(home, {"other": _utc(2026, 11, 3)}, first=600)
            self.assertEqual(len(_names(self.get(limit=2, q="w-", before=cursor))), 2)  # nothing this result shows changed
            _merge("w-1", 501)
            memo.clear()
            self.assertIn("Start again", self.refused(f"limit=2&q=w-&before={cursor}", 409, "stale_snapshot"))
            fresh = self.get(limit=2, q="w-")["next_cursor"]
            _add(home, {"w-9": _utc(2026, 11, 20)}, first=700)
            self.refused(f"limit=2&q=w-&before={fresh}", 409, "stale_snapshot")

    def test_strict_queries_and_unreadable_stores_are_never_an_empty_list(self) -> None:
        with _store() as home:
            self.client = _client()[1]
            for url in ("repo=nope", "repo=", "status=paused", "status=", "limit=0", "limit=201", "limit=05", "limit=1.0", "limit=%D9%A1", "x=1", "q=a&q=b", "tz="):
                with self.subTest(url=url):
                    self.assertNotIn("nope", self.refused(url))
            self.assertNotIn(str(home), self.client.get(ALL).text)
            for store in ("kanban.db", "plugin-data/factonio/trail.db", "plugin-data/factonio/repos.json"):
                kept = (home / store).read_bytes()
                (home / store).write_bytes(b"\x00garbage" * 512)
                memo.clear()
                with self.subTest(store=store):
                    self.refused("", 503, "store_unavailable")
                (home / store).write_bytes(kept)

    def test_the_wire_model_rejects_a_doubled_row_a_split_week_and_a_lost_cursor(self) -> None:
        with _store():
            api, self.client = _client()
            model, body = api._schemas.WorkAllResponse, self.get(limit=2)
            week = body["weeks"][0]
            for name, bad in {"row": {"weeks": [week, {**week, "start": "2001-01-01"}]}, "week": {"weeks": [week, week]}, "cursor": {"next_cursor": None},
                              "count": {"total_count": 0}, "short": {"weeks": [{**week, "rows": week["rows"] * 9}]}}.items():
                with self.subTest(name=name), self.assertRaises(ValueError):
                    model.model_validate({**body, **bad})


class TestWeeks(Route):
    def weeks(self, tz: Optional[str], *names: str) -> list[Optional[str]]:
        body = self.get(q="w-", **({} if tz is None else {"tz": tz}))
        at = {r["workstream"]: w["start"] for w in body["weeks"] for r in w["rows"]}
        return [at[n] for n in names]

    def test_a_week_starts_on_monday_where_the_reader_is(self) -> None:
        with _store() as home:
            lisbon = ZoneInfo("Europe/Lisbon")
            # Summer time ends on Sunday 2026-10-25 at 02:00: that Monday starts at 00:00 UTC, the one before at 23:00 UTC.
            _add(home, {"w-sun": datetime(2026, 10, 25, 23, 59, 59, tzinfo=lisbon).timestamp(), "w-mon": datetime(2026, 10, 26, tzinfo=lisbon).timestamp(),
                        "w-edge": _utc(2026, 10, 18, 23, 30), "w-year": _utc(2026, 12, 31, 12), "w-new": _utc(2027, 1, 3, 23, 59), "w-next": _utc(2027, 1, 4), "w-lost": None})
            self.client = _client()[1]
            self.assertEqual(self.weeks("Europe/Lisbon", "w-sun", "w-mon", "w-edge"), ["2026-10-19", "2026-10-26", "2026-10-19"])
            self.assertEqual(self.weeks(None, "w-sun", "w-mon", "w-edge"), ["2026-10-19", "2026-10-26", "2026-10-12"])
            self.assertEqual(self.weeks("UTC", "w-year", "w-new", "w-next", "w-lost"), ["2026-12-28", "2026-12-28", "2027-01-04", None])
            self.assertEqual(self.weeks("America/Los_Angeles", "w-new", "w-next"), ["2026-12-28", "2026-12-28"])
            self.assertEqual(self.weeks("Pacific/Kiritimati", "w-new"), ["2027-01-04"])

    def test_an_unknown_time_zone_is_refused(self) -> None:
        with _store():
            self.client = _client()[1]
            for bad in ("Mars/Base", "../../etc/passwd", "/etc/localtime", "localtime", "posix/UTC", "Europe", "a%00b", "%2B01:00"):
                with self.subTest(tz=bad):
                    self.assertEqual(self.refused(f"tz={bad}"), "tz must be an IANA time zone name.")

    def test_an_impossible_time_has_no_week(self) -> None:
        self.assertIsNone(work_all.week_start(10**18, timezone.utc))


class TestAgreement(Route):
    def labels(self) -> dict[str, list[str]]:
        """What the row in All, the row in Active and the detail each call every Workstream."""
        index = {r["workstream"]: r["status_label"] for g in self.client.get(f"{API}/v2/work/active").json()["groups"] for r in g["rows"]}
        out = {}
        for name, row in ((r["workstream"], r) for w in self.get()["weeks"] for r in w["rows"]):
            detail = self.client.get(f"{API}/v2/workstreams/{name}").json()
            out[name] = [row["status_label"], *([index[name]] if name in index else []), "Finished" if detail["finished"] else detail["status_label"]]
        return out

    def test_all_active_and_the_detail_call_a_workstream_the_same_before_and_after_a_change(self) -> None:
        from factonio import trail
        with _store() as home:
            api, self.client = _client()
            before = self.labels()
            self.assertEqual({n: v[0] for n, v in before.items()}, {"ws-ask": "Needs you", "ws-fin": "Finished", "ws-left": "Waiting", "ws-idle": "Waiting",
                                                                     "ws-run": "In progress", "ws-done": "Done"})
            trail.log_decision("close_workstream", workstream="ws-fin", phase="merge", why="done", result="done", evidence={"card_ids": ["t_f"]})
            with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
                conn.execute("UPDATE tasks SET status = 'done', completed_at = created_at + 9 WHERE id IN ('t_a1', 't_a2')")
            memo.clear()
            self.assertTrue(api._orchestrator.pause_workstream("ws-left")["ok"])
            after = self.labels()
            self.assertEqual((after["ws-fin"][0], after["ws-left"][0]), ("Done", "Paused"))
            self.assertNotEqual(after["ws-ask"][0], "Needs you")
            for state in (before, after):
                for name, said in state.items():
                    with self.subTest(name=name):
                        self.assertEqual(len(set(said)), 1, said)

    def test_a_fact_that_could_not_be_read_makes_only_a_result_that_holds_it_partial(self) -> None:
        with _store() as home:
            self.client = _client()[1]
            (home / "plugin-data" / "factonio" / "runs" / "ws-fin" / "spec.md").mkdir(parents=True)
            self.assertEqual([self.get(q=q)["partial"] for q in ("ws-fin", "ws-", "ws-done")], [True, True, False])


class TestScale(Route):
    def test_a_request_takes_one_snapshot_whatever_the_size(self) -> None:
        from dashboard import work as shell

        def cost(extra: int) -> list[int]:
            with _store() as home:
                for i in range(extra):
                    _insert(home, f"ws-x{i}", [_build(f"t_x{i}", 100 + i)])
                api, self.client = _client()
                self.get()  # what a first request imports is not a read of this one
                memo.clear()
                scope = api._projection_workstreams
                with mock.patch.object(sqlite3, "connect", side_effect=sqlite3.connect) as opened, mock.patch.object(Path, "open", autospec=True, side_effect=Path.open) as files, \
                        mock.patch.object(scope, "load_scope", side_effect=scope.load_scope) as scopes, \
                        mock.patch.object(shell._orchestrator, "listed_paused", side_effect=shell._orchestrator.listed_paused) as paused:
                    self.assertEqual(self.get(q="ws-", limit=5)["total_count"], 6 + extra)
                self.assertEqual((scopes.call_count, paused.call_count), (1, 1))
                return [opened.call_count, files.call_count]

        self.assertEqual(cost(2), cost(40))

    def test_the_work_grows_with_the_number_of_workstreams(self) -> None:
        class Counted(dict[str, Any]):
            reads = 0

            def __getitem__(self, key: str) -> Any:
                Counted.reads += 1
                return super().__getitem__(key)

        def cost(n: int) -> int:
            quiet = {"live": False, "running": False, "settled": True, "unconfirmed": False, "plan": "absent", "undated_ms": 0}
            entries = [Counted({"id": f"w{i}", "workstream": f"w{i}", "title": "T", "repo": REPO, "status": "waiting", "status_label": "Waiting", "created_ms": i, "latest_activity_ms": i,
                                "progress": None, "line": "Between units", "closed": False, "facts": quiet, "items": [], "search": {"texts": ("t", f"w{i}"), "numbers": (str(i),)}}) for i in range(n)]
            Counted.reads = 0
            body = work_all.all_view(work.WorkIndex(entries, []), {}, 2_000, work_all.parse_query({"q": "w", "limit": "10"}, None))  # type: ignore[arg-type]
            self.assertEqual(body["total_count"], n)
            return Counted.reads

        self.assertEqual(cost(400) - cost(300), cost(200) - cost(100))


if __name__ == "__main__":
    unittest.main()
