"""`/v2` keyset decision ledger: `GET /v2/trail` (keyset pages, presets, search, facets, barrier), `POST
/v2/trail/decisions` (`note` / `correction` / `override`, idempotency, strict 422 / 403 / 404 / 409 / 503) and the
kind-aware `trail --audit` (notes and corrections never enact)."""

from __future__ import annotations

import atexit
import base64
import contextlib
import json
import random
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from typing import Any, Iterable, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, WORKER_ORIGINS, isolated_hermes_home, worker_origin

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import ledger as events  # noqa: E402
from factonio.projections import ledger  # noqa: E402

try:  # optional: `uv run --no-project --with hypothesis==6.131.9` (a seeded fallback always runs)
    from hypothesis import HealthCheck, configuration, given, settings
    from hypothesis import strategies as st
except ImportError:  # pragma: no cover - depends on the interpreter
    given = None
else:  # never write a `.hypothesis/` directory into the checkout
    _HYPOTHESIS_HOME = tempfile.mkdtemp(prefix="factonio-hypothesis-")
    atexit.register(shutil.rmtree, _HYPOTHESIS_HOME, True)
    configuration.set_hypothesis_home_dir(_HYPOTHESIS_HOME)

API = "/api/plugins/factonio"
INSERT = ("INSERT INTO events(id,stream,n,type,v,at,actor,cause,data) "
          "VALUES (?,?,(SELECT COUNT(*)+1 FROM events WHERE stream=?),'note.recorded',1,?,?,?,?)")
BARRIER = "hold" + "out"


def _client() -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from dashboard import plugin_api

    app = FastAPI()
    app.include_router(plugin_api.router, prefix=API)
    return TestClient(app)


def _row(row_id: str, ts: str, decision: str = "note", *, actor: str = "orchestrator", why: str = "w",
         evidence: Optional[dict[str, Any]] = None, result: str = "", workstream: Any = "", repo: str = "",
         card: str = "", phase: str = "build", supersedes: Optional[str] = None) -> tuple[Any, ...]:
    return (row_id, ts, workstream, repo, phase, card, actor, decision, why, json.dumps({"x": 1} if evidence is None else evidence),
            result, supersedes)


def _insert(rows: Iterable[tuple[Any, ...]]) -> None:
    """Use exact event times and raw (including hostile) payloads, before presentation scrubbing."""
    events.append("factory", lambda _: [])
    with closing(sqlite3.connect(events.ledger_path())) as conn, conn:
        for identity, at, name, repo, phase, card, actor, code, why, raw, result, parent in rows:
            stream = name or "factory"
            who = "owner" if actor in ("human", "cli") else "orchestrator" if actor == "orchestrator" else "worker"
            data = dict(code=code, repo=repo, phase=phase, card_id=card, text=why, evidence=json.loads(raw),
                        result=result, correction=bool(parent))
            conn.execute(INSERT, (_eid(identity), stream, stream, at, who, _eid(parent) if parent else None, json.dumps(data)))


def _eid(label: str) -> str:
    """Deterministic event identities for named fixtures; numeric suffixes retain their tie order."""
    import hashlib
    if label.startswith("e_"):
        return label
    suffix = label.removeprefix("d_")
    if len(suffix) <= 12 and all(c in "0123456789abcdef" for c in suffix):
        return "e_" + suffix.zfill(12)
    return "e_" + hashlib.sha256(label.encode()).hexdigest()[:12]


@contextlib.contextmanager
def _unlocked() -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(events.ledger_path())) as conn, conn:
        triggers = conn.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger'").fetchall()
        for name, _ in triggers:
            conn.execute(f'DROP TRIGGER "{name}"')
        try:
            yield conn
        finally:
            for _, sql in triggers:
                conn.execute(sql)


def _ts(n: int) -> str:
    return f"2026-12-{1 + n // 1440:02d}T{n // 60 % 24:02d}:{n % 60:02d}:00.000000Z"


def _register(slug: str, full: str, path: str) -> None:
    from factonio.config import config as cfg

    cfg.save_repos_store({slug: {"slug": slug, "repo": full, "full_name": full, "path": path}})


def _get(client: Any, query: str = "") -> Any:
    return client.get(f"{API}/v2/trail{query}")


MAX_PAGES = 500


def _next_cursor(cursor: Optional[str], body: dict[str, Any]) -> str:
    """``body``'s continuation cursor, which must be non-empty and strictly older than ``cursor`` (no stuck loop)."""
    nxt = body["next_cursor"]
    assert isinstance(nxt, str) and nxt, body
    assert cursor is None or ledger.decode_cursor(nxt) < ledger.decode_cursor(cursor), (cursor, nxt)
    return nxt


def _all_ids(client: Any, query: str = "", limit: int = 2) -> list[str]:
    ids: list[str] = []
    cursor: Optional[str] = None
    for _ in range(MAX_PAGES):
        sep = "&" if query else ""
        res = _get(client, f"?{query}{sep}limit={limit}" + (f"&before={cursor}" if cursor else ""))
        assert res.status_code == 200, res.text
        body = res.json()
        ids += [i["id"] for i in body["items"]]
        if not body["has_more"]:
            return ids
        cursor = _next_cursor(cursor, body)
    raise AssertionError(f"pagination did not end within {MAX_PAGES} pages")


def _assert_v2_error(case: unittest.TestCase, res: Any, status: int, code: str) -> None:
    case.assertEqual(res.status_code, status, res.text)
    body = res.json()
    case.assertEqual(set(body), {"detail"})
    case.assertEqual((set(body["detail"]), body["detail"]["code"]), ({"code", "message"}, code))


# --- pure core --------------------------------------------------------------------------------------------------


class TestOneWorkstreamsFlags(unittest.TestCase):
    """The audit rows one Workstream's read finds are the ones the audit of everything serves under its name."""

    ASKED = ("ws-a", "ws-b", "ws-c", "WS-A", "7", "1.5", "0", "inf", "Inf")

    def test_they_are_the_rows_the_whole_audit_serves_under_its_name(self):
        rng, seen = random.Random(909), 0
        for case in range(45):
            with self.subTest(case=case), isolated_hermes_home():
                events.append("factory", lambda _: [])
                pending: dict[str, set[str]] = {name: set() for name in self.ASKED}
                with closing(sqlite3.connect(events.ledger_path())) as conn, conn:
                    for n in range(60):
                        name = rng.choice(self.ASKED[:-1])
                        key, cause = _eid(f"d_{n}"), None
                        if pending[name] and rng.random() < 0.3:
                            cause = rng.choice(sorted(pending[name]))
                            pending[name].remove(cause)
                            kind, data = "action.settled", {"outcome": "done"}
                        else:
                            pending[name].add(key)
                            kind, data = "action.requested", {"kind": "audit_test", "phase": rng.choice(("build", "verify", "escape")),
                                                             "card_id": rng.choice(("t_1", "t_2")), "repo": rng.choice(("r", "s"))}
                        conn.execute(INSERT.replace("'note.recorded'", "?"),
                                     (key, name, name, kind, _ts(rng.randrange(30)), "system", cause, json.dumps(data)))
                whole = ledger.audit_by_workstream(ledger.flagged_on(None, {}))
                self.assertEqual(set(whole), {n for n, ids in pending.items() if ids})
                for name in self.ASKED:
                    own = ledger.flagged_on(None, {}, name)
                    self.assertEqual(own, whole.get(name, []), name)
                    self.assertEqual({r["id"] for r in own}, pending[name])
                    seen += len(own)
        self.assertGreater(seen, 200)

    def test_a_name_that_is_not_utf_8_text_fails_both_reads(self):
        for stored in (b"ws-\xff", b"\xff\x00bad"):
            with self.subTest(stored=stored), isolated_hermes_home():
                _insert([_row("d_1", _ts(1), "approve", phase="verify", workstream="ws-a")])
                with closing(sqlite3.connect(ledger.events.ledger_path())) as conn, conn:
                    conn.execute("INSERT INTO events(id,stream,n,type,v,at,actor,data) "
                                 "VALUES (?,CAST(? AS TEXT),1,'note.recorded',1,?,'owner',?)",
                                 (_eid("d_2"), stored, _ts(2), json.dumps({"text": "bad stream"})))
                for name in (None, "ws-a", "ws-b"):
                    with self.assertRaises(ledger.StoreUnavailableError):
                        ledger.flagged_on(None, {}, name)


class TestCursorAndQuery(unittest.TestCase):
    def test_cursor_round_trips_and_rejects_every_tampered_form(self):
        text = ledger.encode_cursor("2026-12-01T00:00:00.000000Z", "d_1")
        self.assertEqual(json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))),
                         {"v": 1, "ts": "2026-12-01T00:00:00.000000Z", "id": "d_1"})
        self.assertEqual(ledger.decode_cursor(text), ("2026-12-01T00:00:00.000000Z", "d_1"))

        def enc(obj: Any, **kw: Any) -> str:
            return base64.urlsafe_b64encode(json.dumps(obj, **kw).encode()).decode().rstrip("=")

        bad = [None, 1, "", "!!", text + "=", text[:-1] + ("A" if text[-1] != "A" else "B"), "x" * 2000,
               enc({"v": 1, "ts": "t"}), enc({"v": 2, "ts": "t", "id": "i"}), enc({"v": True, "ts": "t", "id": "i"}),
               enc({"v": 1, "ts": 1, "id": "i"}), enc({"v": 1, "ts": "t", "id": ""}), enc([1]),
               enc({"v": 1, "ts": "t", "id": "i", "x": 0}), enc({"ts": "t", "v": 1, "id": "i"}),
               enc({"v": 1, "ts": "t", "id": "i"}, separators=(", ", ": ")),
               base64.urlsafe_b64encode(b"\xff\xfe").decode().rstrip("=")]
        bad += [ledger.encode_cursor("\ud800", "i"), ledger.encode_cursor("t", "a\udfff")]  # lone surrogates
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                ledger.decode_cursor(value)

    def test_parse_query_defaults_bounds_and_dates(self):
        self.assertEqual(ledger.parse_query({}), ledger.LedgerQuery())
        self.assertEqual(ledger.parse_query({"limit": "1"}).limit, 1)
        self.assertEqual(ledger.parse_query({"limit": "200"}).limit, 200)
        day = ledger.parse_query({"since": "2026-12-05", "until": "2026-12-05"})
        self.assertEqual((day.since_ms, day.until_ms), (1796428800000, 1796428800000 + 86_400_000 - 1))
        at = ledger.parse_query({"since": "2026-12-05T10:00:00+01:00", "until": "2026-12-05T10:00:00.5Z"})
        self.assertEqual((at.since_ms, at.until_ms), (1796428800000 + 9 * 3_600_000, 1796428800000 + 36_000_500))
        naive = ledger.parse_query({"since": "2026-12-05T10:00"})
        self.assertEqual(naive.since_ms, 1796428800000 + 10 * 3_600_000)
        bad = [{"limit": v} for v in ("0", "201", "01", "1.0", " 5", "abc", "", "-1", "1e2")]
        bad += [{"preset": v} for v in ("", "All", "nope")] + [{"repo_scope": "mine"}]
        bad += [{"since": v} for v in ("yesterday", "2026-13-01", "2026-12-01T25:00", "", "1796428800")]
        bad += [{"since": "2026-12-06", "until": "2026-12-05"}, {"since": "2026-12-05T10:00:01Z",
                                                                 "until": "2026-12-05T10:00:00Z"}]
        bad += [{"workstream": v} for v in ("../x", "a/b", "", " ", BARRIER + "/case")]
        bad += [{"q": v} for v in ("", "   ", "a\x00b", "x" * 201)] + [{"repo": " "}, {"before": "nope"}, {"tenant": "x"}]
        for params in bad:
            with self.subTest(params=params), self.assertRaises(ValueError) as ctx:
                ledger.parse_query(params)
            for value in params.values():
                if len(value) > 3:
                    self.assertNotIn(value, str(ctx.exception))


class TestClassification(unittest.TestCase):
    def _item(self, code: str, actor: str = "human", evidence: Optional[dict[str, Any]] = None, **row: Any):
        base = {"id": "d_1", "ts": "2026-12-01T00:00:00.000000Z", "decision": code, "actor": actor,
                "evidence": evidence or {}, **row}
        return ledger.build_item(base, superseded_by=[], registered=["acme"], flags={})

    def test_kind_is_honoured_only_when_consistent_with_the_code(self):
        self.assertEqual(ledger.decision_kind("note", {"decision_kind": "note"}), "note")
        self.assertEqual(ledger.decision_kind("correction", {"decision_kind": "correction"}), "correction")
        self.assertEqual(ledger.decision_kind("override_gate", {"decision_kind": "override"}), "override")
        self.assertEqual(ledger.decision_kind("accept_risk", {"decision_kind": "override"}), "override")
        for code, evidence in (("accept_risk", {"decision_kind": "note"}), ("note", {"decision_kind": "correction"}),
                               ("note", {}), ("pivot", {"decision_kind": "override"}), ("note", None),
                               ("note", {"decision_kind": ["note"]})):
            with self.subTest(code=code, evidence=evidence):
                self.assertEqual(ledger.decision_kind(code, evidence), "decision")

    def test_importance_and_override_membership(self):
        note = self._item("note", evidence={"decision_kind": "note"})
        fix = self._item("correction", evidence={"decision_kind": "correction"})
        over = self._item("override_gate", evidence={"decision_kind": "override", "proof": "x"})
        spoof = self._item("accept_risk", evidence={"decision_kind": "note"})
        self.assertEqual([i["importance"] for i in (note, fix, over, spoof)], ["routine", "key", "attention",
                                                                                "attention"])
        self.assertEqual([i["kind"] for i in (note, fix, over, spoof)], ["note", "correction", "override",
                                                                          "decision"])
        overrides = ledger.LedgerQuery(preset="overrides")
        self.assertEqual([ledger.matches(i, overrides) for i in (note, fix, over, spoof)], [False, False, True, False])
        accepted = {"option": "accept_review"}
        self.assertTrue(ledger.is_override_row("decision.made", accepted))
        self.assertTrue(ledger.matches(self._item("decision.made", evidence=accepted), overrides))
        for option in ("take_back", "leave_review"):
            self.assertFalse(ledger.is_override_row("decision.made", {"option": option}))
        for code in ("override_x", "escaped_regression", "accept_risk"):
            self.assertFalse(ledger.is_override_row(code, {}), code)  # a name alone never enacts an override
        for code in ("note", "correction", "land_change", "approve_design"):
            self.assertFalse(ledger.is_override_row(code, {}), code)

    def test_item_shape_and_presets(self):
        item = self._item("merge_pr", actor="cli", result="merged", repo_slug="acme", workstream="ws",
                          evidence={"path": "/home/u/x", "n": 1})
        self.assertEqual((item["canonical_code"], item["label"], item["category"]), ("land_change", "Change landed",
                                                                                     "gate"))
        self.assertEqual((item["result_label"], item["result_tone"], item["actor_kind"]), ("Merged", "ok", "human"))
        self.assertEqual((item["repo"], item["repo_registered"], item["evidence"]), ("acme", True, {"path": "/home/u/x", "n": 1}))
        self.assertEqual((item["card_id"], item["supersedes_id"], item["ts_ms"]), (None, None, 1796083200000))
        self.assertIsNone(item["phase"])
        for stored, served in (("merge", "merge"), ("implement", "implement"), ("  ", None), (None, None)):
            self.assertEqual(self._item("note", phase=stored)["phase"], served, stored)
        cases = {"mine": True, "human": False, "merges": True, "flagged": False, "all": True}
        for preset, expected in cases.items():
            self.assertEqual(ledger.matches(item, ledger.LedgerQuery(preset=preset)), expected, preset)
        self.assertFalse(ledger.matches(self._item("note", actor="orchestrator"), ledger.LedgerQuery(preset="mine")))
        self.assertFalse(ledger.matches(self._item("pivot"), ledger.LedgerQuery(preset="human")))
        self.assertTrue(ledger.matches(self._item("decision.made", actor="owner"), ledger.LedgerQuery(preset="human")))

    def test_date_window_bounds_and_unparseable_timestamps(self):
        item, undated = self._item("pivot"), self._item("pivot", ts="not a time")
        at = item["ts_ms"]
        self.assertIsNone(undated["ts_ms"])
        for since, until, expected in ((None, None, [True, True]), (at, None, [True, False]),
                                       (None, at, [True, False]), (at + 1, None, [False, False]),
                                       (None, at - 1, [False, False]), (at, at, [True, False])):
            with self.subTest(since=since, until=until):
                query = ledger.LedgerQuery(since_ms=since, until_ms=until)
                self.assertEqual([ledger.matches(i, query) for i in (item, undated)], expected)

    def test_search_uses_taxonomy_codes_aliases_and_labels(self):
        gate, legacy, land = self._item("change_gate", "bot"), self._item("pr_gate", "bot"), self._item("land_change")
        for q, expected in (("merge gate", [True, True, False]), ("Merge_Gate", [True, True, False]),
                            ("pr gate", [True, True, False]), ("change-gate", [True, True, False]),
                            ("merge pr", [False, False, True]), ("change landed", [False, False, True]),
                            ("nothing here", [False, False, False]), ("---", [False, False, False]),
                            (" _ ", [False, False, False]), (BARRIER, [False, False, False])):
            with self.subTest(q=q):
                self.assertEqual([ledger.matches(i, ledger.LedgerQuery(q=q)) for i in (gate, legacy, land)], expected)

    def test_redact_host_paths_everywhere(self):
        value = {"why": "see /srv/co/app/x.py and /home/u/a, ~/b", "/srv/co/k": ["at /srv/co"], "n": 2}
        from factonio.foundation.private_text import for_reader, for_outside
        from factonio.foundation.vocabulary import WITHHELD_SENSITIVE as cut
        self.assertEqual(for_reader(value, ()), value)
        out = for_outside(value, (), ("/srv/co",))
        self.assertEqual(out, {"why": f"see {cut} and {cut} {cut}", f"{cut} 1": [f"at {cut}"], "n": 2})


# --- GET /v2/trail -----------------------------------------------------------------------------------------------


class TestPageHealth(unittest.TestCase):
    pages = ("/v2/trail", "/v2/workstreams", "/v2/inbox", "/v2/work/active", "/v2/work/all", "/v2/insights", "/trail/audit", "/status")

    def test_lost_ledger_gives_the_same_restore_instruction_everywhere(self):
        from factonio.ledger import store
        with isolated_hermes_home(stores=True):
            client = _client()
            _insert([_row("one", _ts(1))])
            self.assertTrue(store.save_backup(3, daily=False))
            events.ledger_path().unlink()
            with self.assertRaises(store.NotReady) as missing:
                store.require_ready()
            guide = str(missing.exception).removeprefix("state_unknown: ")
            self.assertIn("hermes factonio ledger restore", guide)
            scoped = client.get(API + "/status?workstream=good")
            self.assertEqual(scoped.status_code, 200)
            self.assertIsNone(scoped.json()["paused"])
            self.assertIn(guide, scoped.json()["pause_error"])
            for page in (*self.pages, "/v2/workstreams/good"):
                with self.subTest(page=page):
                    reply = client.get(API + page)
                    self.assertEqual(reply.status_code, 503)
                    self.assertIn(guide, reply.text)

    def test_a_damaged_board_is_not_called_a_damaged_record(self):
        from factonio.foundation.store_kanban import resolve_kanban_db_path
        from tests._promise_world import world
        with world() as w:
            w.start()
            board = resolve_kanban_db_path()
            for side in ("-wal", "-shm"):
                board.with_name(board.name + side).unlink(missing_ok=True)
            board.write_bytes(b"not a database" * 300)
            for page in ("/v2/workstreams", "/v2/inbox", "/v2/trail", "/v2/work/all"):
                with self.subTest(page=page):
                    status, body = w.api("GET", page)
                    self.assertEqual(status, 503)
                    self.assertIn("kanban.db", str(body))
                    self.assertNotIn("ledger.db", str(body))

    def test_one_unreadable_workstream_never_becomes_a_done_or_empty_one(self):
        from tests.test_v2_foundation import _card, _design_question
        for damage in ("{", "{}"):
            with self.subTest(damage=damage), isolated_hermes_home(stores=True) as home:
                client = _client()
                for name in ("good", "broken"):
                    _card(home, "t_" + name, name)
                    _design_question(name, "t_" + name)
                self.assertEqual(_get(client).status_code, 200)
                with _unlocked() as conn:
                    self.assertEqual(conn.execute("UPDATE events SET data=? WHERE stream='broken' AND n=2", (damage,)).rowcount, 1)
                events.append("good", lambda _: [events.New("note.recorded", "owner", {"text": "later"})])
                for page in (*self.pages, "/v2/workstreams", "/v2/trail"):
                    with self.subTest(page=page):
                        r = client.get(API + page)
                        self.assertEqual(r.status_code, 200, r.text[:200])
                        body = r.json()
                        self.assertEqual(body.pop("unreadable_workstreams", None), ["broken"])
                        self.assertTrue(body["incomplete"])
                        self.assertIn("broken", body.pop("warning"))
                        if page == "/trail/audit":
                            self.assertFalse(body["clean"])
                            self.assertEqual(body["inspected"], 3)
                        elif page not in ("/v2/insights", "/status"):
                            self.assertIn("good", str(body))
                            self.assertNotIn("broken", str(body))
                review = client.get(API + "/v2/work/done-review").json()
                self.assertIsNone(review["review"])
                self.assertIn("broken", review["disabled_reason"])
                self.assertEqual(client.get(API + "/v2/workstreams/good").status_code, 200)
                self.assertEqual(client.get(API + "/v2/workstreams/broken").status_code, 503)
                refusal = client.post(API + "/workstreams/broken/pause", json={"confirmed": True})
                self.assertEqual((refusal.status_code, refusal.json()["detail"]["blocked_by"]), (409, "state_unknown"))

    def test_unfiltered_history_rows_follow_the_watermark(self):
        from dashboard import plugin_api
        with isolated_hermes_home(stores=True):
            client = _client()
            _insert([_row("one", _ts(1))])
            page = plugin_api._projection_ledger
            with mock.patch.object(page, "_items", wraps=page._items) as builds:
                first = _get(client).json()
                self.assertEqual(_get(client).json(), first)
                self.assertEqual(builds.call_count, 2)  # a scenario change is not in the ledger watermark
                _insert([_row("two", _ts(2))])
                self.assertEqual(_get(client).json()["total_count"], 2)
                self.assertEqual(builds.call_count, 3)


class TestLedgerApi(unittest.TestCase):
    def test_absent_store_is_an_empty_page_and_is_never_created(self):
        with isolated_hermes_home(fresh=True):
            body = _get(_client()).json()
            self.assertEqual(body, {"items": [], "next_cursor": None, "has_more": False, "total_count": 0,
                                    "facets": {"by_category": {}, "by_repo": {}, "by_result_tone": {},
                                               "by_actor_kind": {}}, "evidence_draft": {"model_configured": False}})
            self.assertFalse(events.ledger_path().exists())
            events.ledger_path().parent.mkdir(parents=True)
            events.ledger_path().write_bytes(b"")
            _assert_v2_error(self, _get(_client()), 503, "store_unavailable")
            self.assertEqual(events.ledger_path().read_bytes(), b"")

    def test_pages_newest_first_with_ties_counts_and_facets(self):
        with isolated_hermes_home():
            _insert([_row("d_a", _ts(1)), _row("d_c", _ts(2), "change_gate", result="pass", repo="acme"),
                     _row("d_b", _ts(2), "land_change", result="merged", repo="acme"),
                     _row("d_d", _ts(3), "pivot", actor="human", repo="other")])
            client = _client()
            first = _get(client, "?limit=2").json()
            self.assertEqual([i["id"] for i in first["items"]], [_eid("d_d"), _eid("d_c")])
            self.assertEqual((first["has_more"], first["total_count"]), (True, 4))
            self.assertEqual(ledger.decode_cursor(first["next_cursor"]), (_ts(2), _eid("d_c")))
            self.assertEqual(first["facets"], {"by_category": {"human": 2, "gate": 2},
                                               "by_repo": {"acme": 2, "other": 1},
                                               "by_result_tone": {"muted": 2, "ok": 2},
                                               "by_actor_kind": {"human": 1, "system": 3}})
            second = _get(client, f"?limit=2&before={first['next_cursor']}").json()
            self.assertEqual(([i["id"] for i in second["items"]], second["has_more"], second["next_cursor"]),
                             ([_eid("d_b"), _eid("d_a")], False, None))
            self.assertEqual(_all_ids(client, limit=1), [_eid(i) for i in ("d_d", "d_c", "d_b", "d_a")])
            self.assertEqual(_get(client).json()["next_cursor"], None)

    def test_filters_presets_repo_scope_dates_and_search(self):
        with isolated_hermes_home():
            _register("acme", "acme/app", "/srv/checkouts/acme")
            _insert([
                _row("d_1", _ts(1), "change_gate", repo="acme", workstream="ws-a"),
                _row("d_2", _ts(2), "pr_gate", repo="loose"),
                _row("d_3", _ts(3), "merge_pr", actor="cli", repo="acme", result="merged"),
                _row("d_4", _ts(4), "override_gate", actor="human", evidence={"decision_kind": "override", "pr": 1}),
                _row("d_5", _ts(5), "note", actor="human", evidence={"decision_kind": "note"}, workstream="ws-a"),
                _row("d_6", "2026-12-03T00:00:00.000000Z", "pivot", actor="human", why="", evidence={}),
            ])
            client = _client()
            cases = {
                "": ["d_6", "d_5", "d_4", "d_3", "d_2", "d_1"], "preset=mine": ["d_6", "d_5", "d_4", "d_3"],
                "preset=human": [], "preset=merges": ["d_3"], "preset=overrides": ["d_4"],
                "preset=flagged": ["d_6", "d_4"], "repo=acme": ["d_3", "d_1"], "repo=acme/app": ["d_3", "d_1"],
                "repo_scope=registered": ["d_3", "d_1"], "repo_scope=other": ["d_6", "d_5", "d_4", "d_2"],
                "workstream=ws-a": ["d_5", "d_1"], "q=merge%20gate": ["d_2", "d_1"], "q=MERGE_PR": ["d_3"],
                "since=2026-12-02": ["d_6"], "until=2026-12-01": ["d_5", "d_4", "d_3", "d_2", "d_1"],
                f"since={_ts(2).replace(':', '%3A')}&until={_ts(4).replace(':', '%3A')}": ["d_4", "d_3", "d_2"],
                "preset=human&q=gate": [], "preset=mine&q=gate": ["d_4"],
            }
            for query, labels in cases.items():
                expected = [_eid(label) for label in labels]
                with self.subTest(query=query):
                    body = _get(client, f"?{query}").json()
                    self.assertEqual([i["id"] for i in body["items"]], expected)
                    self.assertEqual(body["total_count"], len(expected))
                    self.assertEqual(_all_ids(client, query, limit=1), expected)
            items = _get(client).json()["items"]
            flagged = {i["id"]: i["flag_kinds"] for i in items if i["flagged"]}
            self.assertEqual(flagged, {_eid("d_6"): ["missing_evidence"], _eid("d_4"): ["weak_evidence"]})
            self.assertEqual({i["id"]: i["finding_resolution"] for i in items if i["finding_resolution"]},
                             {_eid("d_6"): "correction", _eid("d_4"): "note_only"})
            pending = events.append("ws-a", lambda _: [events.New("action.requested", "system", {"kind": "audit_test"})])[0]
            self.assertEqual(_all_ids(client, "preset=flagged"), [pending.id, _eid("d_6"), _eid("d_4")])
            finding = _get(client, "?preset=flagged").json()["items"][0]
            self.assertEqual((finding["flag_kinds"], finding["finding_resolution"]), (["unsettled_action"], "note_only"))

    def test_unit_filter_keeps_the_units_card_and_evidence_rows_and_pages_only_them(self):
        from tests.test_merged_pr_unit_settlement import _insert_cards

        unit = "pr:omnim-ai/factonio#152"
        with isolated_hermes_home() as home:
            pr = {"repo": "omnim-ai/factonio", "pr_number": 152}
            _insert_cards(home / "kanban.db", "ws-u", [
                {"id": "t_i", "title": "[build] U1", "status": "done", "skill": "factonio:build", "offset": 0,
                 "meta": pr},
                {"id": "t_c", "title": "[verify:code] #152", "status": "done", "skill": "factonio:verify-code",
                 "offset": 10, "meta": {"verdict": "pass"}},
                {"id": "t_x", "title": "[build] U2", "status": "done", "skill": "factonio:build", "offset": 20,
                 "meta": {"repo": "omnim-ai/factonio", "pr_number": 153}},
            ], links=[("t_i", "t_c")])
            _insert([_row("d_1", _ts(1), card="t_i", workstream="ws-u"), _row("d_2", _ts(2), workstream="ws-u"),
                     _row("d_3", _ts(3), card="t_c", workstream="ws-u"), _row("d_4", _ts(4), card="t_x", workstream="ws-u"),
                     _row("d_5", _ts(5), workstream="ws-u", evidence={"unit": unit}),
                     _row("d_6", _ts(6), card="t_i", workstream="ws-other"),
                     _row("d_7", _ts(7), card="t_x", workstream="ws-u"), _row("d_8", _ts(8), workstream="ws-u")])
            client = _client()
            query = f"workstream=ws-u&unit={unit.replace('#', '%23')}"
            body = _get(client, f"?{query}").json()
            self.assertEqual(([i["id"] for i in body["items"]], body["total_count"]), ([_eid("d_5"), _eid("d_3"), _eid("d_1")], 3))
            first = _get(client, f"?{query}&limit=2").json()
            self.assertEqual(([i["id"] for i in first["items"]], first["has_more"]), ([_eid("d_5"), _eid("d_3")], True))
            last = _get(client, f"?{query}&limit=2&before={first['next_cursor']}").json()
            self.assertEqual(([i["id"] for i in last["items"]], last["has_more"], last["next_cursor"]),
                             ([_eid("d_1")], False, None))
            exact = _get(client, f"?{query}&limit=3").json()  # no non-matching row past the page makes has_more true
            self.assertEqual((len(exact["items"]), exact["has_more"], exact["next_cursor"]), (3, False, None))
            self.assertEqual(_all_ids(client, query, limit=1), [_eid("d_5"), _eid("d_3"), _eid("d_1")])
            self.assertEqual(_all_ids(client, "workstream=ws-u&unit=pr%3Aomnim-ai%2Ffactonio%23153", limit=1),
                             [_eid("d_7"), _eid("d_4")])
            for other in ("workstream=ws-u&unit=pr%3Anope%231", f"workstream=ws-none&unit={unit.replace('#', '%23')}"):
                with self.subTest(query=other):
                    res = _get(client, f"?{other}")
                    self.assertEqual((res.status_code, res.json()["items"], res.json()["total_count"]), (200, [], 0))
            (home / "plugin-data" / "factonio" / "repos.json").write_text("{", encoding="utf-8")
            _assert_v2_error(self, _get(client, f"?{query}"), 503, "store_unavailable")

    def test_invalid_queries_are_v2_422s(self):
        with isolated_hermes_home():
            client = _client()
            for query in ("?limit=0", "?limit=201", "?limit=true", "?before=abc", "?preset=x", "?since=2026-12-02&"
                          "until=2026-12-01", "?q=", "?bogus=1", "?limit=1&limit=2", "?workstream=..",
                          "?repo_scope=everything", "?unit=pr%3Aa%231", "?workstream=ws-a&unit=",
                          "?workstream=ws-a&unit=%20%20", f"?workstream=ws-a&unit={'u' * 201}",
                          "?workstream=ws-a&unit=a%00b", "?workstream=ws-a&unit=x&unit=y"):
                with self.subTest(query=query):
                    _assert_v2_error(self, _get(client, query), 422, "invalid_request")

    def test_unreadable_stores_are_503(self):
        with isolated_hermes_home(fresh=True) as home:
            client = _client()
            path = events.ledger_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.mkdir()
            _assert_v2_error(self, _get(client), 503, "store_unavailable")
            path.rmdir()
            path.write_bytes(b"not a database" * 100)
            _assert_v2_error(self, _get(client), 503, "store_unavailable")
            path.unlink()
            (home / "plugin-data" / "factonio" / "repos.json").write_text("{", encoding="utf-8")
            _assert_v2_error(self, _get(client), 503, "store_unavailable")

    def test_terminal_controls_are_stripped_and_redacted_repos_are_summed(self):
        with isolated_hermes_home():
            _insert([_row("d_1", _ts(1), "pivot", repo="/home/a", why="\x1b[31mred\x1b[0m\r",
                          evidence={"log": "\x1b[1mbold\x1b[0m", "\x1b[2Jk": ["\x9b1mx\x07"]}),
                     _row("d_2", _ts(2), repo="/home/b"), _row("d_3", _ts(3), repo="/home/b")])
            client = _client()
            res = _get(client)
            body = res.json()
            self.assertEqual((body["facets"]["by_repo"], body["total_count"]), ({"/home/a": 1, "/home/b": 2}, 3))
            item = next(i for i in body["items"] if i["id"] == _eid("d_1"))
            self.assertEqual((item["why"], item["evidence"], item["repo"]), ("red", {"log": "bold", "k": ["x"]},
                                                                             "/home/a"))
            self.assertNotRegex(res.text, r"\\u00(?:1b|9b|07|0d)")
            for cursor in (ledger.encode_cursor("\ud800", "d_1"), ledger.encode_cursor(_ts(9), "d_\udfff")):
                _assert_v2_error(self, _get(client, f"?before={cursor}"), 422, "invalid_request")

    def test_search_is_no_oracle_for_withheld_text(self):
        with isolated_hermes_home():
            _insert([_row("d_1", _ts(1), "pivot", actor="human", why=f"{BARRIER}/case token zz9 seen",
                          evidence={"msg": "at /home/u/secretdir"}, card="t_one"),
                     _row("d_2", _ts(2), "pivot", actor="human", why="at /home/u/secretdir and [path]", repo="/home/q")])
            client = _client()
            for q in ("secretdir", "/home/u"):
                self.assertEqual(_all_ids(client, f"q={q}", limit=1), [_eid("d_2")])  # evidence is not indexed
            for q in (BARRIER, BARRIER.upper(), "zz9", "token", "path", "redacted", "---", "x"):
                with self.subTest(q=q):
                    body = _get(client, f"?q={q}").json()
                    self.assertEqual((body["items"], body["total_count"], body["facets"]["by_repo"]), ([], 0, {}))
            self.assertEqual(_all_ids(client, "q=pivot", limit=1), [_eid("d_2"), _eid("d_1")])

    def test_audit_flags_follow_an_in_place_rewrite(self):
        with isolated_hermes_home():
            first = events.append("ws-a", lambda _: [events.New("action.requested", "system", {"kind": "audit_test"})])[0]
            client = _client()
            self.assertEqual(_all_ids(client, "preset=flagged"), [first.id])
            with _unlocked() as conn:
                conn.execute("UPDATE events SET id=? WHERE id=?", (_eid("d_9"), first.id))
            self.assertEqual(_all_ids(client, "preset=flagged"), [_eid("d_9")])

    def test_gets_are_read_only(self):
        with isolated_hermes_home():
            _insert([_row("d_1", _ts(1), why="")])
            client = _client()
            before = events.ledger_path().read_bytes()
            for query in ("", "?preset=flagged", "?q=note&limit=1", "?repo_scope=other"):
                self.assertEqual(_get(client, query).status_code, 200)
            self.assertEqual(events.ledger_path().read_bytes(), before)

    def test_barrier_terms_and_host_paths_never_leave(self):
        with isolated_hermes_home() as home:
            checkout = "/srv/checkouts/acme"
            _register("acme", "acme/app", checkout)
            _insert([
                _row("d_1", _ts(1), "pivot", actor="human", repo="acme", card=f"t_{BARRIER}",
                     why=f"read {BARRIER}/s.md at {home}/runs/x and {checkout}/src, ~/notes and /home/u/y",
                     evidence={f"{BARRIER}_key": 1, "file": f"{home}/x", "msg": f"see {checkout}/a", "ok": "fine"}),
                _row("d_2", _ts(2), f"{BARRIER.upper()}_peek", actor="human", workstream="ws"),
            ])
            client = _client()
            text = "\n".join(_get(client, q).text for q in ("", "?q=pivot", "?preset=human&limit=1"))
            for needle in (f"{BARRIER}/", "s.md", "~/notes", "/home/u/y", f"{checkout}/src"):
                self.assertNotIn(needle, text)
            item = _get(client, "?q=pivot").json()["items"][0]
            self.assertEqual(item["evidence"], {f"{BARRIER}_key": 1, "file": f"{home}/x", "msg": f"see {checkout}/a", "ok": "fine"})


# --- POST /v2/trail/decisions ------------------------------------------------------------------------------------


def _post(client: Any, body: Any, **headers: str) -> Any:
    return client.post(f"{API}/v2/trail/decisions", json=body, headers=headers)


NOTE = {"kind": "note", "phase": "build", "why": "checkpoint", "confirmed": True}


def _count() -> int:
    if not events.ledger_path().exists():
        return 0
    with closing(sqlite3.connect(events.ledger_path())) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])


class TestDecisionsApi(unittest.TestCase):
    def test_every_code_the_page_shows_can_be_overridden(self):
        """The page offers ``override_<code>`` of the row it is opened from."""
        from factonio import ledger
        from factonio.projections import taxonomy

        codes = {t.code for t in taxonomy.DECISION_TYPES} | {taxonomy.canonical_code(t) for t in ledger.TYPES}
        with isolated_hermes_home():
            client = _client()
            for code in sorted(codes):
                with self.subTest(code=code):
                    res = _post(client, {**NOTE, "kind": "override", "decision": f"override_{code}", "phase": "merge", "evidence": {"reason": "flaky CI"}})
                    self.assertEqual(res.status_code, 201, res.text)
                    row = res.json()["decision"]
                    self.assertEqual((row["kind"], row["importance"], "." in row["label"]), ("override", "attention", False))

    def test_note_correction_and_override_are_recorded_with_their_kind(self):
        with isolated_hermes_home():
            client = _client()
            note = _post(client, {**NOTE, "workstream": "ws-a", "repo": "acme", "evidence": {"skip_tests": True}})
            self.assertEqual(note.status_code, 201, note.text)
            body = note.json()
            self.assertEqual((body["ok"], body["replayed"]), (True, False))
            item = body["decision"]
            self.assertEqual((item["code"], item["kind"], item["actor"], item["importance"], item["flagged"]),
                             ("note", "note", "owner", "routine", False))
            self.assertEqual(item["evidence"], {"decision_kind": "note", "skip_tests": True})
            over = _post(client, {**NOTE, "kind": "override", "decision": "override_gate", "phase": "merge",
                                  "evidence": {"reason": "flaky CI"}})
            self.assertEqual(over.status_code, 201, over.text)
            self.assertEqual((over.json()["decision"]["kind"], over.json()["decision"]["importance"]),
                             ("override", "attention"))
            self.assertEqual(over.json()["decision"]["flag_kinds"], ["weak_evidence"])  # no supporting artifact
            fix = _post(client, {**NOTE, "kind": "correction", "workstream": "ws-a", "supersedes_id": item["id"], "phase": "verify",
                                 "why": "corrected"})
            self.assertEqual(fix.status_code, 201, fix.text)
            self.assertEqual((fix.json()["decision"]["code"], fix.json()["decision"]["importance"]),
                             ("correction", "key"))
            listed = {i["id"]: i for i in _get(client).json()["items"]}
            self.assertEqual(listed[item["id"]]["superseded_by"], [fix.json()["decision"]["id"]])
            self.assertEqual([i["kind"] for i in _get(client, "?preset=overrides").json()["items"]], ["override"])
            _assert_v2_error(self, _post(client, {**NOTE, "kind": "correction",
                                                  "supersedes_id": over.json()["decision"]["id"]}), 409, "conflict")
            _assert_v2_error(self, _post(client, {**NOTE, "kind": "correction", "supersedes_id": "d_missing"}),
                             404, "not_found")
            self.assertEqual(_count(), 3)

    def test_invalid_bodies_are_strict_422s_and_write_nothing(self):
        with isolated_hermes_home():
            client = _client()
            override = {**NOTE, "kind": "override", "decision": "accept_risk", "evidence": {"proof": "x"}}
            bad = [
                None, [], "note", {}, {**NOTE, "kind": "Note"}, {**NOTE, "kind": True}, {**NOTE, "confirmed": "true"},
                {**NOTE, "confirmed": 1}, {k: v for k, v in NOTE.items() if k != "confirmed"}, {**NOTE, "why": " "},
                {**NOTE, "why": 1}, {**NOTE, "why": None}, {**NOTE, "phase": "Build"}, {**NOTE, "phase": "implement"},
                {**NOTE, "decision": "note"}, {**NOTE, "actor": "human"}, {**NOTE, "bogus": 1},
                {**NOTE, "workstream": "../x"}, {**NOTE, "repo": ""}, {**NOTE, "card_id": 7}, {**NOTE, "result": False},
                {**NOTE, "evidence": []}, {**NOTE, "evidence": {"decision_kind": "override"}},
                {**NOTE, "evidence": "x"}, {**NOTE, "evidence": {"big": "x" * 17000}},
                {**NOTE, "supersedes_id": "d_1"}, {**NOTE, "kind": "correction"},
                {**NOTE, "kind": "correction", "decision": "correction", "supersedes_id": "d_1"},
                {**override, "decision": "pivot"}, {**override, "decision": "Override_x"},
                {**override, "decision": "override_"}, {**override, "decision": " accept_risk"},
                {k: v for k, v in override.items() if k != "decision"}, {**override, "evidence": {}},
                {**override, "evidence": {"a": None, "b": " ", "c": [], "d": {}}}, {**NOTE, "idempotency_key": "a b"},
                {**NOTE, "idempotency_key": 5}, {**override, "evidence": {f"{BARRIER}_notes": ""}},
                {**override, "evidence": {"x": {f"{BARRIER}_notes": None}}},
                {**override, "decision": f"override_{BARRIER}/gate"},
            ]
            for body in bad:
                with self.subTest(body=body):
                    _assert_v2_error(self, _post(client, body), 422, "invalid_request")
            _assert_v2_error(self, _post(client, {**NOTE, "idempotency_key": "k1"}, **{"Idempotency-Key": "k2"}), 422,
                             "invalid_request")
            self.assertEqual(_count(), 0)

    def test_override_accepts_ordinary_holdout_words(self):
        with isolated_hermes_home():
            client = _client()
            for evidence in ({f"{BARRIER}_notes": "only this"}, {"x": {f"{BARRIER}_notes": "nested"}}):
                response = _post(client, {**NOTE, "kind": "override", "decision": f"override_{BARRIER}_gate", "evidence": evidence})
                self.assertEqual(response.status_code, 201, response.text)
                self.assertIn("holdout_notes", response.text)

    def test_raw_bodies_that_are_not_utf8_json_objects_are_v2_422s(self):
        with isolated_hermes_home():
            client, url = _client(), f"{API}/v2/trail/decisions"
            note = json.dumps(NOTE).encode()
            json_ct = {"Content-Type": "application/json"}
            for raw, headers in ((b"{", json_ct), (b"\xff", json_ct), (b'{"kind": "note"', {}), (b"\xff", {}),
                                 (b"[1, 2", {"Content-Type": "application/problem+json"}), (b"", json_ct),
                                 (note, {"Content-Type": "text/plain"}), ("\ufeff".encode() + note, json_ct)):
                with self.subTest(raw=raw, headers=headers):
                    _assert_v2_error(self, client.post(url, content=raw, headers=headers), 422, "invalid_request")
            self.assertEqual(_count(), 0)
            ok = client.post(url, content=note, headers={"Content-Type": "application/json; charset=utf-8"})
            self.assertEqual(ok.status_code, 201, ok.text)
            self.assertEqual(_count(), 1)

    def test_terminal_controls_never_leave_a_post_response(self):
        with isolated_hermes_home():
            res = _post(_client(), {**NOTE, "evidence": {"log": "\x1b[31mred\x1b[0m", "\x1b[1mkey": "v"}})
            self.assertEqual(res.status_code, 201, res.text)
            self.assertEqual(res.json()["decision"]["evidence"], {"decision_kind": "note", "log": "red", "key": "v"})
            self.assertNotIn("\\u001b", res.text)

    def test_overrides_are_owner_only_but_notes_are_not(self):
        from dashboard import plugin_api

        with isolated_hermes_home(), mock.patch.object(plugin_api._config, "is_worker_profile", return_value=True):
            client = _client()
            res = _post(client, {**NOTE, "kind": "override", "decision": "override_gate", "evidence": {"pr": 1}})
            _assert_v2_error(self, res, 403, "forbidden")
            _assert_v2_error(self, _post(client, {"kind": "override"}), 403, "forbidden")
            self.assertEqual(_post(client, NOTE).status_code, 201)
            self.assertEqual(_count(), 1)

    def test_overrides_are_refused_from_every_worker_origin(self):
        with isolated_hermes_home():
            client = _client()
            for kind in WORKER_ORIGINS:
                with self.subTest(origin=kind), worker_origin(kind):
                    _assert_v2_error(self, _post(client, {"kind": "override"}), 403, "forbidden")
            self.assertEqual(_count(), 0)

    def test_items_carry_the_stored_phase_and_taxonomy_lists_exactly_the_accepted_phases(self):
        with isolated_hermes_home():
            client = _client()
            phases = client.get(f"{API}/v2/meta/taxonomy").json()["phases"]
            self.assertEqual([p["label"] for p in phases], [p["code"].title() for p in phases])
            for phase in [p["code"] for p in phases]:
                with self.subTest(phase=phase):
                    res = _post(client, {**NOTE, "phase": phase})
                    self.assertEqual((res.status_code, res.json()["decision"]["phase"]), (201, phase), res.text)
            for bad in ("implement", "Build", " build", "unknown", ""):
                with self.subTest(bad=bad):
                    _assert_v2_error(self, _post(client, {**NOTE, "phase": bad}), 422, "invalid_request")
            _insert([_row("d_legacy", _ts(1), phase="implement"), _row("d_blank", _ts(2), phase="")])
            listed = {i["id"]: i["phase"] for i in _get(client, "?preset=all&limit=200").json()["items"]}
        self.assertEqual(len(listed), len(phases) + 2)
        self.assertEqual((listed[_eid("d_legacy")], listed[_eid("d_blank")]), ("implement", None))

    def test_idempotency_matches_v1(self):
        with isolated_hermes_home():
            client = _client()
            first = _post(client, {**NOTE, "idempotency_key": "k-1"})
            self.assertEqual(first.status_code, 201)
            again = _post(client, NOTE, **{"Idempotency-Key": "k-1"})
            self.assertEqual((again.status_code, again.json()["replayed"]), (200, True))
            self.assertEqual(again.json()["decision"]["id"], first.json()["decision"]["id"])
            _assert_v2_error(self, _post(client, {**NOTE, "why": "other", "idempotency_key": "k-1"}), 409, "conflict")
            _assert_v2_error(self, _post(client, {**NOTE, "kind": "override", "decision": "accept_risk",
                                                  "evidence": {"p": 1}, "idempotency_key": "k-1"}), 409, "conflict")
            self.assertEqual(_count(), 1)

    def test_unwritable_store_and_corrupt_registry_are_503(self):
        with isolated_hermes_home(fresh=True) as home:
            client = _client()
            (home / "plugin-data" / "factonio").mkdir(parents=True, exist_ok=True)
            (home / "plugin-data" / "factonio" / "repos.json").write_text("[", encoding="utf-8")
            _assert_v2_error(self, _post(client, NOTE), 503, "store_unavailable")
            (home / "plugin-data" / "factonio" / "repos.json").unlink()
            events.ledger_path().mkdir()
            _assert_v2_error(self, _post(client, NOTE), 503, "store_unavailable")
            fix = {**NOTE, "kind": "correction", "supersedes_id": "d_1"}
            _assert_v2_error(self, _post(client, fix), 503, "store_unavailable")
            events.ledger_path().rmdir()
            events.ledger_path().write_bytes(b"not a database" * 100)
            _assert_v2_error(self, _post(client, fix), 503, "store_unavailable")

    def test_appending_a_v2_decision_is_a_change_feed_event(self):
        with isolated_hermes_home():
            client = _client()
            cursor = client.get(f"{API}/v2/events").json()["cursor"]
            self.assertEqual(_post(client, {**NOTE, "workstream": "ws-a"}).status_code, 201)
            entities = {(e["entity"], e["id"]) for e in client.get(f"{API}/v2/events?since={cursor}").json()["events"]}
            self.assertTrue({("trail", "*"), ("workstream", "ws-a")} <= entities, entities)


# --- kind-aware audit ---------------------------------------------------------------------------------------------


DEEP_EVIDENCE = "[" * 1100 + "0" + "]" * 1100  # valid JSON; whether the C decoder accepts this depth is per-runtime
_REAL_LOADS = json.loads


@contextlib.contextmanager
def undecodable(payload: str) -> Iterator[list[int]]:
    """Every `json.loads` (production reads the shared `json` module at call time) raises RecursionError for exactly
    ``payload``, as a decoder past its nesting limit does, and delegates any other input; yields ``[attempts]``."""
    attempts = [0]

    def loads(s: Any, *args: Any, **kwargs: Any) -> Any:
        if s == payload:
            attempts[0] += 1
            raise RecursionError("maximum recursion depth exceeded while decoding a JSON array")
        return _REAL_LOADS(s, *args, **kwargs)

    with mock.patch.object(json, "loads", loads):
        yield attempts


class TestKindAwareAudit(unittest.TestCase):
    """`trail --audit` never flags a `note` / `correction` written with its own `decision_kind`; legacy rows (and
    rows whose kind does not match their code) are audited exactly as before."""

    def _findings(self) -> dict[str, set[str]]:
        from factonio import trail

        out: dict[str, set[str]] = {}
        for f in trail.audit_trail_evidence()["findings"]:
            out.setdefault(f["decision_id"], set()).add(f["kind"])
        return out

    def test_notes_and_corrections_are_non_enacting(self):
        with isolated_hermes_home():
            _insert([
                _row("d_x", _ts(0), "pivot", actor="human", why="", evidence={}),
                _row("d_n", _ts(1), "note", actor="human", why="", phase="verify", result="blocked",
                     evidence={"decision_kind": "note", "skip_tests": True}),
                _row("d_c", _ts(2), "correction", actor="human", why="lower the threshold", phase="merge",
                     evidence={"decision_kind": "correction"}, supersedes="d_x"),
                _row("d_legacy", _ts(3), "note", actor="human", why="", phase="verify", evidence={}),
                _row("d_spoof", _ts(4), "override_gate", actor="human", why="skip tests", phase="merge",
                     evidence={"decision_kind": "note"}),
                _row("d_case", _ts(5), "Note", actor="human", why="", evidence={"decision_kind": "Note"}),
                _row("d_empty", _ts(6), "pivot", actor="human", why="a real reason", evidence={}),
            ])
            found = self._findings()
        self.assertNotIn(_eid("d_n"), found)
        self.assertNotIn(_eid("d_c"), found)
        self.assertNotIn(_eid("d_x"), found)  # superseded by the correction
        self.assertEqual(found[_eid("d_legacy")], {"missing_evidence", "weak_evidence"})
        self.assertEqual(found[_eid("d_spoof")], {"weak_evidence", "gate_loosening"})
        self.assertIn("missing_evidence", found[_eid("d_case")])
        self.assertEqual(found[_eid("d_empty")], {"missing_evidence"})

    def test_v2_posted_rows_produce_no_findings(self):
        from factonio import trail

        with isolated_hermes_home():
            client = _client()
            note = _post(client, {**NOTE, "phase": "verify", "result": "blocked", "why": "skip tests here"})
            target = _post(client, {**NOTE, "kind": "override", "decision": "override_gate", "evidence": {"p": 1}})
            pivot = trail.log_decision("pivot", phase="verify", actor="human", why="w", evidence={})
            fix = _post(client, {**NOTE, "kind": "correction", "supersedes_id": pivot["id"], "phase": "merge"})
            self.assertEqual([r.status_code for r in (note, target, fix)], [201, 201, 201])
            found = self._findings()
        self.assertEqual(set(found), {target.json()["decision"]["id"]})

    def test_unreadable_active_or_superseded_events_are_never_a_clean_audit(self):
        from factonio import trail

        for damaged in ("d_old", "d_gate"):
            with self.subTest(damaged=damaged), isolated_hermes_home():
                _insert([_row("d_old", _ts(0), "pivot", phase="merge", workstream="w"),
                         _row("d_fix", _ts(1), "correction", phase="merge", workstream="w",
                              evidence={"decision_kind": "correction"}, supersedes="d_old"),
                         _row("d_gate", _ts(2), "override_gate", why="skip tests", phase="merge", workstream="w")])
                for filters in ({}, {"workstream": "w"}, {"phase": "merge"}):
                    audit = trail.audit_trail_evidence(**filters)
                    self.assertEqual((audit["ok"], audit["inspected"], audit["active_inspected"]), (True, 3, 2))
                with _unlocked() as conn:
                    conn.execute("UPDATE events SET data=? WHERE id=?", (DEEP_EVIDENCE, _eid(damaged)))
                with undecodable(DEEP_EVIDENCE) as attempts:
                    for filters in ({}, {"workstream": "w"}, {"phase": "merge"}):
                        audit = trail.audit_trail_evidence(**filters)
                        self.assertEqual((audit["ok"], audit["clean"], audit["counts"]["damaged_record"]), (False, False, 1))
                    self.assertEqual(attempts, [3])
                _assert_v2_error(self, _get(_client()), 503, "store_unavailable")


# --- keyset reachability under concurrent appends ---------------------------------------------------------------


def _walk_with_appends(case: unittest.TestCase, initial: list[tuple[int, str]], appends: list[list[tuple[int, str]]],
                       limit: int, query: str = "") -> None:
    """Page ``initial`` rows while appending ``appends[i]`` before page ``i + 1``: every initial row is visited
    exactly once, newest first."""
    with isolated_hermes_home():
        _insert(_row(i, _ts(t)) for t, i in initial)
        client = _client()
        seen: list[tuple[str, str]] = []
        cursor: Optional[str] = None
        step = 0
        for _ in range(MAX_PAGES):
            res = _get(client, f"?limit={limit}{query}" + (f"&before={cursor}" if cursor else ""))
            case.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            seen += [(i["ts"], i["id"]) for i in body["items"]]
            if step < len(appends):
                _insert(_row(i, _ts(t)) for t, i in appends[step])
                step += 1
            if not body["has_more"]:
                break
            cursor = _next_cursor(cursor, body)
        else:
            case.fail(f"pagination did not end within {MAX_PAGES} pages")
    expected = sorted(((_ts(t), _eid(i)) for t, i in initial), reverse=True)
    case.assertEqual(len(seen), len(set(seen)))
    case.assertEqual([s for s in seen if s in set(expected)], expected)


class TestKeysetReachability(unittest.TestCase):
    def test_seeded_random_walks(self):
        rng = random.Random(20261209)
        for trial in range(6):
            with self.subTest(trial=trial):
                n = rng.randint(0, 12)
                initial = [(rng.randint(0, 5), f"d_{trial}_{k:02d}") for k in range(n)]
                appends = [[(rng.randint(10, 20), f"d_new_{trial}_{s}_{k}") for k in range(rng.randint(0, 3))]
                           for s in range(4)]
                _walk_with_appends(self, initial, appends, rng.randint(1, 4))

    if given is not None:
        @settings(max_examples=25, deadline=None, suppress_health_check=list(HealthCheck))
        @given(
            initial=st.lists(st.tuples(st.integers(0, 6), st.from_regex(r"d_[a-f0-9]{4}", fullmatch=True)),
                             max_size=10, unique_by=lambda r: r[1]),
            appends=st.lists(st.lists(st.tuples(st.integers(7, 20), st.from_regex(r"n_[a-f0-9]{4}", fullmatch=True)),
                                      max_size=3, unique_by=lambda r: r[1]), max_size=4),
            limit=st.integers(1, 5),
        )
        def test_property_every_row_exactly_once_under_appends(self, initial, appends, limit):
            ids = [i for batch in appends for _, i in batch]
            if len(ids) == len(set(ids)):
                _walk_with_appends(self, initial, appends, limit)


# --- preset / search / idempotency / barrier properties -----------------------------------------------------------

# code -> (canonical land_change, override row) for the generated pool; kinds come from `evidence.decision_kind`.
CODES = {"change_gate": (False, False), "pr_gate": (False, False), "merge_pr": (True, False),
         "land_change": (True, False), "note": (False, False), "correction": (False, False),
         "accept_risk": (False, True), "override_gate": (False, True), "pivot": (False, False)}
QUERIES = ("", "preset=mine", "preset=human", "preset=merges", "preset=overrides", "preset=flagged", "q=merge%20gate",
           "q=note", "repo_scope=registered", "repo_scope=other", "preset=human&q=gate", "workstream=ws-a")


def _generated_rows(spec: list[tuple[int, str, str, bool, str, str]]) -> list[tuple[Any, ...]]:
    rows = []
    for n, (t, code, actor, tagged, repo, ws) in enumerate(spec):
        kind = {"note": "note", "correction": "correction"}.get(code, "override" if CODES[code][1] else None)
        evidence = {"decision_kind": kind, "pr": n} if tagged and kind else {"pr": n}
        rows.append(_row(f"d_{n:03d}", _ts(t), code, actor=actor, evidence=evidence, repo=repo, workstream=ws,
                         phase="design"))
    return rows


def _check_filters(case: unittest.TestCase, spec: list[tuple[int, str, str, bool, str, str]], limit: int) -> None:
    with isolated_hermes_home():
        _register("acme", "acme/app", "/srv/acme")
        if spec:
            _insert(_generated_rows(spec))
        client = _client()
        everything = {i["id"]: i for i in _get(client, "?limit=200").json()["items"]}
        for query in QUERIES:
            full = _get(client, f"?{query}&limit=200" if query else "?limit=200").json()
            ids = [i["id"] for i in full["items"]]
            case.assertEqual(_all_ids(client, query, limit), ids, query)
            case.assertEqual(full["total_count"], len(ids), query)
            case.assertEqual(sum(full["facets"]["by_category"].values()), len(ids), query)
            for item in full["items"]:
                code = item["code"]
                case.assertFalse(item["kind"] in ("note", "correction") and item["importance"] == "attention")
                case.assertEqual(item["kind"] == "override", item["kind"] == "override" and CODES[code][1])
                if query == "preset=merges":
                    case.assertTrue(CODES[code][0])
                if query == "preset=overrides":
                    case.assertTrue(CODES[code][1] and item["kind"] in ("override", "decision"))
                if query == "preset=mine":
                    case.assertEqual(item["actor"], "owner")
            if query == "preset=merges":
                case.assertEqual(set(ids), {k for k, v in everything.items() if CODES[v["code"]][0]})
            if query == "preset=overrides":
                case.assertEqual(set(ids), {_eid(f"d_{i:03d}") for i, (_, code, _, tagged, _, _) in enumerate(spec)
                                            if tagged and CODES[code][1]})
            if query == "q=merge%20gate":
                case.assertEqual(set(ids), {k for k, v in everything.items() if v["code"] in ("change_gate",
                                                                                              "pr_gate")})


SPEC_ROW = (st.tuples(st.integers(0, 30), st.sampled_from(sorted(CODES)), st.sampled_from(["human", "cli", "bot"]),
                      st.booleans(), st.sampled_from(["", "acme", "other"]), st.sampled_from(["", "ws-a", "ws-b"]))
            if given is not None else None)


class TestFilterAndWriteProperties(unittest.TestCase):
    def test_seeded_filter_walks(self):
        rng = random.Random(7)
        for trial in range(3):
            spec = [(rng.randint(0, 30), rng.choice(sorted(CODES)), rng.choice(["human", "cli", "bot"]),
                     rng.random() < 0.5, rng.choice(["", "acme", "other"]), rng.choice(["", "ws-a", "ws-b"]))
                    for _ in range(rng.randint(0, 14))]
            with self.subTest(trial=trial):
                _check_filters(self, spec, rng.randint(1, 4))

    if given is not None:
        @settings(max_examples=12, deadline=None, suppress_health_check=list(HealthCheck))
        @given(spec=st.lists(SPEC_ROW, max_size=14), limit=st.integers(1, 4))
        def test_property_presets_search_and_pagination_agree(self, spec, limit):
            _check_filters(self, spec, limit)

        @settings(max_examples=12, deadline=None, suppress_health_check=list(HealthCheck))
        @given(posts=st.lists(st.tuples(st.sampled_from(["k1", "k2", "k3"]), st.sampled_from(["a", "b"]),
                                        st.booleans()), min_size=1, max_size=8))
        def test_property_idempotency_replays_or_conflicts(self, posts):
            with isolated_hermes_home():
                client, first = _client(), {}
                for key, why, in_header in posts:
                    body = {**NOTE, "why": why, **({} if in_header else {"idempotency_key": key})}
                    res = _post(client, body, **({"Idempotency-Key": key} if in_header else {}))
                    if key not in first:
                        self.assertEqual(res.status_code, 201, res.text)
                        first[key] = (why, res.json()["decision"]["id"])
                    elif first[key][0] == why:
                        self.assertEqual((res.status_code, res.json()["decision"]["id"]), (200, first[key][1]))
                    else:
                        _assert_v2_error(self, res, 409, "conflict")
                self.assertEqual(_count(), len(first))

        @settings(max_examples=12, deadline=None, suppress_health_check=list(HealthCheck))
        @given(prefix=st.text("abc ", max_size=5), case_fn=st.sampled_from([str.lower, str.upper, str.title]),
               where=st.sampled_from(["why", "evidence", "card", "result"]),
               path=st.sampled_from(["/home/u/x", "~/y", "HOME/z", "/srv/acme/src"]))
        def test_property_a_path_to_the_scenarios_is_never_shown(self, prefix, case_fn, where, path):
            with isolated_hermes_home() as home:
                _register("acme", "acme/app", "/srv/acme")
                text = f"{prefix} {case_fn(BARRIER)}/case at {path.replace('HOME', str(home))}"
                fields = {"why": text if where == "why" else "w", "card": text if where == "card" else "",
                          "result": text if where == "result" else "",
                          "evidence": {"v": text, "k": [text]} if where == "evidence" else None}
                _insert([_row("d_1", _ts(1), "pivot", actor="human", **fields)])
                client = _client()
                out = _get(client).text + _get(client, "?q=pivot").text
                self.assertNotIn(f"{BARRIER}/", out.lower())
                self.assertIn("pivot", out, "only the text goes, not the record")


# --- single-pass load_ledger: prefilter / preset pre-check never change a body ------------------------------------

# Hostile stored values: each publishes differently from what it stores (NUL / ANSI / DEL stripped, host paths and
# barrier terms redacted) or differs only by case, space or non-ASCII; several redact to exactly `ws-a` / `acme`.
HOSTILE_WS = ("", "ws-a", "ws-b", "WS-A", "ws.a")
HOSTILE_REPO = ("", "acme", "other", "ac\x00me", "acme\x07", "/srv/acme", "/home/u/acme", f"{BARRIER}-r", "[path]",
                "ACME")
HOSTILE_CODES = ("note", "pivot", "land_change", "merge_pr", " LAND_CHANGE ", "land\x00_change", "land\x1b_change",
                 "lan\x07d_change", "override_gate", "accept_risk", "change_gate", f"{BARRIER}_peek")
LEDGER_QUERY_POOL: dict[str, tuple[Optional[str], ...]] = {
    "preset": (None, *ledger.PRESETS), "workstream": (None, "ws-a", "ws-b"),
    "repo": (None, "acme", "acme/app", "other", "[path]", "ac me"), "repo_scope": (None, *ledger.REPO_SCOPES),
    "q": (None, "gate", "ws", "land change", "acme"), "since": (None, "2026-12-01"), "until": (None, "2026-12-02"),
    "unit": (None, "u-1"),
}


def _hostile_rows(rng: random.Random, n: int) -> list[tuple[Any, ...]]:
    rows = []
    for k in range(n):
        code = rng.choice(HOSTILE_CODES)
        kind = rng.choice([None, "note", "override"])
        evidence: dict[str, Any] = {"pr": k, **({"decision_kind": kind} if kind else {}),
                                    **({"unit": "u-1"} if rng.random() < 0.2 else {})}
        rows.append(_row(f"d_{k:03d}", _ts(rng.randint(0, 2400)), code,
                         actor=rng.choice(["human", "cli", "bot", "Hum\x00an"]),
                         why=rng.choice(["w", "", f"see {BARRIER}", "/home/u/x", "\x1b[1mgate\x1b[0m"]),
                         evidence=evidence, workstream=rng.choice(HOSTILE_WS), repo=rng.choice(HOSTILE_REPO),
                         card=rng.choice(["", "t_1", "t_2"]), result=rng.choice(["", "pass", "merged"])))
    return rows


def _reference_body(query: ledger.LedgerQuery, registered: dict[str, Any]) -> dict[str, Any]:
    """The `load_ledger` body computed with the public pure functions over a full, unfiltered, unprechecked scan."""
    from factonio.trail.history import history_rows
    from factonio.trail.audit import event_flags

    query = ledger._resolve_repo(query, registered)
    histories = events.histories(tuple(events.TYPES))
    flags = event_flags(histories)
    keyed = []
    for row in history_rows(histories):
        item = ledger.build_item(row, superseded_by=row["superseded_by"], registered=frozenset(registered), flags=flags)
        keyed.append(((item["ts"], item["id"]), ledger.reader_item(item)))
    keyed.sort(reverse=True)
    filtered = [i for _, i in keyed if ledger.matches(i, query)]
    items, nxt, more = ledger.page(keyed, query)
    return {"items": items, "next_cursor": nxt, "has_more": more, "total_count": len(filtered),
            "facets": ledger.facets(filtered)}


def _assert_walks_match_reference(case: unittest.TestCase, params: dict[str, str], unit_cards: frozenset[str]) -> None:
    """Every page of a cursor walk to exhaustion is byte-identical to `_reference_body`."""
    from factonio.config import config as cfg

    registered = cfg.list_repos()
    cursor: Optional[str] = None
    for _ in range(MAX_PAGES):
        query = ledger.with_unit_cards(ledger.parse_query({**params, **({"before": cursor} if cursor else {})}),
                                       unit_cards)
        body, expected = ledger.load_ledger(query, registered), _reference_body(query, registered)
        case.assertEqual(json.dumps(body, sort_keys=True), json.dumps(expected, sort_keys=True), params)
        if not body["has_more"]:
            return
        cursor = _next_cursor(cursor, body)
    raise AssertionError(f"pagination did not end within {MAX_PAGES} pages")


def _check_single_pass(case: unittest.TestCase, seed: int) -> None:
    rng = random.Random(seed)
    with isolated_hermes_home():
        _register("acme", "acme/app", "/srv/acme")
        _insert(_hostile_rows(rng, rng.randint(20, 60)))
        fixed = [{"workstream": "ws-a"}, {"repo": "acme"}, {"preset": "merges"}, {"preset": "overrides"}]
        for _ in range(8):
            params = fixed.pop() if fixed else {
                k: v for k, v in ((k, rng.choice(pool)) for k, pool in LEDGER_QUERY_POOL.items()) if v is not None}
            if "unit" in params and "workstream" not in params:
                params["workstream"] = "ws-a"
            params["limit"] = str(rng.randint(1, 6))
            with case.subTest(seed=seed, params=params):
                _assert_walks_match_reference(case, params, frozenset(rng.sample(["t_1", "t_2"], rng.randint(0, 2))))


class TestSinglePassLedger(unittest.TestCase):
    def test_invalid_stream_names_cannot_be_mistaken_for_a_public_slug(self):
        for name in ("ws-\x00a", "ws-a\x1b[0m", "\x7fws-a", "ws a", "ws-a ", "wś-a", "/home/u/ws-a", "~/ws-a",
                     f"ws-{BARRIER}/case", "[path]", "ws-\u009ba"):
            with self.subTest(name=name), isolated_hermes_home():
                _insert([_row("d_1", _ts(1), workstream=name)])
                _assert_v2_error(self, _get(_client()), 503, "store_unavailable")

    def test_preset_precheck_rejects_only_rows_that_cannot_match(self):
        for code in HOSTILE_CODES:
            for actor in ("human", "cli", "bot", "Hum\x00an"):
                for flagged in ({}, {"d_1": ["weak_evidence"]}):
                    raw = ledger.build_item({"id": "d_1", "ts": _ts(1), "decision": code, "actor": actor,
                                             "evidence": {}}, superseded_by=[], registered=(), flags=flagged)
                    item = ledger.reader_item(raw)
                    for preset in ledger.PRESETS:
                        with self.subTest(code=code, actor=actor, preset=preset):
                            if ledger._in_preset(item, preset):
                                self.assertTrue(ledger.may_match_preset(raw, preset))
        merges = {"id": "d", "canonical_code": "land\x00_change"}
        self.assertTrue(ledger.may_match_preset(merges, "merges"))  # strips to land_change: never pre-rejected
        self.assertFalse(ledger.may_match_preset({**merges, "canonical_code": "pivot"}, "merges"))
        self.assertTrue(ledger.may_match_preset({"kind": "decision", "code": "pivot"}, "overrides"))

    def test_seeded_bodies_equal_the_full_scan_reference(self):
        for seed in range(4):
            _check_single_pass(self, seed)

    if given is not None:
        @settings(max_examples=6, deadline=None, suppress_health_check=list(HealthCheck))
        @given(seed=st.integers(0, 10_000))
        def test_property_bodies_equal_the_full_scan_reference(self, seed):
            _check_single_pass(self, seed)

    def test_a_workstream_read_redacts_only_its_rows(self):
        from factonio.config import config as cfg

        with isolated_hermes_home():
            rows = [_row(f"d_o{k:02d}", _ts(k), "pivot", actor="human", workstream=f"ws-{k % 3}") for k in range(30)]
            rows += [_row(f"d_a{k}", _ts(40 + k), "pivot" if k < 2 else "change_gate",
                          actor="human" if k < 2 else "bot", workstream="ws-a") for k in range(6)]
            _insert(rows)
            registered = cfg.list_repos()
            for params, bound, total in (({"workstream": "ws-a"}, 6, 6),
                                         ({"workstream": "ws-a", "preset": "mine"}, 2, 2),
                                         ({"workstream": "ws-a", "preset": "mine", "limit": "1"}, 2, 2)):
                query = ledger.parse_query(params)
                with self.subTest(params=params), \
                        mock.patch.object(ledger, "reader_item", wraps=ledger.reader_item) as spy:
                    body = ledger.load_ledger(query, registered)
                    self.assertLessEqual(spy.call_count, bound)
                    self.assertEqual(body["total_count"], total)
                self.assertEqual(body, _reference_body(query, registered))


if __name__ == "__main__":
    unittest.main()
