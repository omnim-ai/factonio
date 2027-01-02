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

from tests.test_desktop_rail_chromium import _probe
from tests.test_projection_store import _restart
from tests.test_v2_workstreams import API, _client
from tests._repo_fixtures import definition, seed_plan
from tests.test_work_active import DAG, ERRORS_JS, REPO, _build, _insert, _merge, _start, _store

from factonio.projections import memo, work, work_all, workstreams  # isort: skip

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
    from factonio.orchestrator.run_documents import record_request

    with _store() as home:
        _insert(home, "copper-kettle", [_build("t_c1", 70421, title="[build] Copper Finch"), _build("t_c2", 70422, title="[build] Copper Finch again")])
        _insert(home, "rates", [_build("t_r1", 31, title="[build] 100%_done. Straße")])
        _insert(home, "ratesx", [_build("t_r2", 32, title="[build] 100 and done")])
        record_request("tides", None, mode=None, first_card=True, title="Rebuild the tide tables", request="Rebuild",
                       repo="acme-api", repository=REPO)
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


@contextlib.contextmanager
def _locked(*paths: Path) -> Iterator[None]:
    """No one may read ``paths``: a real failed read."""
    modes = [(p, p.stat().st_mode) for p in paths]
    try:
        for p in paths:
            p.chmod(0)
            with contextlib.suppress(PermissionError), p.open("rb"):
                raise unittest.SkipTest("this user reads any file")
        yield
    finally:
        for p, mode in modes:
            p.chmod(mode)


class TestUnread(Route):
    """A search whose match may be in a text that could not be read says so; what is known to be absent does not count."""

    def said(self, **params: Any) -> tuple[bool, list[str]]:
        body = self.get(**params)
        self.assertEqual(body["total_count"], len(_names(body)))
        return body["partial"], sorted(_names(body))

    def test_an_unread_plan_is_never_no_match_open_or_done_alone_or_beside_other_matches(self) -> None:
        with _store() as home:
            _start("ws-past")
            _insert(home, "ws-past", [_build("t_p", 15, body="- Unit: `core`\n")])
            _merge("ws-past", 15)
            from factonio.orchestrator.decisions import record_command
            left, done = seed_plan("ws-left", DAG), seed_plan("ws-past", DAG)
            record_command("ws-past", "done", "owner", {"card_ids": ["t_p"]}, note="done")
            self.client = _client()[1]
            self.assertEqual(self.said(q="docs"), (False, ["ws-left", "ws-past"]))
            with _locked(left):
                self.assertEqual(self.said(q="docs"), (True, ["ws-past"]))
                for params in ({"repo": "acme-api"}, {"status": "waiting"}, {"repo": "acme-api", "status": "waiting"}):
                    with self.subTest(params=params):
                        self.assertEqual(self.said(q="docs", **params)[0], True)
                self.assertEqual(self.said(q="docs", status="waiting"), (True, []))
                self.assertEqual(self.said(q="docs", status="done"), (False, ["ws-past"]))  # the filter excludes it
                self.assertEqual(self.said(q="ws-left"), (True, ["ws-left"]))
                self.assertTrue(self.said()[0])
            with _locked(done):
                self.assertEqual(self.said(q="docs"), (True, ["ws-left"]))
                self.assertEqual(self.said(q="docs", status="done"), (True, []))
                self.assertEqual(self.said(q="docs", status="waiting"), (False, ["ws-left"]))
                self.assertEqual(self.said(q="ws-past"), (False, ["ws-past"]))  # found by what was read
                self.assertFalse(self.said()[0])  # without a search a Done one asks for no plan
            self.assertEqual(self.said(q="docs"), (False, ["ws-left", "ws-past"]))

    def test_an_unread_plan_of_another_repository_does_not_count(self) -> None:
        from factonio.repos import add_repo

        with _store() as home:
            (home / "dev" / "web").mkdir()
            add_repo("acme/web", local_path=str(home / "dev" / "web"), clone=False, inspect_remote=False)
            self.client = _client()[1]
            with _locked(seed_plan("ws-left", DAG)):
                self.assertEqual([self.said(q="docs", repo=r) for r in ("acme-web", "acme-api")], [(False, []), (True, [])])

    def test_no_plan_and_a_plan_whose_units_cannot_be_listed_hide_nothing(self) -> None:
        with _store():
            self.client = _client()[1]
            self.assertEqual(self.said(q="no such river"), (False, []))  # most have no plan
            with self.assertRaisesRegex(ValueError, r"units\[0\]"):
                seed_plan("ws-fin", definition(units=[{"title": "The docs still needed"}]))
            self.assertEqual(self.said(q="still needed"), (False, []))

    def test_an_unread_name_counts_as_an_unread_plan_does(self) -> None:
        from factonio import summaries

        with _store():
            self.client = _client()[1]
            self.assertIsNotNone(summaries.put_ready_sync("workstream_name", "ws-idle", {"title": "x"}, {"name": "Lantern census"}))
            self.assertEqual(self.said(q="lantern"), (False, ["ws-idle"]))
            with _locked(summaries.summaries_db_path()):
                self.assertEqual(self.said(q="lantern"), (True, []))
                self.assertEqual(self.said(q="lantern", status="done"), (True, []))
                self.assertFalse(self.said()[0])
            self.assertEqual(self.said(q="lantern"), (False, ["ws-idle"]))

    @contextlib.contextmanager
    def failing(self, fault: str, times: int = 1) -> Iterator[None]:
        """The next ``times`` reads of display names fail and nothing else does: ``busy`` leaves the file untouched,
        ``denied`` is a real failed read whose permission is back before anything else reads the file."""
        from factonio import metrics, summaries
        from factonio.summaries import store

        left, rows, details = [times], store._ready_rows, metrics.read_summary_details

        def busy(conn: Any, kind: str, keys: Any) -> Any:
            if kind != "workstream_name" or not left[0]:
                return rows(conn, kind, keys)
            left[0] -= 1
            raise sqlite3.OperationalError("database is locked")

        def denied(kind: str, keys: Any, **kwargs: Any) -> Any:
            if kind != "workstream_name" or not left[0]:
                return details(kind, keys, **kwargs)
            left[0] -= 1
            with _locked(summaries.summaries_db_path()):
                return details(kind, keys, **kwargs)

        with mock.patch.object(store, "_ready_rows", busy) if fault == "busy" else mock.patch.object(metrics, "read_summary_details", denied):
            yield
        self.assertEqual(left, [0])

    def name(self, workstream: str, name: str) -> None:
        """Name ``workstream``: its next read alone reads its name again, with every cache kept."""
        from factonio import summaries

        self.assertIsNotNone(summaries.put_ready_sync("workstream_name", workstream, {"title": name}, {"name": name}))

    def projected(self, **params: Any) -> tuple[tuple[bool, list[str]], list[str]]:
        """`said`, and the Workstreams whose cached view it could not use."""
        names, real = list[str](), workstreams._project_batch

        def spy(own: list[str], *args: Any) -> Any:
            names.extend(own)
            return real(own, *args)

        with mock.patch.object(workstreams, "_project_batch", spy):
            return self.said(**params), sorted(names)

    def test_a_name_whose_read_failed_once_is_never_no_match_and_is_found_next(self) -> None:
        with _store():
            self.client = _client()[1]
            for workstream, status, other in (("ws-fin", "waiting", "done"), ("ws-done", "done", "waiting")):
                for fault in ("busy", "denied"):
                    for i, only in enumerate(({}, {"repo": "acme-api"}, {"status": status}, {"repo": "acme-api", "status": status})):
                        for restarted in (False, True):
                            with self.subTest(workstream=workstream, fault=fault, only=only, restarted=restarted):
                                title = f"Lantern {status} {fault} {i} {restarted}"
                                self.name(workstream, title)
                                with self.failing(fault):
                                    self.assertEqual(self.said(q=title, **only), (True, []))
                                if restarted:
                                    _restart()
                                self.assertEqual(self.said(q=title, **only), (False, [workstream]))
                                self.assertEqual([r["title"] for w in self.get(q=workstream)["weeks"] for r in w["rows"]], [workstream])
                    self.name(workstream, title := f"Lantern {status} {fault} elsewhere")
                    with self.subTest(workstream=workstream, fault=fault, excluded_by=other), self.failing(fault):
                        self.assertEqual(self.said(q=title, status=other), (False, []))

    def test_a_name_that_stays_unread_is_partial_each_time_and_costs_no_other_view(self) -> None:
        with _store():
            self.client = _client()[1]
            self.name("ws-idle", "Lantern census")
            self.assertEqual(self.said(q="lantern"), (False, ["ws-idle"]))
            self.name("ws-idle", "Lantern survey")
            with self.failing("busy", times=3):
                for _ in range(3):
                    self.assertEqual(self.projected(q="survey"), ((True, []), ["ws-idle"]))
            self.assertEqual(self.projected(q="survey"), ((False, ["ws-idle"]), ["ws-idle"]))
            self.assertEqual(self.projected(q="survey"), ((False, ["ws-idle"]), []))

    def test_a_store_that_stays_unread_keeps_its_views_until_it_is_read_though_its_file_never_changed(self) -> None:
        from factonio.summaries import store

        for restarted in (False, True):
            with self.subTest(restarted=restarted), _store():
                _restart()
                self.client = _client()[1]
                self.name("ws-idle", "Lantern census")
                with mock.patch.object(store, "open_summaries_ro", return_value=None):
                    self.assertEqual(self.said(q="lantern"), (True, []))
                    if restarted:
                        _restart()
                    for _ in range(2):
                        self.assertEqual(self.projected(q="lantern"), ((True, []), []))
                if restarted:
                    _restart()
                self.assertEqual(self.said(q="lantern"), (False, ["ws-idle"]))

    def test_no_summaries_and_no_name_in_them_hide_nothing(self) -> None:
        from factonio import summaries

        with _store():
            self.client = _client()[1]
            self.assertFalse(summaries.summaries_db_path().exists())
            self.assertEqual(self.said(q="lantern"), (False, []))
            self.name("ws-idle", "Lantern census")
            self.assertEqual(self.said(q="no such river"), (False, []))

    def test_the_next_page_follows_or_is_refused_when_a_plan_becomes_unread_or_read(self) -> None:
        with _store() as home:
            _add(home, {f"docs-{i}": _utc(2026, 11, 2 + i) for i in range(4)})
            _start(*(f"docs-{i}" for i in range(4)))
            self.client = _client()[1]
            left = seed_plan("ws-left", DAG)
            other = seed_plan("ws-fin", definition("core", "maps", dependencies={"maps": ["core"]}))

            def first() -> dict[str, Any]:
                return self.get(q="docs", limit=2)

            def then(page: dict[str, Any]) -> dict[str, Any]:
                return self.get(q="docs", limit=2, before=page["next_cursor"])

            def stale(page: dict[str, Any]) -> None:
                self.refused(f"q=docs&limit=2&before={page['next_cursor']}", 409, "stale_snapshot")

            whole = _names(self.get(q="docs"))
            self.assertEqual(len(whole), 5)
            page = first()
            with _locked(left):  # it held a match
                stale(page)
                page = first()
                rest = then(page)
                self.assertEqual((page["partial"], rest["partial"], _names(page) + _names(rest)), (True, True, [n for n in whole if n != "ws-left"]))
            stale(page)
            page = first()
            with _locked(other):  # it held none, which only a read tells
                rest = then(page)
                self.assertEqual((page["partial"], rest["partial"], _names(page) + _names(rest)), (False, True, whole[:4]))
                page = first()
            self.assertEqual((page["partial"], then(page)["partial"], _names(page) + _names(then(page))), (True, False, whole[:4]))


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
            for store in ("kanban.db", "plugin-data/factonio/ledger.db", "plugin-data/factonio/repos.json"):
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
        with _store() as home:
            api, self.client = _client()
            before = self.labels()
            self.assertEqual({n: v[0] for n, v in before.items()}, {"ws-ask": "Needs you", "ws-fin": "Finished", "ws-left": "Waiting", "ws-idle": "Waiting",
                                                                     "ws-run": "In progress", "ws-done": "Done"})
            from factonio.orchestrator.decisions import record_command
            record_command("ws-fin", "done", "owner", {"card_ids": ["t_f"]}, note="done")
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

    def test_a_fact_that_could_not_be_read_makes_only_a_result_that_holds_or_may_hold_it_partial(self) -> None:
        with _store():
            self.client = _client()[1]
            seed_plan("ws-fin", DAG).unlink()
            self.assertEqual([self.get(q=q)["partial"] for q in ("ws-fin", "ws-", "ws-done")], [True, True, True])  # its plan may name the last
            self.assertEqual([self.get(q=q, status="done")["partial"] for q in ("ws-fin", "ws-", "ws-done")], [False] * 3)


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
            body = work_all.all_view(entries, lambda e: work.history_row(e, {}, 2_000), work_all.parse_query({"q": "w", "limit": "10"}, None))  # type: ignore[arg-type]
            self.assertEqual(body["total_count"], n)
            return Counted.reads

        self.assertEqual(cost(400) - cost(300), cost(200) - cost(100))


# What All shows: its rows, count, notes and controls, and every request it made.
PAGE_JS = r"""(() => { const l = document.querySelector('.fc2-work-list'), all = s => [...l.querySelectorAll(s)], text = s => all(s).map(e => e.innerText.replace(/\s+/g, ' '));
  const rows = all('[data-week] [data-row]').map(e => e.dataset.row), doc = document.documentElement, a = document.activeElement;
  return { rows: rows.length, ids: rows, twice: rows.length - new Set(rows).size, first: rows[0] ?? null, total: text('[data-part=total]')[0] ?? null, notes: text('[role=alert]'), state: text('[data-state=loading]')[0] ?? null, none: text('[data-empty]')[0] ?? null,
    limited: text('[data-part=limited]')[0] ?? null, older: all('.fc2-ws').length, find: all('.fc2-work-find').length, weeks: all('[data-week]').map(w => [w.dataset.week, Number(w.querySelector('.fc2-sec-note').textContent), w.querySelectorAll('[data-row]').length]),
    asked: window.__harnessRequests.filter(r => r.path.startsWith('/v2/work/all')).map(r => r.path), q: l.querySelector('[data-filter=q]')?.value ?? null, top: Math.round(l.scrollTop), focus: a.dataset.row ?? a.dataset.action ?? a.dataset.filter ?? a.className, wide: doc.scrollWidth > innerWidth || l.scrollWidth > l.clientWidth, errors: window.__pageErrors.length }; })()"""
# Replies of the history the test holds back (`held`), refuses (`refuse`) or lets through.
FAULT_JS = r"""window.held = []; window.refuse = null; globalThis.__fcRestFault = path => { if (window.garble?.test(path)) return Promise.resolve({ total_count: 3 });
  if (!path.startsWith('/v2/work/all')) return undefined;
  if (window.refuse !== null && window.refuse.only.test(path)) return Promise.reject({ status: window.refuse.status, body: { detail: { code: window.refuse.code ?? 'store_unavailable', message: 'The Trail is locked.' } } });
  return window.holding ? new Promise(done => { const fault = globalThis.__fcRestFault; window.held.push([path, () => { globalThis.__fcRestFault = undefined; done(window.answer(path)); globalThis.__fcRestFault = fault; }]); }) : undefined; };
  window.answer = undefined; import('/__harness/mock-data.js').then(m => { window.answer = m.v2Fixture; });"""
# Another profile comes in front, whose Workstreams are its own; the host asks again and keeps what it has cached meanwhile.
# The scene counts back from now, and its 50th and 51st row are 20 hours apart: for 20 hours of every week a week would end exactly
# between them. Its older rows move back until the two stand in the middle of a week, whenever this runs.
MIDWEEK_JS = r"""const scene = globalThis.__fcV2Scene, all = scene.wkAll, HOUR = 3600000, WEEK = 168 * HOUR, now = Date.now();
  const [a, b] = all().map(w => w.created_ms).sort((x, y) => y - x).slice(49, 51);
  const by = ((a + b) / 2 - 96 * HOUR + WEEK / 2) % WEEK;  // 1 January 1970 was a Thursday, 96 hours before a Monday
  scene.wkAll = () => all().map(w => (now - w.created_ms < 24 * HOUR ? w : { ...w, created_ms: w.created_ms - by }));"""
SWITCH_JS = r"""if (window.mine === undefined) { const scene = globalThis.__fcV2Scene, all = scene.wkAll; window.mine = 'default';
    scene.wkAll = () => (window.mine === 'default' ? all() : all().slice(0, 60).map(w => ({ ...w, workstream: `${window.mine}-${w.workstream}` }))); }
  window.mine = '%s'; window.__fcSetProfile(window.mine); import('@hermes/plugin-sdk').then(sdk => sdk.useQueryClient().invalidateQueries({ queryKey: ['factonio'] }));"""
REFUSE_JS = "window.refuse = { only: /%s/, status: %d, code: %s }"
RELEASE_JS = "window.held.find(([path]) => %s)[1]()"


class TestPageInChromium(unittest.TestCase):
    """The `work-all` scene under the host's real React: the page beside a server that is late, fails, moved on or is older."""

    seen: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        cls.seen = _probe("real", cls._run)

    @staticmethod
    def _run(_mod: Any, page: Any, base: str) -> dict[str, Any]:
        page.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 700, "deviceScaleFactor": 1, "mobile": False})
        page.send("Emulation.setTimezoneOverride", {"timezoneId": "Asia/Tokyo"})
        page.send("Page.enable")
        page.send("Page.addScriptToEvaluateOnNewDocument", {"source": ERRORS_JS})
        out: dict[str, Any] = {}

        def do(js: str, ms: int = 200) -> Any:
            page.evaluate(f"(() => {{ {js} }})()")
            page.settle(ms)
            return page.evaluate(PAGE_JS)

        def start(name: str) -> None:
            """Active, with the replies of All under the test's hand."""
            page.goto(f"{base}/__harness/dashboard.html?tab=work&scene=work-all&visit={name}#/factonio?tab=work")
            page.settle(400)
            do(MIDWEEK_JS)
            do(FAULT_JS)

        def find(text: str, ms: int = 450) -> Any:
            page.evaluate("(e => { e.focus(); e.select(); })(document.querySelector('[data-filter=q]'))")
            page.send("Input.insertText", {"text": text})
            page.settle(ms)
            return page.evaluate(PAGE_JS)

        def click(action: str) -> Any:
            page.evaluate(f"document.querySelector('.fc2-work-list [data-action={action}]').focus()")
            page.press("Enter", 250)
            return page.evaluate(PAGE_JS)

        show = "[...document.querySelectorAll('.fc2-work-bar .fc2-seg-btn')].find(b => b.dataset.value === 'all').click();"
        refresh = "window.__fcMock.__version++; import('react').then(r => r.__rerender());"
        start("pages")
        out["pages"] = [do(show), click("load-more"), click("load-more")]
        out["found"] = [find("  #70421 "), find("COPPER finch"), find("x" * 200), find("y" * 201), find("no such river")]
        out["cleared"] = click("clear-filters")

        start("late")
        do(show)
        do("window.holding = true;")
        find("chart")
        out["late"] = [find("frost"), do(RELEASE_JS % "path.includes('q=frost')"), do(RELEASE_JS % "path.includes('q=chart')")]
        find("snow")
        find("lake")
        out["late"] += [do(RELEASE_JS % "path.includes('q=snow')"), do(RELEASE_JS % "path.includes('q=lake')")]

        start("fails")
        do(REFUSE_JS % (".", 503, "null"))
        out["first"] = [do(show)]
        do("window.refuse = null;")
        out["first"].append(click("retry-read"))
        do(REFUSE_JS % ("before=", 503, "null"))
        out["next"] = [click("load-more")]
        do("window.refuse = null;")
        out["next"].append(click("retry-read"))
        do(REFUSE_JS % (".", 503, "null"))
        out["refresh"] = [do(refresh)]
        do("window.refuse = null;")
        out["after"] = click("load-more")
        do(REFUSE_JS % (".", 503, "null"))
        out["refresh"].append(find("lake"))
        do("window.refuse = null;")
        out["refresh"].append(click("retry-read"))

        do("window.garble = /work.(all|active)/;")
        out["garbled"] = [find("snow")]
        do("window.garble = null;")
        out["garbled"].append(click("retry-read"))

        start("scopes")
        do(show)
        click("load-more")
        out["mine"] = [do("document.querySelector('.fc2-work-list').scrollTop = 900;")]
        do("window.holding = true;")
        out["theirs"] = [do(SWITCH_JS % "work")]
        do("window.holding = false; for (const [, answer] of window.held.splice(0)) answer();")
        out["theirs"] += [click("load-more"), find("work-")]
        do("window.holding = true;")
        out["mine"].append(do(SWITCH_JS % "default"))
        do("window.holding = false; for (const [, answer] of window.held.splice(0)) answer();")
        do(REFUSE_JS % (".", 503, "null"))
        out["refused"] = [do(SWITCH_JS % "third")]
        do("window.refuse = null;")
        out["refused"].append(click("retry-read"))
        out["theirs"].append(do(SWITCH_JS % "work"))

        start("stale")
        do(show)
        do("const c = window.answer('/v2/work/all').next_cursor, ask = b => Promise.resolve(window.answer(`/v2/work/all?before=${b}`)).then(() => 200, e => e.status);"
           "Promise.all([c, c.slice(0, c.lastIndexOf('.')), `${c}.0`].map(ask)).then(codes => { window.codes = codes; });")
        out["cursors"] = page.evaluate("window.codes")
        do("const all = globalThis.__fcV2Scene.wkAll; globalThis.__fcV2Scene.wkAll = () => all().map((w, i) => (i === 3 ? { ...w, title: 'Renamed since' } : w));")
        out["stale"] = [click("load-more"), click("restart-history"), click("load-more")]

        for status in (404, 405, 500):
            start(f"older{status}")
            do(REFUSE_JS % (".", status, "null"))
            out[f"older{status}"] = [do(show)]
            if status != 500:  # asked again, it stays the same list with its focus
                page.evaluate("(b => { b.focus(); window.kept = b; })(document.querySelector('.fc2-ws [data-action=open-ws]'))")
                out[f"older{status}"].append(do(refresh))
                out[f"kept{status}"] = page.evaluate("window.kept.isConnected && document.activeElement === window.kept")
        page.send("Emulation.setTimezoneOverride", {"timezoneId": ""})
        return out

    def test_pages_join_a_split_week_once_and_focus_the_first_new_row(self) -> None:
        one, two, three = self.seen["pages"]
        self.assertEqual([(p["rows"], p["twice"], p["total"]) for p in (one, two, three)], [(50, 0, "150 Workstreams"), (100, 0, "150 Workstreams"), (150, 0, "150 Workstreams")])
        week, count, shown = one["weeks"][-1]
        self.assertGreater(count, shown)  # the first page ends inside a week, which says its whole count
        self.assertIn([week, count, count], two["weeks"])
        self.assertEqual([len({w[0] for w in p["weeks"]}) for p in (one, two, three)], [len(p["weeks"]) for p in (one, two, three)])
        self.assertTrue(all(count == shown for _, count, shown in three["weeks"]))
        self.assertEqual((two["ids"][:50], three["ids"][:100]), (one["ids"], two["ids"]))
        self.assertEqual((two["focus"], three["focus"]), (two["ids"][50], three["ids"][100]))
        self.assertIn("tz=Asia%2FTokyo", one["asked"][0])
        self.assertNotIn("q=", one["asked"][0])

    def test_a_search_is_trimmed_checked_before_it_is_sent_and_cleared(self) -> None:
        number, title, longest, over, none = self.seen["found"]
        self.assertEqual([(p["first"], p["rows"], p["total"]) for p in (number, title)], [("autumn-relay", 1, "1 Workstream")] * 2)
        self.assertIn("q=%2370421&", number["asked"][-1])
        self.assertIn("No Workstreams match", longest["none"])
        self.assertEqual((over["notes"], over["rows"], over["none"], over["asked"]), (["Search with at most 200 characters."], 0, None, longest["asked"]))
        self.assertEqual((none["total"], none["rows"], none["focus"]), ("0 Workstreams", 0, "q"))
        self.assertIn("No Workstreams match", none["none"])
        self.assertEqual((self.seen["cleared"]["total"], self.seen["cleared"]["none"]), ("150 Workstreams", None))

    def test_a_reply_to_an_earlier_search_never_replaces_a_newer_one(self) -> None:
        waiting, newest, late, early, answered = self.seen["late"]
        self.assertEqual((waiting["rows"], waiting["none"], waiting["total"], waiting["state"]), (0, None, None, "Loading\u2026"))
        self.assertGreater(newest["rows"], 0)
        self.assertIn("frost", newest["first"])
        self.assertEqual({k: late[k] for k in ("rows", "first", "total")}, {k: newest[k] for k in ("rows", "first", "total")})
        self.assertEqual((early["rows"], early["state"]), (0, "Loading\u2026"))  # the older reply came first
        self.assertIn("lake", answered["first"])

    def test_a_failed_read_keeps_the_known_rows_and_is_never_an_empty_answer(self) -> None:
        first, again = self.seen["first"]
        self.assertEqual((first["notes"], first["none"], first["total"], first["limited"]), (["The Trail is locked. Retry"], None, None, None))
        self.assertEqual(again["rows"], 50)
        more, joined = self.seen["next"]
        self.assertEqual((more["rows"], more["notes"], more["total"]), (50, ["Could not read more of the history: The Trail is locked. Retry"], "150 Workstreams"))
        self.assertEqual((joined["rows"], joined["twice"], joined["notes"], joined["focus"]), (100, 0, [], joined["ids"][50]))
        kept, search, found = self.seen["refresh"]
        self.assertEqual((kept["rows"], kept["notes"]), (100, ["Could not refresh the history: The Trail is locked. Retry"]))
        after = self.seen["after"]  # the next page, though the refresh before it failed
        self.assertEqual((after["rows"], after["twice"], after["notes"], after["focus"]), (150, 0, [], after["ids"][100]))
        self.assertEqual((search["rows"], search["none"], search["notes"]), (0, None, ["The Trail is locked. Retry"]))
        self.assertGreater(found["rows"], 0)

    def test_an_answer_without_its_lists_is_a_failed_read(self) -> None:
        garbled, again = self.seen["garbled"]
        self.assertEqual((garbled["rows"], garbled["none"], garbled["total"], garbled["notes"]), (0, None, None, ["Factonio sent an answer this page cannot read. Retry"]))
        self.assertGreater(again["rows"], 0)
        self.assertEqual(again["notes"], [])

    def test_another_connection_or_profile_shows_and_adds_to_its_own_rows_alone(self) -> None:
        mine, back = self.seen["mine"]
        waiting, more, search, again = self.seen["theirs"]
        refused, third = self.seen["refused"]
        self.assertEqual((mine["rows"], waiting["rows"], waiting["total"], waiting["state"]), (100, 0, None, "Loading\u2026"))
        self.assertEqual((more["rows"], more["twice"], more["total"], more["ids"]), (60, 0, "60 Workstreams", [f"work-{i}" for i in mine["ids"][:60]]))
        self.assertEqual((search["rows"], search["total"], search["q"]), (50, "60 Workstreams", "work-"))
        self.assertEqual({k: back[k] for k in ("ids", "q", "top", "total")}, {k: mine[k] for k in ("ids", "q", "top", "total")})  # its own, while it is read anew
        self.assertEqual((refused["rows"], refused["total"], refused["notes"]), (0, None, ["The Trail is locked. Retry"]))
        self.assertEqual((third["ids"], third["q"]), ([f"third-{i}" for i in mine["ids"][:50]], ""))
        self.assertEqual({k: again[k] for k in ("ids", "q", "total")}, {k: search[k] for k in ("ids", "q", "total")})

    def test_a_page_that_no_longer_follows_offers_a_fresh_start_and_mixes_nothing(self) -> None:
        stale, fresh, more = self.seen["stale"]
        self.assertEqual((stale["rows"], stale["twice"], len(stale["notes"])), (50, 0, 1))
        self.assertIn("Start again", stale["notes"][0])
        self.assertEqual((fresh["rows"], fresh["notes"], fresh["focus"]), (50, [], fresh["ids"][0]))
        self.assertEqual((more["rows"], more["twice"], more["notes"], more["focus"]), (100, 0, [], more["ids"][50]))

    def test_the_preview_refuses_a_malformed_cursor_as_the_server_does(self) -> None:
        self.assertEqual(self.seen["cursors"], [200, 422, 422])

    def test_only_a_backend_without_the_route_keeps_the_older_history(self) -> None:
        for status in (404, 405):
            with self.subTest(status=status):
                older = self.seen[f"older{status}"][0]
                self.assertIn("newer Factonio backend", older["limited"])
                self.assertEqual((older["older"], older["find"], older["notes"]), (50, 0, []))
                self.assertTrue(self.seen[f"kept{status}"])
        failed = self.seen["older500"][0]
        self.assertEqual((failed["limited"], failed["older"], failed["notes"]), (None, 0, ["The Trail is locked. Retry"]))

    def test_nothing_overflows_or_throws(self) -> None:
        for name, looks in self.seen.items():
            for look in [x for x in (looks if isinstance(looks, list) else [looks]) if isinstance(x, dict)]:
                with self.subTest(name=name):
                    self.assertEqual((look["wide"], look["errors"]), (False, 0))


if __name__ == "__main__":
    unittest.main()
