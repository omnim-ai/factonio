"""The harmless Desktop test (`decision-host open --desktop`): who may open and answer it (``desktop_probe_origin``),
what its one commit writes (``desktop_probe_commit``) and what a read may claim (``desktop_probe_readback``). Mechanics
only, over the isolated CLI, router and throwaway stores: no case here is evidence that an owner used Hermes Desktop."""

from __future__ import annotations

import argparse
import contextlib
import functools
import io
import itertools
import json
import sqlite3
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, worker_origin
from tests.test_decision_host import (
    API,
    FULL,
    FakeHost,
    _Http,
    choice_body,
    cli,
    core,
    dh,
    headers,
    owner_cli,
    owner_home,
    previous_writer_note,
    trail_rows,
)

SESSION = "agent:main:local:dm:local-1"
OPENING, RESERVED, CHOICE = (("decision_host_probe", "cli"), ("decision_host_reservation", "human"),
                             ("decision_host_choice", "human"))
EFFECT = ("Reserve this test’s only attempt, then record Confirm or Decline. An interruption can leave this test "
          "read-only with no choice recorded. No notification is sent and no work is authorized or resumed.")
KEY = "key-0001"


class Desktop(_Http):
    """The isolated router as Hermes Desktop reaches it: ``?surface=desktop``, a browser-like client."""

    def view(self, probe_id: str, surface: str = "desktop", hdrs: Optional[dict[str, str]] = None) -> Any:
        return self.client.get(f"{API}/v2/decision-host/probes/{probe_id}?surface={surface}",
                               headers=headers() if hdrs is None else hdrs)

    def test(self, **kw: Any) -> dict[str, Any]:
        """A Desktop test the owner's CLI opened, as Desktop reviews it."""
        probe_id = dh.open_probe(owner_cli(), driver_session=None, desktop_test=True, **kw)["id"]
        return dict(self.view(probe_id).json()["request"])

    def reserve(self, test: dict[str, Any], key: Any = KEY, hdrs: Optional[dict[str, str]] = None,
                surface: str = "desktop", **changes: Any) -> Any:
        body = {"version": test["version"], "terms_digest": test["terms_digest"], "attempt_id": key, **changes}
        return self.raw_reserve(test["id"], body, hdrs, f"surface={surface}")

    def raw_reserve(self, probe_id: str, body: Any, hdrs: Optional[dict[str, str]] = None,
                    query: str = "surface=desktop") -> Any:
        return self.client.post(f"{API}/v2/decision-host/probes/{probe_id}/reservations?{query}", json=body,
                                headers=headers() if hdrs is None else hdrs)

    def reserved(self, choice: str = "confirm", key: str = KEY) -> tuple[dict[str, Any], dict[str, Any]]:
        """A reviewed test whose attempt ``key`` reserved, and the one choice body that attempt may send."""
        test = self.test()
        res = self.reserve(test, key)
        assert res.status_code == 201, res.text
        return test, under(test, res.json()["reservation_id"], choice, key)

    def submit(self, probe_id: str, body: Any, hdrs: Optional[dict[str, str]] = None, surface: str = "desktop") -> Any:
        return self.post(probe_id, body, hdrs, surface)

    def submit_text(self, probe_id: str, text: str, surface: str = "desktop") -> Any:
        """A choice body sent as written: a dict cannot repeat a field."""
        return self.client.post(f"{API}/v2/decision-host/probes/{probe_id}/choices?surface={surface}", content=text,
                                headers={**headers(), "content-type": "application/json"})


def under(test: dict[str, Any], reservation_id: str, choice: str = "confirm", key: str = KEY) -> dict[str, Any]:
    return {**choice_body(test, choice, key=key), "reservation_id": reservation_id}


NO_RESERVATION = "d_ffffffffffff"
CHOICE_FIELDS = ("version", "choice", "inputs", "idempotency_key", "intent", "reservation_id")


def code_of(res: Any) -> tuple[int, Any]:
    return res.status_code, res.json().get("detail", {}).get("code")


def trail(home: Path, sql: str, *params: Any) -> None:
    """Damage one event. Restore the triggers so the read tests the data, not a bad schema."""
    with contextlib.closing(sqlite3.connect(home / "plugin-data" / "factonio" / "ledger.db")) as conn, conn:
        triggers = conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall()
        for name, _ in triggers:
            conn.execute(f'DROP TRIGGER "{name}"')
        conn.execute(sql, params)
        for _, statement in triggers:
            conn.execute(statement)


# Stored evidence that no longer names its test, whatever damaged it.
UNREADABLE = ("{", "", "null", "[]", "7", "{}", '{"probe_id": 7}', b"\xff")
TOO_DEEP = "[" * 200_000


def damage(home: Path, decision: str, stored: Any, row_id: str = "%") -> None:
    try:
        value = json.loads(stored)
    except (ValueError, RecursionError):
        value = stored.decode(errors="replace") if isinstance(stored, bytes) else stored
    # Keep the writer's identity independently of the broken probe fields.
    fields = value if isinstance(value, dict) else {"damaged": value}
    trail(home, "UPDATE events SET data=json_set(data,'$.evidence',json_set(json(?),'$.recorded_by',"
                "json_extract(data,'$.evidence.recorded_by'))) WHERE json_extract(data,'$.code')=? AND id LIKE ?",
          json.dumps(fields), decision, row_id.replace("d_", "e_"))


def spent_keys(home: Path) -> int:
    with contextlib.closing(sqlite3.connect(home / "plugin-data" / "factonio" / "ledger.db")) as conn:
        return int(conn.execute("SELECT count(key) FROM events").fetchone()[0])


def rewrite(home: Path, row_id: str, **fields: Any) -> None:
    for name, value in fields.items():
        trail(home, f"UPDATE events SET data = json_set(data, '$.evidence.{name}', json(?)) WHERE id = ?",
              json.dumps(value), "e_" + row_id[2:])


def run_cli(*argv: str, tty: bool = True) -> tuple[int, str, str]:
    args = cli.build_decision_host_parser(argparse.ArgumentParser()).parse_args([a for a in argv if a != "--json"])
    out, err, code = io.StringIO(), io.StringIO(), 0
    with mock.patch.object(cli, "_interactive", return_value=tty), \
            mock.patch("builtins.input", side_effect=AssertionError("never prompts")), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            cli.handle_decision_host(args, "--json" in argv, PLUGIN_ROOT)
        except SystemExit as exc:
            code = int(exc.code or 0)
    return code, out.getvalue(), err.getvalue()


@contextlib.contextmanager
def between_read_and_write(change: Any, step: str = "record_choice") -> Iterator[None]:
    """Run ``change`` after a request was judged and before its write transaction starts."""
    real = getattr(dh.store, step)

    def late(*args: Any, **kwargs: Any) -> Any:
        change()
        return real(*args, **kwargs)
    with mock.patch.object(dh.store, step, side_effect=late):
        yield


class TestDesktopProbeOrigin(unittest.TestCase):
    def test_desktop_probe_origin_owner_cli_opens_a_sessionless_thirty_minute_test_without_choosing(self):
        with owner_home() as home:
            code, out, _ = run_cli("open", "--desktop", "--json")
            text = run_cli("open", "--desktop")[1]
            rows = trail_rows(home)
        request = json.loads(out)["request"]
        self.assertEqual((code, json.loads(out)["ok"], rows), (0, True, [OPENING, OPENING]))
        self.assertEqual({k: request[k] for k in ("desktop_test", "can_submit", "state", "driver", "continuation",
                                                  "choices", "receipt", "effect", "can_reserve", "reserved")},
                         {"desktop_test": True, "can_submit": False, "can_reserve": False, "reserved": False, "state": "open", "driver": False,
                          "continuation": "not_requested", "choices": [], "receipt": None,
                          "effect": EFFECT})
        left = datetime.fromisoformat(request["expires_at"]) - datetime.now(timezone.utc)
        self.assertTrue(timedelta(minutes=29) < left <= timedelta(minutes=30), left)
        self.assertIn("Hermes Desktop: Settings > Plugins > Factonio > Desktop test", text)
        self.assertNotIn("/factonio?probe=", text)

    def test_desktop_probe_origin_open_refuses_a_session_other_actions_and_every_non_owner(self):
        with owner_home() as home:
            refused = [run_cli("open", "--desktop", "--session", SESSION, "--json"),
                       run_cli("open", "--desktop", "--session", "", "--json"),
                       run_cli("status", "--desktop", "--json"),
                       run_cli("open", "--desktop", "--json", tty=False)]
            with mock.patch.object(dh, "_process_environs", return_value=[{"HERMES_SESSION_KEY": "agent:main"}]):
                refused.append(run_cli("open", "--desktop", "--json"))
            with worker_origin("workspace"):
                refused.append(run_cli("open", "--desktop", "--json"))
            self.assertEqual(trail_rows(home), [])
        self.assertEqual([(code, json.loads(out)["ok"]) for code, out, _ in refused], [(1, False)] * len(refused))

    def test_desktop_probe_origin_only_the_earlier_demonstration_is_waived(self):
        desktop = core.Caller("desktop", False, (), True)
        self.assertEqual(core.desktop_test_verdict(desktop, FULL), core.ALLOWED)
        self.assertEqual(core.caller_verdict(desktop, core.support_report(FULL)).code, "owner_input_unavailable")
        for facts in (replace(FULL, hermes_version=None), replace(FULL, host_admission=False),
                      replace(FULL, process_ancestry=False)):
            self.assertEqual(core.desktop_test_verdict(desktop, facts).code, "owner_input_unavailable", facts)
        for caller, code in ((replace(desktop, worker=True), "worker_origin"),
                             (replace(desktop, automation=("user-agent:absent",)), "automation_origin"),
                             (replace(desktop, interactive=False), "not_interactive"),
                             (replace(desktop, surface="dashboard"), "unsupported_surface"),
                             (replace(desktop, surface="cli", declared_actor="owner"), "unsupported_surface")):
            self.assertEqual(core.desktop_test_verdict(caller, FULL).code, code)

    def test_desktop_probe_origin_refused_callers_never_reach_the_body_or_the_test(self):
        api = Desktop()
        with owner_home() as home:
            fresh = api.test()
            (won, pending), (done, body) = api.reserved(key="key-0002"), api.reserved(key="key-0003")
            self.assertEqual(api.submit(done["id"], body).status_code, 201)
            before = trail_rows(home)

            def every_step(hdrs: Optional[dict[str, str]] = None) -> list[Any]:
                """A first and a repeated reservation, a first and a replayed choice, and both malformed."""
                return [api.reserve(fresh, hdrs=hdrs), api.reserve(done, "key-0003", hdrs), api.submit(won["id"], pending, hdrs),
                        api.submit(done["id"], body, hdrs), api.raw_reserve(fresh["id"], ["malformed"], hdrs),
                        api.submit(won["id"], ["malformed"], hdrs)]
            with mock.patch.object(dh.store, "read_probe", side_effect=AssertionError("target read")):
                clients = [res for hdrs in (headers(ua=None), headers(ua="   "), headers(ua="curl/8.9"),
                                            headers(site="cross-site")) for res in every_step(hdrs)]
                for environs in ([{"HERMES_SESSION_KEY": "agent:main"}], []):
                    with mock.patch.object(dh, "_serving_environs", return_value=environs):
                        clients += every_step()
                with worker_origin("workspace"):
                    clients += every_step()
                for facts in (replace(FULL, host_admission=False), replace(FULL, hermes_version=None)):
                    with mock.patch.object(dh, "host_facts", return_value=facts):
                        clients += every_step()
            unseen = api.view(fresh["id"], hdrs=headers(ua=None)).json()["request"]
            self.assertEqual(trail_rows(home), before)
        self.assertEqual([code_of(r) for r in clients], [(403, "forbidden")] * len(clients))
        self.assertEqual((unseen["desktop_test"], unseen["can_reserve"], unseen["choices"]), (True, False, []))

    def test_desktop_probe_origin_the_exception_reaches_no_ordinary_probe_and_no_other_audience(self):
        api, host = Desktop(), FakeHost()
        with owner_home(host) as home:
            test, plain, driven = api.test(), api.open(session=None), api.open(session=SESSION)
            desktop_plain = api.view(plain["id"]).json()["request"]
            before = trail_rows(home)
            forbidden = [api.submit(p["id"], choice_body(desktop_plain if p is plain else api.view(p["id"]).json()["request"]))
                         for p in (plain, driven)]
            for body in (choice_body(test), under(test, NO_RESERVATION)):
                forbidden.append(api.submit(test["id"], body, surface="dashboard"))
                forbidden.append(api.client.post(f"{API}/v2/decision-host/probes/{test['id']}/choices", json=body,
                                                 headers=headers()))
            forbidden += [api.reserve(p, surface=s) for p in (plain, driven) for s in ("desktop", "dashboard")]
            forbidden += [api.reserve(test, surface="dashboard"), api.reserve(test, surface="cli")]
            named = api.post(plain["id"], {**choice_body(plain), "reservation_id": NO_RESERVATION})
            cli_run = run_cli("decide", test["id"], "--choice", "confirm", "--json")
            elsewhere = [api.view(test["id"], "dashboard").json()["request"], dh.probe_view(test["id"], "cli")]
            self.assertEqual((trail_rows(home), host.calls), (before, []))
            self.assertEqual(api.post(plain["id"], choice_body(plain)).status_code, 201, "ordinary probes still work")
        self.assertEqual([code_of(r) for r in forbidden], [(403, "forbidden")] * 12)
        self.assertEqual(code_of(named), (422, "invalid_request"), "an ordinary choice keeps its exact body")
        self.assertEqual((cli_run[0], json.loads(cli_run[1])["ok"]), (1, False))
        self.assertIn("only be answered in Hermes Desktop", cli_run[1])
        self.assertEqual([(v["desktop_test"], v["can_submit"], v["can_reserve"], v["choices"]) for v in elsewhere],
                         [(True, False, False, [])] * 2)
        self.assertFalse({"desktop_test", "can_submit", "can_reserve", "reserved"} & {*plain, *desktop_plain, *driven})

    def test_desktop_probe_origin_a_stored_opening_that_is_not_exactly_the_template_is_never_answerable(self):
        api = Desktop()
        changes: tuple[dict[str, Any], ...] = (
            {"driver_session": SESSION}, {"purpose": "land"}, {"purpose": None}, {"effect": "Merges the Change."},
            {"effect": "Record only Confirm or Decline for this Desktop test. No notification is sent and no work is "
                       "authorized or resumed."},
            {"question": "Land it?"}, {"choices": ["confirm"]}, {"generation": True}, {"generation": 0},
            {"expires_at": "soon"}, {"expires_at": "2999-01-01T00:00:00"}, {"note": "extra"})
        for change in changes:
            with self.subTest(change=change), owner_home() as home:
                test = api.test()
                rewrite(home, test["id"], **change)
                for surface in ("desktop", "dashboard"):
                    self.assertEqual(code_of(api.reserve(test, surface=surface)), (403, "forbidden"))
                    for body in (choice_body(test), under(test, NO_RESERVATION)):
                        self.assertEqual(code_of(api.submit(test["id"], body, surface=surface)), (403, "forbidden"))
                self.assertEqual(code_of(api.view(test["id"])), (503, "store_unavailable"))
                self.assertEqual(trail_rows(home), [OPENING])
        with owner_home() as home:
            test = api.test()
            rewrite(home, test["id"], recorded_by="human")
            self.assertEqual(code_of(api.reserve(test)), (403, "forbidden"))

    def test_desktop_probe_origin_a_client_without_reservations_records_nothing(self):
        api = Desktop()
        with owner_home() as home:
            test = api.test()
            direct = api.submit(test["id"], choice_body(test))
            self.assertEqual((code_of(direct), trail_rows(home)), ((422, "invalid_request"), [OPENING]))
            self.assertTrue(api.view(test["id"]).json()["request"]["can_reserve"], "the refusal spent nothing")


TERMS = ("question", "effect", "version", "terms_digest", "expires_at")
SEALED = {"can_submit": False, "can_reserve": False, "choices": []}


def subset(view: dict[str, Any], keys: Any) -> dict[str, Any]:
    return {k: view[k] for k in keys}


class TestDesktopProbeCommit(unittest.TestCase):
    def test_desktop_probe_commit_reserves_then_records_only_the_named_choice_and_replays_only_its_receipt(self):
        for choice in core.PROBE_CHOICES:
            api, host = Desktop(), FakeHost()
            with self.subTest(choice=choice), owner_home(host) as home:
                support = dh.support()
                test = api.test()
                self.assertEqual(subset(test, ("can_submit", "can_reserve", "reserved", "state")),
                                 {"can_submit": False, "can_reserve": True, "reserved": False, "state": "open"})
                self.assertEqual([c["id"] for c in test["choices"]], ["confirm", "decline"])
                won = api.reserve(test)
                self.assertEqual((won.status_code, trail_rows(home)), (201, [OPENING, RESERVED]), won.text)
                held = api.view(test["id"]).json()["request"]
                repeats = [api.reserve(test), api.reserve(test, "key-0002")]
                body = under(test, won.json()["reservation_id"], choice)
                first, again = api.submit(test["id"], body), api.submit(test["id"], body)
                late = api.reserve(test)
                read = api.view(test["id"]).json()["request"]
                self.assertEqual(trail_rows(home), [OPENING, RESERVED, CHOICE])
                self.assertEqual((host.calls, dh.support()), ([], support))
                self.assertFalse(dh.support()["desktop"]["owner_input"] or dh.support()["desktop"]["driver"])
            ack = won.json()
            self.assertEqual(set(ack), {"request", "attempt_id", "reservation_id"})
            self.assertEqual((ack["request"], ack["attempt_id"]), (held, KEY))
            self.assertRegex(ack["reservation_id"], r"\Ad_[0-9a-f]{12}\Z")
            self.assertEqual(subset(held, (*SEALED, "reserved", "state", "receipt")),
                             {**SEALED, "reserved": True, "state": "open", "receipt": None})
            self.assertEqual([code_of(r) for r in (*repeats, late)], [(409, "conflict")] * 3)
            self.assertEqual((first.status_code, again.status_code), (201, 200), first.text)
            done = first.json()
            self.assertEqual((done["replayed"], again.json()["replayed"]), (False, True))
            self.assertEqual(done["receipt"], again.json()["receipt"])
            self.assertEqual((done["request"], done["request"]["receipt"]), (read, done["receipt"]))
            self.assertEqual((done["receipt"]["choice"], done["receipt"]["surface"]), (choice, "desktop"))
            for view in (held, read):
                self.assertEqual(subset(view, TERMS), subset(test, TERMS))
            self.assertEqual(subset(read, (*SEALED, "reserved", "state", "continuation")),
                             {**SEALED, "reserved": True, "state": "decided", "continuation": "not_requested"})

    def test_desktop_probe_commit_a_reservation_stores_no_choice_and_no_attempt_key(self):
        from factonio.config.config.settings import private_digest
        api = Desktop()
        with owner_home() as home:
            test, _ = api.reserved()
            row = dh.store.read_probe(test["id"])["reservations"][0]
            self.assertEqual(row["evidence"], {"probe_id": test["id"], "generation": 1, "terms_digest": test["terms_digest"],
                                               "surface": "desktop", "attempt": private_digest(KEY)})
            self.assertNotEqual(row["evidence"]["attempt"], core.attempt_digest(KEY))
            shown = [api.view(test["id"]).text, run_cli("show", test["id"], "--json")[1], run_cli("show", test["id"])[1]]
            self.assertEqual(trail_rows(home), [OPENING, RESERVED])
        for text in (json.dumps(row), *shown):
            self.assertNotIn(KEY, text)
            self.assertNotIn(test["choices"][0]["intent"], text)
        for text in shown:
            self.assertNotIn(row["id"], text)
        self.assertIn("reserved, no choice recorded", shown[2])

    def test_desktop_probe_commit_refuses_every_other_reservation_request_without_a_row(self):
        api = Desktop()
        with owner_home() as home:
            test, other = api.test(), api.test()
            good = {"version": "1", "terms_digest": test["terms_digest"], "attempt_id": KEY}
            invalid = [{**good, **c} for c in (
                {"version": 1}, {"terms_digest": "9"}, {"terms_digest": good["terms_digest"].upper()},
                {"terms_digest": good["terms_digest"] + "\n"}, {"terms_digest": None}, {"attempt_id": None},
                {"attempt_id": ""}, {"attempt_id": "a b"}, {"attempt_id": "a\x00b"}, {"attempt_id": "k" * 1000},
                {"attempt_id": 7}, {"choice": "confirm"}, {"actor": "owner"}, {"intent": test["choices"][0]["intent"]})]
            invalid += [{k: v for k, v in good.items() if k != drop} for drop in good] + [[], None, "x"]
            for body in invalid:
                with self.subTest(body=body):
                    self.assertEqual(code_of(api.raw_reserve(test["id"], body)), (422, "invalid_request"))
            for query in ("surface=desktop&surface=desktop", "surface=desktop&owner=1"):
                self.assertEqual(api.raw_reserve(test["id"], good, query=query).status_code, 422)
            twice = f'{{"version": "1", "version": "1", "terms_digest": "{test["terms_digest"]}", "attempt_id": "k"}}'
            self.assertEqual(api.client.post(
                f"{API}/v2/decision-host/probes/{test['id']}/reservations?surface=desktop", content=twice,
                headers={**headers(), "content-type": "application/json"}).status_code, 422)
            for changes in ({"version": "2"}, {"terms_digest": other["terms_digest"]}):
                self.assertEqual(code_of(api.reserve(test, **changes)), (409, "stale_snapshot"))
            self.assertEqual(code_of(api.raw_reserve(NO_RESERVATION, good)), (404, "not_found"))
            self.assertEqual(trail_rows(home), [OPENING, OPENING])
            plain = api.open(session=None)
            self.assertEqual(api.post(plain["id"], choice_body(plain, key="key-used")).status_code, 201)
            self.assertEqual(api.reserve(test).status_code, 201)
            for key in (KEY, "key-used"):
                self.assertEqual(code_of(api.reserve(other, key)), (409, "conflict"), "an attempt key is fresh")
            self.assertEqual(trail_rows(home).count(RESERVED), 1)
            self.assertEqual(api.reserve(other, "key-0002").status_code, 201, "another test stays independent")

    def test_desktop_probe_commit_refuses_every_other_binding_without_a_receipt(self):
        api = Desktop()
        with owner_home() as home:
            test, good = api.reserved()
            other, other_body = api.reserved(key="key-other")
            dashboard_intent = core.intent_digest(core.Terms(test["id"], 1, test["terms_digest"], "confirm", {}, "dashboard"))
            cases = [({"version": "2"}, 409), ({"version": 1}, 422), ({"choice": "decline"}, 409), ({"choice": "land"}, 422),
                     ({"intent": other_body["intent"]}, 409), ({"intent": dashboard_intent}, 409),
                     ({"intent": good["intent"][:8]}, 409), ({"intent": ""}, 422), ({"inputs": {"why": "x"}}, 422),
                     ({"inputs": []}, 422), ({"actor": "owner"}, 422), ({"desktop_test": True}, 422),
                     ({"idempotency_key": None}, 422), ({"idempotency_key": "key-fresh"}, 409),
                     ({"reservation_id": NO_RESERVATION}, 409), ({"reservation_id": other_body["reservation_id"]}, 409),
                     ({"reservation_id": test["id"]}, 409), ({"reservation_id": None}, 422), ({"reservation_id": ""}, 422),
                     ({"reservation_id": 7}, 422), ({"reservation_id": good["reservation_id"] + "\n"}, 422)]
            bodies = [({**good, **change}, status) for change, status in cases]
            bodies += [({k: v for k, v in good.items() if k != drop}, 422) for drop in good]
            for body, status in bodies:
                with self.subTest(body=body):
                    self.assertEqual(api.submit(test["id"], body).status_code, status)
            path = f"{API}/v2/decision-host/probes/{test['id']}/choices"
            for query in ("surface=desktop&surface=desktop", "surface=desktop&owner=1"):
                self.assertEqual(api.client.post(f"{path}?{query}", json=good, headers=headers()).status_code, 422)
            self.assertEqual(code_of(api.submit(NO_RESERVATION, good)), (404, "not_found"))
            self.assertNotIn(CHOICE, trail_rows(home))
            self.assertEqual(api.submit(test["id"], good).status_code, 201)
            for change in ({"choice": "decline", "intent": choice_body(test, "decline")["intent"]},
                           {"idempotency_key": "key-0002"}, {"reservation_id": NO_RESERVATION}):
                self.assertEqual(code_of(api.submit(test["id"], {**good, **change})), (409, "conflict"))
            self.assertEqual(code_of(api.submit(other["id"], {**other_body, "idempotency_key": KEY})), (409, "conflict"))
            self.assertEqual(trail_rows(home).count(CHOICE), 1)
            self.assertEqual(api.submit(other["id"], other_body).status_code, 201)

    def test_desktop_probe_commit_a_repeated_choice_field_records_nothing_and_spends_nothing(self):
        api = Desktop()
        for repeat in (*CHOICE_FIELDS, "conflicting choice", "escaped name"):
            with self.subTest(repeat=repeat), owner_home() as home:
                test, good = api.reserved()
                held = dh.store.read_probe(test["id"])
                extra = {"conflicting choice": '"choice": "decline"', "escaped name": '"\\u0063hoice": "confirm"'}.get(
                    repeat) or f"{json.dumps(repeat)}: {json.dumps(good[repeat])}"
                body = f"{{{extra}, {json.dumps(good)[1:]}"
                self.assertEqual(json.loads(body), good, "decoding alone hides the repeat")
                with worker_origin("workspace"):
                    self.assertEqual(code_of(api.submit_text(test["id"], body)), (403, "forbidden"))
                self.assertEqual(code_of(api.submit_text(test["id"], body)), (422, "invalid_request"))
                self.assertEqual((trail_rows(home), spent_keys(home)), ([OPENING, RESERVED], 0))
                self.assertEqual(dh.store.read_probe(test["id"]), held)
                first, again = (api.submit_text(test["id"], json.dumps(good)) for _ in range(2))
                self.assertEqual((first.status_code, again.status_code), (201, 200), first.text)
                self.assertEqual(first.json()["receipt"], again.json()["receipt"])
                self.assertEqual(code_of(api.submit_text(test["id"], body)), (422, "invalid_request"))
                self.assertEqual((trail_rows(home), spent_keys(home)), ([OPENING, RESERVED, CHOICE], 1))

    def test_desktop_probe_commit_an_ordinary_choice_keeps_its_body_reader(self):
        api = Desktop()
        with owner_home() as home:
            plain = api.open(session=None)
            body = f'{{"version": "1", {json.dumps(choice_body(plain))[1:]}'
            self.assertEqual(api.submit_text(plain["id"], body, "dashboard").status_code, 201)
            self.assertEqual(trail_rows(home), [OPENING, CHOICE])

    def test_desktop_probe_commit_revalidates_the_opening_inside_either_write(self):
        def superseded(home: Path, test: dict[str, Any]) -> None:
            api.test()
            trail(home, "UPDATE events SET cause=?, data=json_set(data,'$.correction',1) WHERE seq=(SELECT max(seq) FROM events)",
                  "e_" + test["id"][2:])

        def extended(home: Path, test: dict[str, Any]) -> None:
            rewrite(home, test["id"], expires_at=(datetime.now(timezone.utc) + timedelta(hours=9)).isoformat())
        api = Desktop()
        changes = {"generation": lambda home, test: rewrite(home, test["id"], generation=2), "terms": extended,
                   "session": lambda home, test: rewrite(home, test["id"], driver_session=SESSION),
                   "gone": lambda home, test: trail(home, "UPDATE events SET data=json_set(data,'$.phase','verify') WHERE id=?", "e_" + test["id"][2:]),
                   "superseded": superseded}
        for name, change in changes.items():
            with self.subTest(change=name, step="reservation"), owner_home() as home:
                test = api.test()
                with between_read_and_write(functools.partial(change, home, test), "reserve_attempt"):
                    self.assertEqual(code_of(api.reserve(test)), (409, "conflict"))
                self.assertNotIn(RESERVED, trail_rows(home))
            with self.subTest(change=name, step="choice"), owner_home() as home:
                test, body = api.reserved()
                with between_read_and_write(functools.partial(change, home, test)):
                    self.assertEqual(code_of(api.submit(test["id"], body)), (409, "conflict"))
                self.assertNotIn(CHOICE, trail_rows(home))
        for name in ("generation", "terms", "superseded"):  # the same changes, already visible to the read
            with self.subTest(before_read=name), owner_home() as home:
                test = api.test()
                changes[name](home, test)
                self.assertEqual(code_of(api.reserve(test)), (409, "stale_snapshot"))
                self.assertNotIn(RESERVED, trail_rows(home))
                if name == "superseded":
                    self.assertFalse(api.view(test["id"]).json()["request"]["can_reserve"])

    def test_desktop_probe_commit_evidence_damaged_before_either_write_is_unavailable_and_spends_nothing(self):
        api = Desktop()

        def lost_choice(home: Path, stored: Any, _test: dict[str, Any]) -> None:
            from factonio.trail import log_decision
            log_decision("decision_host_choice", actor="human", phase="decision_host", row_id="e_000000000001",
                         evidence={"recorded_by": "human"})
            damage(home, "decision_host_choice", stored, "d_000000000001")

        def opening(home: Path, stored: Any, test: dict[str, Any]) -> None:
            damage(home, "decision_host_probe", stored, test["id"])
        for change, stored, step in itertools.product((opening, lost_choice), (*UNREADABLE, TOO_DEEP), ("reserve_attempt", "record_choice")):
            with self.subTest(damaged=change.__name__, stored=stored[:20], step=step), owner_home() as home:
                test = api.test()
                intact = json.dumps(dh.store.read_probe(test["id"])["probe"]["evidence"])
                send = functools.partial(api.reserve, test)
                if step == "record_choice":
                    send = functools.partial(api.submit, test["id"], under(test, send().json()["reservation_id"]))
                before = trail_rows(home)
                with between_read_and_write(functools.partial(change, home, stored, test), step):
                    self.assertEqual(code_of(send()), (503, "store_unavailable"))
                trail(home, "DELETE FROM events WHERE id = 'e_000000000001'")
                self.assertEqual((trail_rows(home), spent_keys(home)), (before, 0))
                opening(home, intact, test)
                self.assertEqual(send().status_code, 201, "the refusal spent nothing")

    def test_desktop_probe_commit_expiry_closes_the_test_at_either_step_and_never_releases_it(self):
        api, minutes = Desktop(), lambda n: datetime.now(timezone.utc) + timedelta(minutes=n)
        caller = core.Caller("desktop", False, (), True)
        with owner_home() as home:
            old = api.test(now=lambda: minutes(-30))
            self.assertEqual(subset(old, ("state", "reserved", *SEALED)), {**SEALED, "state": "expired", "reserved": False})
            self.assertEqual(code_of(api.reserve(old)), (409, "stale_snapshot"))
            fresh, clock = api.test(), iter([minutes(0), minutes(31)])
            with self.assertRaises(dh.DecisionRefused) as late:
                dh.reserve(fresh["id"], caller, version="1", digest=fresh["terms_digest"], attempt_id=KEY,
                           now=lambda: next(clock))
            self.assertEqual((late.exception.status, late.exception.code), (409, "conflict"))
            self.assertNotIn(RESERVED, trail_rows(home))
            test, body = api.reserved(key="key-late")
            for times, code in (((0, 31), "conflict"), ((31,), "stale_snapshot")):
                clock = iter([minutes(n) for n in times])
                with self.assertRaises(dh.DecisionRefused) as late:
                    dh.decide(test["id"], caller, choice="confirm", version="1", idempotency_key="key-late",
                              reservation_id=body["reservation_id"], confirm=lambda _terms: core.ALLOWED, now=functools.partial(next, clock))
                self.assertEqual((late.exception.status, late.exception.code), (409, code))
            self.assertNotIn(CHOICE, trail_rows(home))
            closed = dh.probe_view(test["id"], "desktop", lambda: minutes(31), caller)
            self.assertEqual(subset(closed, ("state", "reserved", *SEALED)), {**SEALED, "state": "expired", "reserved": True})

    def test_desktop_probe_commit_racing_attempts_leave_one_reservation_and_one_receipt(self):
        api, host = Desktop(), FakeHost()

        def race(calls: list[Any]) -> list[Any]:
            start, answers = threading.Barrier(len(calls)), []

            def run(call: Any) -> None:
                start.wait()
                answers.append(call())
            threads = [threading.Thread(target=run, args=(call,)) for call in calls]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            return answers
        with owner_home(host) as home:
            test = api.test()
            acks = race([functools.partial(api.reserve, test, f"key-{n // 2:04}") for n in range(6)])
            self.assertEqual((sorted(code_of(r) for r in acks), trail_rows(home)),
                             ([(201, None)] + [(409, "conflict")] * 5, [OPENING, RESERVED]))
            ack = next(r.json() for r in acks if r.status_code == 201)
            bodies = [under(test, ack["reservation_id"], choice, key) for choice in core.PROBE_CHOICES
                      for key in (ack["attempt_id"], "key-0009")]
            answers = race([functools.partial(api.submit, test["id"], body) for body in bodies])
            receipt = api.view(test["id"]).json()["request"]["receipt"]
            self.assertEqual((trail_rows(home), host.calls), ([OPENING, RESERVED, CHOICE], []))
        self.assertEqual(sorted(code_of(r) for r in answers), [(201, None)] + [(409, "conflict")] * 3)
        self.assertEqual([r.json()["receipt"] for r in answers if r.status_code == 201], [receipt])

    def test_desktop_probe_commit_a_failed_write_acknowledges_nothing(self):
        api, locked = Desktop(), sqlite3.OperationalError("disk I/O error")
        with owner_home() as home:
            test = api.test()
            with mock.patch("factonio.ledger.append", side_effect=locked):
                failed = api.reserve(test)
            self.assertEqual((code_of(failed), trail_rows(home)), ((503, "store_unavailable"), [OPENING]))
            self.assertNotIn("nothing was", failed.text)
            self.assertTrue(api.view(test["id"]).json()["request"]["can_reserve"])


class TestDesktopProbeReadback(unittest.TestCase):
    def test_desktop_probe_readback_answers_a_commit_without_a_later_read(self):
        api = Desktop()

        def one_read(call: Any) -> Any:
            real, reads = dh.store.read_probe, []

            def once(*args: Any, **kwargs: Any) -> Any:
                reads.append(args)
                if len(reads) > 1:
                    raise sqlite3.OperationalError("locked")
                return real(*args, **kwargs)
            with mock.patch.object(dh.store, "read_probe", side_effect=once):
                return call()
        with owner_home():
            test = api.test()
            won = one_read(lambda: api.reserve(test))
            held = api.view(test["id"]).json()["request"]
            res = one_read(lambda: api.submit(test["id"], under(test, won.json()["reservation_id"])))
            read = api.view(test["id"]).json()["request"]
            shown = json.loads(run_cli("show", test["id"], "--json")[1])["request"]
        self.assertEqual((won.status_code, won.json()["request"]), (201, held))
        self.assertEqual((res.status_code, res.json()["request"]), (201, read))
        self.assertEqual(shown, read, "the owner's terminal compares the same terms and receipt")

    def test_desktop_probe_readback_never_shows_a_receipt_of_other_terms(self):
        api = Desktop()
        for change in ({"surface": "dashboard"}, {"choice": "decline"}, {"terms_digest": "0" * 64}, {"generation": 2},
                       {"intent": "0" * 64}, {"surface": None}, {"reservation_id": NO_RESERVATION}):
            with self.subTest(change=change), owner_home() as home:
                test, body = api.reserved()
                receipt = api.submit(test["id"], body).json()["receipt"]
                rewrite(home, receipt["id"], **change)
                view = api.view(test["id"])
                self.assertEqual(code_of(view), (503, "store_unavailable"))
                self.assertNotIn(receipt["id"], view.text)
                for res in (api.submit(test["id"], body), api.reserve(test, "key-0002")):
                    self.assertEqual(code_of(res), (503, "store_unavailable"))
                self.assertEqual(trail_rows(home), [OPENING, RESERVED, CHOICE])

    def test_desktop_probe_readback_a_damaged_reservation_is_never_an_unreserved_test(self):
        api = Desktop()
        changes = {"attempt": "json_remove(data, '$.evidence.attempt')",
                   "terms": "json_set(data, '$.evidence.terms_digest', 'x')",
                   "note": "json_set(data, '$.evidence.choice', 'confirm')",
                   "test": "json_set(data, '$.evidence.probe_id', 7)"}
        for name in (*changes, "cut off", "empty", "null", "list"):
            with self.subTest(damage=name), owner_home() as home:
                (test, body), plain = api.reserved(), api.open(session=None)
                if name in changes:
                    trail(home, f"UPDATE events SET data={changes[name]} WHERE json_extract(data,'$.code')='decision_host_reservation'")
                else:
                    damage(home, "decision_host_reservation", {"cut off": '{"attempt":', "empty": "", "null": "null", "list": "[]"}[name])
                for res in (api.view(test["id"]), api.reserve(test, "key-0002"), api.submit(test["id"], body)):
                    self.assertEqual(code_of(res), (503, "store_unavailable"))
                self.assertEqual(trail_rows(home), [OPENING, RESERVED, OPENING])
                self.assertEqual(api.post(plain["id"], choice_body(plain, key="key-0003")).status_code, 201,
                                 "an ordinary probe has no reservation to read")
        for stored in (*UNREADABLE, TOO_DEEP):  # damaged between the read and the write
            with self.subTest(stored=stored[:20]), owner_home() as home:
                test = api.test()
                def damaged(stored: Any = stored) -> None:
                    from factonio.trail import log_decision
                    log_decision("decision_host_reservation", actor="human", phase="decision_host",
                                 evidence={"recorded_by": "human"})
                    damage(home, "decision_host_reservation", stored)
                with between_read_and_write(damaged, "reserve_attempt"):
                    self.assertEqual(code_of(api.reserve(test)), (503, "store_unavailable"))
                self.assertEqual(trail_rows(home), [OPENING, RESERVED])

    def test_desktop_probe_readback_an_unreadable_choice_is_never_no_recorded_choice(self):
        api = Desktop()
        for stored in UNREADABLE:
            with self.subTest(stored=stored[:20]), owner_home() as home:
                plain, (other, other_body), (test, body) = api.open(session=None), api.reserved(key="key-other"), api.reserved()
                receipt = api.submit(other["id"], other_body).json()["receipt"]
                lost = api.submit(test["id"], body).json()["receipt"]["id"]
                before = trail_rows(home)
                with between_read_and_write(functools.partial(damage, home, "decision_host_choice", stored, lost)):
                    self.assertEqual(code_of(api.submit(test["id"], body)), (503, "store_unavailable"), "a replay")
                opposite = under(test, body["reservation_id"], "decline")
                for res in (api.view(test["id"]), api.view(test["id"], "dashboard"), api.reserve(test, "key-0002"),
                            api.submit(test["id"], body), api.submit(test["id"], opposite)):
                    self.assertEqual(code_of(res), (503, "store_unavailable"))
                self.assertEqual((trail_rows(home), spent_keys(home)), (before, 2))
                self.assertEqual(api.view(other["id"]).json()["request"]["receipt"], receipt, "its own receipt still reads")
                again = api.submit(other["id"], other_body)
                self.assertEqual((again.status_code, again.json()["receipt"]), (200, receipt))
                self.assertEqual(api.view(plain["id"], "dashboard").json()["request"]["state"], "open")

    def test_desktop_probe_readback_an_unreadable_opening_is_never_an_unknown_test(self):
        api = Desktop()
        for stored in UNREADABLE:
            with self.subTest(stored=stored[:20]), owner_home() as home:
                (test, body), healthy = api.reserved(), api.test()
                damage(home, "decision_host_probe", stored, test["id"])
                for res in (api.view(test["id"]), api.reserve(test, "key-0002"), api.submit(test["id"], body)):
                    self.assertEqual(code_of(res), (503, "store_unavailable"))
                self.assertEqual(code_of(api.view(NO_RESERVATION)), (404, "not_found"))
                self.assertEqual(api.reserve(healthy, "key-0002").status_code, 201, "another test stays independent")
                self.assertEqual((trail_rows(home), spent_keys(home)), ([OPENING, RESERVED, OPENING, RESERVED], 0))

    def test_desktop_probe_readback_evidence_nested_too_deeply_is_unavailable(self):
        api = Desktop()
        for decision in ("decision_host_probe", "decision_host_choice"):
            with self.subTest(decision=decision), owner_home() as home:
                test, body = api.reserved()
                self.assertEqual(api.submit(test["id"], body).status_code, 201)
                with between_read_and_write(functools.partial(damage, home, "decision_host_choice", TOO_DEEP)):
                    replay = api.submit(test["id"], body)
                damage(home, decision, TOO_DEEP)
                for res in (replay, api.view(test["id"]), api.reserve(test, "key-0002"), api.submit(test["id"], body)):
                    self.assertEqual(code_of(res), (503, "store_unavailable"))
                self.assertEqual((trail_rows(home), spent_keys(home)), ([OPENING, RESERVED, CHOICE], 1))

    def test_desktop_probe_readback_a_superseded_or_foreign_reservation_row_releases_or_holds_nothing(self):
        api = Desktop()
        with owner_home() as home:
            test, _ = api.reserved()
            from factonio.trail import log_decision
            log_decision("note", actor="human", row_id="e_000000000001")
            trail(home, "UPDATE events SET cause=(SELECT id FROM events WHERE json_extract(data,'$.code')="
                        "'decision_host_reservation'), data=json_set(data,'$.correction',json('true')) WHERE id='e_000000000001'")
            self.assertTrue(api.view(test["id"]).json()["request"]["reserved"])
            self.assertEqual(code_of(api.reserve(test, "key-0002")), (409, "conflict"))
            free = api.test()
            previous_writer_note("decision_host_reservation", "verify", "human", probe_id=free["id"])
            self.assertTrue(api.view(free["id"]).json()["request"]["can_reserve"], "a previous writer's note reserves nothing")

    def test_desktop_probe_readback_an_unavailable_store_never_denies_an_earlier_commit(self):
        api, locked = Desktop(), sqlite3.OperationalError("locked")
        with owner_home() as home:
            test, body = api.reserved()
            fresh = api.test()
            with mock.patch.object(dh.store, "read_probe", side_effect=locked):
                unread = [api.view(test["id"]), api.submit(test["id"], body), api.reserve(fresh, "key-0002")]
            with mock.patch.object(dh.store, "record_choice", side_effect=locked):
                unread.append(api.submit(test["id"], body))
            with mock.patch.object(dh.store, "reserve_attempt", side_effect=locked):
                unread.append(api.reserve(fresh, "key-0002"))
            self.assertEqual(trail_rows(home), [OPENING, RESERVED, OPENING])
        self.assertEqual([code_of(r) for r in unread], [(503, "store_unavailable")] * 5)
        for res in unread:
            self.assertNotIn("nothing was recorded", res.text)

    def test_desktop_probe_readback_a_receipt_promotes_no_support_and_reads_write_nothing(self):
        api = Desktop()
        with owner_home() as home:
            before = api.client.get(f"{API}/status").json()["decision_support"]
            test, body = api.reserved("decline")
            api.submit(test["id"], body)
            api.reserved(key="key-0002")
            rows = trail_rows(home)
            for surface in ("desktop", "dashboard"):
                self.assertEqual(api.view(test["id"], surface).json()["request"]["receipt"]["choice"], "decline")
            after = api.client.get(f"{API}/status").json()["decision_support"]
            self.assertEqual((trail_rows(home), after), (rows, before))
        self.assertEqual((after["desktop"]["state"], after["desktop"]["owner_input"], after["desktop"]["driver"]),
                         ("unproven", False, False))
        self.assertEqual(core.DEMONSTRATED, frozenset())


if __name__ == "__main__":
    unittest.main()
