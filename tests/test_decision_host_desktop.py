"""The harmless Desktop test (`decision-host open --desktop`): who may open and answer it (``desktop_probe_origin``),
what its one commit writes (``desktop_probe_commit``) and what a read may claim (``desktop_probe_readback``). Mechanics
only, over the isolated CLI, router and throwaway stores: no case here is evidence that an owner used Hermes Desktop."""

from __future__ import annotations

import argparse
import contextlib
import functools
import io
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
    trail_rows,
)

SESSION = "agent:main:local:dm:local-1"
OPENING, CHOICE = ("decision_host_probe", "cli"), ("decision_host_choice", "human")


class Desktop(_Http):
    """The isolated router as Hermes Desktop reaches it: ``?surface=desktop``, a browser-like client."""

    def view(self, probe_id: str, surface: str = "desktop", hdrs: Optional[dict[str, str]] = None) -> Any:
        return self.client.get(f"{API}/v2/decision-host/probes/{probe_id}?surface={surface}",
                               headers=headers() if hdrs is None else hdrs)

    def test(self, **kw: Any) -> dict[str, Any]:
        """A Desktop test the owner's CLI opened, as Desktop reviews it."""
        probe_id = dh.open_probe(owner_cli(), driver_session=None, desktop_test=True, **kw)["id"]
        return dict(self.view(probe_id).json()["request"])

    def submit(self, probe_id: str, body: Any, hdrs: Optional[dict[str, str]] = None, surface: str = "desktop") -> Any:
        return self.post(probe_id, body, hdrs, surface)


def code_of(res: Any) -> tuple[int, Any]:
    return res.status_code, res.json().get("detail", {}).get("code")


def trail(home: Path, sql: str, *params: Any) -> None:
    """Change the throwaway Trail directly, past its append-only triggers, as no Factonio writer can."""
    with contextlib.closing(sqlite3.connect(home / "plugin-data" / "factonio" / "trail.db")) as conn, conn:
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
            conn.execute(f'DROP TRIGGER "{name}"')
        conn.execute(sql, params)


def rewrite(home: Path, row_id: str, **fields: Any) -> None:
    for name, value in fields.items():
        trail(home, f"UPDATE decisions SET evidence_json = json_set(evidence_json, '$.{name}', json(?)) WHERE id = ?",
              json.dumps(value), row_id)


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
def between_read_and_write(change: Any) -> Iterator[None]:
    """Run ``change`` after a submission was judged and before its write transaction starts."""
    real = dh.store.record_choice

    def late(*args: Any, **kwargs: Any) -> Any:
        change()
        return real(*args, **kwargs)
    with mock.patch.object(dh.store, "record_choice", side_effect=late):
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
                                                  "choices", "receipt", "effect")},
                         {"desktop_test": True, "can_submit": False, "state": "open", "driver": False,
                          "continuation": "not_requested", "choices": [], "receipt": None,
                          "effect": core.DESKTOP_TEST_EFFECT})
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
            test = api.test()
            body = choice_body(test)
            before = trail_rows(home)
            with mock.patch.object(dh.store, "read_probe", side_effect=AssertionError("target read")):
                clients = [api.submit(test["id"], sent, hdrs) for sent in (body, ["malformed"]) for hdrs in (
                    headers(ua=None), headers(ua="   "), headers(ua="curl/8.9"), headers(site="cross-site"))]
                with mock.patch.object(dh, "_serving_environs", return_value=[{"HERMES_SESSION_KEY": "agent:main"}]):
                    clients.append(api.submit(test["id"], body))
                with mock.patch.object(dh, "_serving_environs", return_value=[]):
                    clients.append(api.submit(test["id"], body))
                with worker_origin("workspace"):
                    clients.append(api.submit(test["id"], body))
                for facts in (replace(FULL, host_admission=False), replace(FULL, hermes_version=None)):
                    with mock.patch.object(dh, "host_facts", return_value=facts):
                        clients.append(api.submit(test["id"], body))
            unseen = api.view(test["id"], hdrs=headers(ua=None)).json()["request"]
            self.assertEqual(trail_rows(home), before)
        self.assertEqual([code_of(r) for r in clients], [(403, "forbidden")] * len(clients))
        self.assertEqual((unseen["desktop_test"], unseen["can_submit"], unseen["choices"]), (True, False, []))

    def test_desktop_probe_origin_the_exception_reaches_no_ordinary_probe_and_no_other_audience(self):
        api, host = Desktop(), FakeHost()
        with owner_home(host) as home:
            test, plain, driven = api.test(), api.open(session=None), api.open(session=SESSION)
            desktop_plain = api.view(plain["id"]).json()["request"]
            before = trail_rows(home)
            forbidden = [api.submit(p["id"], choice_body(desktop_plain if p is plain else api.view(p["id"]).json()["request"]))
                         for p in (plain, driven)]
            forbidden.append(api.submit(test["id"], choice_body(test), surface="dashboard"))
            forbidden.append(api.client.post(f"{API}/v2/decision-host/probes/{test['id']}/choices",
                                             json=choice_body(test), headers=headers()))
            cli_run = run_cli("decide", test["id"], "--choice", "confirm", "--json")
            elsewhere = [api.view(test["id"], "dashboard").json()["request"], dh.probe_view(test["id"], "cli")]
            self.assertEqual((trail_rows(home), host.calls), (before, []))
            self.assertEqual(api.post(plain["id"], choice_body(plain)).status_code, 201, "ordinary probes still work")
        self.assertEqual([code_of(r) for r in forbidden], [(403, "forbidden")] * 4)
        self.assertEqual((cli_run[0], json.loads(cli_run[1])["ok"]), (1, False))
        self.assertIn("only be answered in Hermes Desktop", cli_run[1])
        self.assertEqual([(v["desktop_test"], v["can_submit"], v["choices"]) for v in elsewhere], [(True, False, [])] * 2)
        self.assertFalse({"desktop_test", "can_submit"} & {*plain, *desktop_plain, *driven})

    def test_desktop_probe_origin_a_stored_opening_that_is_not_exactly_the_template_is_never_answerable(self):
        api = Desktop()
        changes: tuple[dict[str, Any], ...] = (
            {"driver_session": SESSION}, {"purpose": "land"}, {"purpose": None}, {"effect": "Merges the Change."},
            {"question": "Land it?"}, {"choices": ["confirm"]}, {"generation": True}, {"generation": 0},
            {"expires_at": "soon"}, {"expires_at": "2999-01-01T00:00:00"}, {"note": "extra"})
        for change in changes:
            with self.subTest(change=change), owner_home() as home:
                test = api.test()
                rewrite(home, test["id"], **change)
                for surface in ("desktop", "dashboard"):
                    self.assertEqual(code_of(api.submit(test["id"], choice_body(test), surface=surface)), (403, "forbidden"))
                self.assertEqual(code_of(api.view(test["id"])), (503, "store_unavailable"))
                self.assertEqual(trail_rows(home), [OPENING])
        with owner_home() as home:
            test = api.test()
            trail(home, "UPDATE decisions SET actor = 'human' WHERE id = ?", test["id"])
            self.assertEqual(code_of(api.submit(test["id"], choice_body(test))), (403, "forbidden"))


class TestDesktopProbeCommit(unittest.TestCase):
    def test_desktop_probe_commit_records_only_the_named_choice_once_and_replays_it(self):
        for choice in core.PROBE_CHOICES:
            api, host = Desktop(), FakeHost()
            with self.subTest(choice=choice), owner_home(host) as home:
                support = dh.support()
                test = api.test()
                self.assertEqual([c["id"] for c in test["choices"]], ["confirm", "decline"])
                first = api.submit(test["id"], choice_body(test, choice))
                again = api.submit(test["id"], choice_body(test, choice))
                read = api.view(test["id"]).json()["request"]
                self.assertEqual(trail_rows(home), [OPENING, CHOICE])
                self.assertEqual((host.calls, dh.support()), ([], support))
                self.assertFalse(dh.support()["desktop"]["owner_input"] or dh.support()["desktop"]["driver"])
            self.assertEqual((first.status_code, again.status_code), (201, 200), first.text)
            body = first.json()
            self.assertEqual((body["replayed"], again.json()["replayed"]), (False, True))
            self.assertEqual(body["receipt"], again.json()["receipt"])
            self.assertEqual((body["request"], body["request"]["receipt"]), (read, body["receipt"]))
            self.assertEqual((body["receipt"]["choice"], body["receipt"]["surface"]), (choice, "desktop"))
            self.assertEqual({k: read[k] for k in ("question", "effect", "version", "terms_digest", "expires_at")},
                             {k: test[k] for k in ("question", "effect", "version", "terms_digest", "expires_at")})
            self.assertEqual((read["state"], read["can_submit"], read["choices"], read["continuation"]),
                             ("decided", False, [], "not_requested"))

    def test_desktop_probe_commit_refuses_every_other_binding_without_a_receipt(self):
        api = Desktop()
        with owner_home() as home:
            test, other = api.test(), api.test()
            good = choice_body(test)
            dashboard_intent = core.intent_digest(core.Terms(test["id"], 1, test["terms_digest"], "confirm", {}, "dashboard"))
            cases = [({**good, "version": "2"}, 409), ({**good, "version": 1}, 422), ({**good, "choice": "decline"}, 409),
                     ({**good, "choice": "land"}, 422), ({**good, "intent": choice_body(other)["intent"]}, 409),
                     ({**good, "intent": dashboard_intent}, 409), ({**good, "intent": good["intent"][:8]}, 409),
                     ({**good, "intent": ""}, 422), ({**good, "inputs": {"why": "x"}}, 422), ({**good, "inputs": []}, 422),
                     ({**good, "actor": "owner"}, 422), ({**good, "desktop_test": True}, 422),
                     ({k: v for k, v in good.items() if k != "intent"}, 422), ({**good, "idempotency_key": None}, 422)]
            for body, status in cases:
                with self.subTest(body=body):
                    self.assertEqual(api.submit(test["id"], body).status_code, status)
            path = f"{API}/v2/decision-host/probes/{test['id']}/choices"
            for query in ("surface=desktop&surface=desktop", "surface=desktop&owner=1"):
                self.assertEqual(api.client.post(f"{path}?{query}", json=good, headers=headers()).status_code, 422)
            self.assertEqual(code_of(api.submit("d_ffffffffffff", good)), (404, "not_found"))
            self.assertEqual(trail_rows(home), [OPENING, OPENING])
            self.assertEqual(api.submit(test["id"], good).status_code, 201)
            for body in (choice_body(test, "decline"), choice_body(test, key="key-0002")):
                self.assertEqual(code_of(api.submit(test["id"], body)), (409, "conflict"))
            self.assertEqual(code_of(api.submit(other["id"], choice_body(other))), (409, "conflict"), "a reused key")
            self.assertEqual(trail_rows(home), [OPENING, OPENING, CHOICE])

    def test_desktop_probe_commit_revalidates_the_opening_inside_the_write(self):
        def superseded(home: Path, test: dict[str, Any]) -> None:
            api.test()
            trail(home, "UPDATE decisions SET supersedes_id = ? WHERE id != ?", test["id"], test["id"])

        def extended(home: Path, test: dict[str, Any]) -> None:
            rewrite(home, test["id"], expires_at=(datetime.now(timezone.utc) + timedelta(hours=9)).isoformat())
        api = Desktop()
        changes = {"generation": lambda home, test: rewrite(home, test["id"], generation=2), "terms": extended,
                   "session": lambda home, test: rewrite(home, test["id"], driver_session=SESSION),
                   "gone": lambda home, test: trail(home, "UPDATE decisions SET phase = 'verify' WHERE id = ?", test["id"]),
                   "superseded": superseded}
        for name, change in changes.items():
            with self.subTest(change=name), owner_home() as home:
                test = api.test()
                with between_read_and_write(functools.partial(change, home, test)):
                    self.assertEqual(code_of(api.submit(test["id"], choice_body(test))), (409, "conflict"))
                self.assertNotIn(CHOICE, trail_rows(home))
        for name in ("generation", "terms", "superseded"):  # the same changes, already visible to the read
            with self.subTest(before_read=name), owner_home() as home:
                test = api.test()
                changes[name](home, test)
                self.assertEqual(code_of(api.submit(test["id"], choice_body(test))), (409, "stale_snapshot"))
                self.assertNotIn(CHOICE, trail_rows(home))
                if name == "superseded":
                    self.assertFalse(api.view(test["id"]).json()["request"]["can_submit"])

    def test_desktop_probe_commit_expiry_closes_the_test_even_under_contention(self):
        api = Desktop()
        with owner_home() as home:
            test = api.test(now=lambda: datetime.now(timezone.utc) - timedelta(minutes=30))
            self.assertEqual((test["state"], test["can_submit"], test["choices"]), ("expired", False, []))
            intent = core.intent_digest(core.Terms(test["id"], 1, test["terms_digest"], "confirm", {}, "desktop"))
            self.assertEqual(code_of(api.submit(test["id"], choice_body(test, intent=intent))), (409, "stale_snapshot"))
            fresh, caller = api.test(), core.Caller("desktop", False, (), True)
            clock = iter([datetime.now(timezone.utc), datetime.now(timezone.utc) + timedelta(minutes=31)])
            with self.assertRaises(dh.DecisionRefused) as late:
                dh.decide(fresh["id"], caller, choice="confirm", version="1", idempotency_key="key-late",
                          confirm=lambda _terms: core.ALLOWED, now=lambda: next(clock))
            self.assertEqual((late.exception.status, late.exception.code), (409, "conflict"))
            self.assertNotIn(CHOICE, trail_rows(home))

    def test_desktop_probe_commit_concurrent_choices_leave_one_receipt(self):
        api, host = Desktop(), FakeHost()
        with owner_home(host) as home:
            test, start, answers = api.test(), threading.Barrier(6), []

            def submit(n: int) -> None:
                body = choice_body(test, core.PROBE_CHOICES[n % 2], key=f"key-{n // 2:04}-{n % 2}")
                start.wait()
                answers.append(api.submit(test["id"], body))
            threads = [threading.Thread(target=submit, args=(n,)) for n in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            receipt = api.view(test["id"]).json()["request"]["receipt"]
            self.assertEqual((trail_rows(home), host.calls), ([OPENING, CHOICE], []))
        self.assertEqual(sorted(code_of(r) for r in answers), [(201, None)] + [(409, "conflict")] * 5)
        self.assertEqual([r.json()["receipt"] for r in answers if r.status_code == 201], [receipt])


class TestDesktopProbeReadback(unittest.TestCase):
    def test_desktop_probe_readback_answers_a_commit_without_a_later_read(self):
        api = Desktop()
        with owner_home():
            test, real, reads = api.test(), dh.store.read_probe, []

            def once(*args: Any, **kwargs: Any) -> Any:
                reads.append(args)
                if len(reads) > 1:
                    raise sqlite3.OperationalError("locked")
                return real(*args, **kwargs)
            with mock.patch.object(dh.store, "read_probe", side_effect=once):
                res = api.submit(test["id"], choice_body(test))
            read = api.view(test["id"]).json()["request"]
            shown = json.loads(run_cli("show", test["id"], "--json")[1])["request"]
        self.assertEqual((res.status_code, res.json()["request"]), (201, read))
        self.assertEqual(shown, read, "the owner's terminal compares the same terms and receipt")

    def test_desktop_probe_readback_never_shows_a_receipt_of_other_terms(self):
        api = Desktop()
        for change in ({"surface": "dashboard"}, {"choice": "decline"}, {"terms_digest": "0" * 64}, {"generation": 2},
                       {"intent": "0" * 64}, {"surface": None}):
            with self.subTest(change=change), owner_home() as home:
                test = api.test()
                receipt = api.submit(test["id"], choice_body(test)).json()["receipt"]
                rewrite(home, receipt["id"], **change)
                view = api.view(test["id"])
                self.assertEqual(code_of(view), (503, "store_unavailable"))
                self.assertNotIn(receipt["id"], view.text)
                self.assertEqual(code_of(api.submit(test["id"], choice_body(test))), (503, "store_unavailable"))
                self.assertEqual(trail_rows(home), [OPENING, CHOICE])

    def test_desktop_probe_readback_an_unavailable_store_never_denies_an_earlier_commit(self):
        api, locked = Desktop(), sqlite3.OperationalError("locked")
        with owner_home() as home:
            test = api.test()
            with mock.patch.object(dh.store, "read_probe", side_effect=locked):
                unread = [api.view(test["id"]), api.submit(test["id"], choice_body(test))]
            with mock.patch.object(dh.store, "record_choice", side_effect=locked):
                unread.append(api.submit(test["id"], choice_body(test)))
            self.assertEqual(trail_rows(home), [OPENING])
        self.assertEqual([code_of(r) for r in unread], [(503, "store_unavailable")] * 3)
        for res in unread:
            self.assertNotIn("nothing was recorded", res.text)

    def test_desktop_probe_readback_a_receipt_promotes_no_support_and_reads_write_nothing(self):
        api = Desktop()
        with owner_home() as home:
            before = api.client.get(f"{API}/status").json()["decision_support"]
            test = api.test()
            api.submit(test["id"], choice_body(test, "decline"))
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
