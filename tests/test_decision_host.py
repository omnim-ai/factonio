"""Unit 1 host-trust: the public `decision_support` capability report (``-k capability``) and the application-level
owner authorization boundary of the disposable decision-host probe (``-k authority``), over the pure core, the
isolated `/api/plugins/factonio` router and the human CLI against throwaway stores (never a live profile)."""

from __future__ import annotations

import argparse
import contextlib
import functools
import io
import json
import re
import sqlite3
import sys
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, WORKER_ORIGINS, isolated_hermes_home, worker_origin

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.entrypoints import commands_decision_host as cli  # noqa: E402
from factonio.runtime import decision_host as dh  # noqa: E402
from factonio.trail.decisions import RESERVED_SYSTEM_DECISIONS, validate_user_decision  # noqa: E402
from factonio.verification import decision_host as core  # noqa: E402
from tests._review_page_checks import drive_review_pages  # noqa: E402
from tests.test_v2_workstreams import API, _client  # noqa: E402

FULL = core.HostFacts(hermes_version="1.0.6", host_admission=True, process_ancestry=True, keyed_injection=True)
BROWSER = "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
PROBE_DECISIONS = ("decision_host_probe", "decision_host_choice", "decision_host_continuation")
TRAIL_DECISIONS = (*PROBE_DECISIONS, "decision_host_reservation")  # a Desktop test's one attempt
OWNER_SHELL = {"SHELL": "/bin/zsh"}  # a readable, unmarked ancestor: the owner's own terminal


class FakeHost:
    def __init__(self, accept: bool = True) -> None:
        self.accept, self.calls = accept, []

    def inject_message(self, content: str, role: str = "user", *, session_key: Optional[str] = None) -> bool:
        self.calls.append((content, role, session_key))
        return self.accept

    def post_message(self, text: str) -> Any:
        raise AssertionError("the probe never posts outside a session")

    def session_surface(self) -> str:
        return ""  # a gateway serving a plugin route, outside any session: keyed routing applies


@contextlib.contextmanager
def owner_home(host: Optional[FakeHost] = None, facts: core.HostFacts = FULL) -> Iterator[Path]:
    """An isolated home whose serving process carries no worker or agent markers, on ``facts``."""
    with isolated_hermes_home() as home, \
            mock.patch.object(dh, "_process_environs", return_value=[{}, OWNER_SHELL]), \
            mock.patch.object(dh, "_serving_environs", return_value=[OWNER_SHELL]), \
            mock.patch.object(dh, "host_facts", return_value=facts), \
            mock.patch("factonio.summaries.worker.get_plugin_host", return_value=host), \
            mock.patch.object(dh, "get_plugin_host", return_value=host):
        yield home


def trail_rows(home: Path) -> list[tuple[str, str]]:
    db = home / "plugin-data" / "factonio" / "trail.db"
    if not db.exists():
        return []
    with contextlib.closing(sqlite3.connect(db)) as conn:
        marks = ",".join("?" * len(TRAIL_DECISIONS))
        return conn.execute(f"SELECT decision, actor FROM decisions WHERE decision IN ({marks}) ORDER BY rowid",
                            TRAIL_DECISIONS).fetchall()


# The generic writers of a previous Factonio sharing the Trail, which did not reserve the probe names: the human
# routes store a canonical phase as ``human``; an agent tool stores any phase as ``worker`` / ``orchestrator``.
PREVIOUS_WRITERS = (("verify", "human"), ("decision_host", "orchestrator"), ("decision_host", "worker"))


def previous_writer_note(decision: str, phase: str, actor: str, **evidence: Any) -> str:
    from factonio.trail import log_decision

    return str(log_decision(decision, phase=phase, actor=actor, why="A previous writer's note.", evidence=evidence,
                            result="accepted")["id"])


def owner_cli() -> core.Caller:
    return core.Caller(surface="cli", worker=False, automation=(), interactive=True)


def headers(ua: Optional[str] = BROWSER, site: str = "same-origin") -> dict[str, str]:
    return {"user-agent": ua or "", "sec-fetch-site": site}


def choice_body(probe: dict[str, Any], choice: str = "confirm", key: str = "key-0001",
                intent: Optional[str] = None) -> dict[str, Any]:
    """A choice carrying the served intent of ``choice`` (or the given ``intent``)."""
    return {"version": probe["version"], "choice": choice, "inputs": {}, "idempotency_key": key,
            "intent": intent_of(probe, choice) if intent is None else intent}


def intent_of(probe: dict[str, Any], choice: str = "confirm") -> str:
    return next(c["intent"] for c in probe["choices"] if c["id"] == choice)


def assert_only_sdk_requests(case: unittest.TestCase, page: dict[str, Any], probe: dict[str, Any], methods: list[str]) -> None:
    """The page made exactly these requests for ``probe``, all through the host SDK; its one POST confirms the served terms."""
    case.assertEqual((page["errors"], page["outside"]), ([], []))
    url = f"{API}/v2/decision-host/probes/{probe['id']}"
    case.assertEqual([(r["method"], r["url"]) for r in page["requests"]],
                     [(m, f"{url}/choices?surface=dashboard" if m == "POST" else f"{url}?surface=dashboard") for m in methods])
    for request in page["requests"]:
        sent, key = request["body"], (request["body"] or {}).get("idempotency_key")
        if request["method"] == "POST":
            case.assertRegex(str(key), r"\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
        case.assertEqual(sent, choice_body(probe, key=str(key)) if request["method"] == "POST" else None)
        case.assertEqual(request["headers"], {"content-type": "application/json"} if sent else {}, "no credential of its own")


class TestCapabilityReport(unittest.TestCase):
    def test_capability_full_host_supports_local_owner_paths_and_reports_session_paths_unproven(self):
        report = core.support_report(FULL)
        self.assertEqual(report["cli"], {"state": "supported", "reason": None, "owner_input": True, "review": True,
                                         "edit_in_place": False, "driver": False})
        self.assertEqual((report["dashboard"]["state"], report["dashboard"]["owner_input"], report["dashboard"]["driver"]),
                         ("unproven", True, False))
        self.assertEqual(report["dashboard"]["reason"], "Not yet demonstrated on a real configuration: driver.")
        desktop = report["desktop"]
        self.assertEqual((desktop["state"], desktop["owner_input"], desktop["review"]), ("unproven", False, True))
        self.assertIn("owner input, driver", desktop["reason"], "Desktop forwarding is the host's, so it needs a demo")
        self.assertFalse(any(report[s]["edit_in_place"] for s in core.SURFACES), "no surface edits a chat message")

    def test_capability_mobile_is_deferred_with_no_owner_controls_whatever_the_host_offers(self):
        everything = frozenset((s, c) for s in core.SURFACES for c in core.CAPABILITIES)
        for facts in (FULL, replace(FULL, demonstrated=everything), replace(FULL, hermes_version=None)):
            mobile = core.support_report(facts)["mobile"]
            self.assertEqual(mobile, {"state": "unavailable", "reason": core.DEFERRED["mobile"], "owner_input": False,
                                      "review": False, "edit_in_place": False, "driver": False})
        self.assertIn("#675", core.DEFERRED["mobile"])
        phone = core.Caller(surface="mobile", worker=False, automation=(), interactive=True)
        self.assertEqual(core.caller_verdict(phone, core.support_report(FULL)).code, "owner_input_unavailable")
        self.assertNotIn("mobile", core.HTTP_SURFACES)

    def test_capability_missing_hermes_makes_every_surface_unavailable(self):
        report = core.support_report(replace(FULL, hermes_version=None))
        for surface, entry in report.items():
            self.assertEqual(entry["state"], "unavailable", surface)
            self.assertIn("#675" if surface == "mobile" else "Hermes host", entry["reason"])
            self.assertFalse(entry["owner_input"], surface)

    def test_capability_partial_host_without_keyed_injection_has_no_driver_but_keeps_owner_input(self):
        report = core.support_report(replace(FULL, keyed_injection=False))
        for surface in ("desktop", "dashboard"):
            self.assertEqual(report[surface]["state"], "unavailable", surface)
            self.assertIn("keyed session injection", report[surface]["reason"])
        self.assertTrue(report["dashboard"]["owner_input"])
        self.assertEqual(report["cli"]["state"], "supported")

    def test_capability_missing_ancestry_or_admission_prevents_the_affected_owner_input(self):
        no_proc = core.support_report(replace(FULL, process_ancestry=False))
        self.assertEqual((no_proc["cli"]["state"], no_proc["cli"]["owner_input"], no_proc["cli"]["review"]),
                         ("unavailable", False, True))
        verdict = core.caller_verdict(owner_cli(), no_proc)
        self.assertEqual(verdict.code, "owner_input_unavailable")
        self.assertIn("process ancestry", verdict.reason)
        # a non-Linux server cannot show an agent started it
        self.assertEqual((no_proc["dashboard"]["state"], no_proc["dashboard"]["owner_input"]), ("unavailable", False))
        web = core.Caller(surface="dashboard", worker=False, automation=(), interactive=True)
        self.assertEqual(core.caller_verdict(web, no_proc).code, "owner_input_unavailable")
        no_gate = core.support_report(replace(FULL, host_admission=False))
        self.assertFalse(no_gate["dashboard"]["owner_input"])
        self.assertEqual(core.caller_verdict(web, no_gate).code, "owner_input_unavailable")

    def test_capability_only_demonstrated_evidence_counts_as_device_coverage(self):
        self.assertEqual(core.DEMONSTRATED, frozenset(), "no device or session path is demonstrated in code yet")
        shown = frozenset({("dashboard", "driver")})
        report = core.support_report(replace(FULL, demonstrated=shown))
        self.assertEqual((report["dashboard"]["state"], report["desktop"]["state"]), ("supported", "unproven"))
        self.assertFalse(core.support_report(replace(FULL, demonstrated=shown, hermes_version=None))["dashboard"]["review"])

    def test_capability_status_route_serves_decision_support_by_surface(self):
        _, client = _client()
        with owner_home():
            res = client.get(f"{API}/status")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(set(body["decision_support"]), set(core.SURFACES))
        self.assertIn("decision_host_probe", body["capabilities"])
        for entry in body["decision_support"].values():
            self.assertEqual(set(entry), {"state", "reason", "owner_input", "review", "edit_in_place", "driver"})
        self.assertEqual(body["decision_support"]["mobile"]["state"], "unavailable")

    def test_capability_status_with_an_unknown_host_is_never_ready(self):
        _, client = _client()
        with isolated_hermes_home(), mock.patch.object(dh, "_hermes_version", return_value=None):
            support = client.get(f"{API}/status").json()["decision_support"]
        self.assertTrue(all(e["state"] == "unavailable" and not e["owner_input"] for e in support.values()))

    def test_capability_cli_status_is_read_only_anywhere(self):
        out = io.StringIO()
        with isolated_hermes_home() as home, mock.patch.object(dh, "host_facts", return_value=FULL), \
                mock.patch("factonio.config.config.is_worker_profile", return_value=True), \
                contextlib.redirect_stdout(out):
            cli.handle_decision_host(argparse.Namespace(action="status", probe_id=None, choice=None,
                                                        driver_session=None), False, PLUGIN_ROOT)
            self.assertEqual(trail_rows(home), [])
        self.assertIn("mobile    unavailable Deferred to omnim-ai/factonio#675", out.getvalue())


class TestAuthorityCore(unittest.TestCase):
    def test_authority_worker_origin_is_refused_in_every_approval_mode(self):
        report = core.support_report(FULL)
        for mode in (None, "off", "smart", "manual", "yolo"):
            for surface in ("dashboard", "cli"):
                caller = core.Caller(surface=surface, worker=True, automation=(), interactive=True,
                                     declared_actor="owner", approval_mode=mode)
                self.assertEqual(core.caller_verdict(caller, report).code, "worker_origin", (mode, surface))

    def test_authority_agent_terminal_markers_refuse_the_cli(self):
        for env in ({"AI_AGENT": "hermes-agent"}, {"HERMES_AGENT": "true"}, {"HERMES_SESSION_KEY": "agent:main"},
                    {"HERMES_GATEWAY_SESSION": "1"}, {"CLAUDECODE": "1"}, {"CI": "true"}):
            markers = core.env_markers([{"PATH": "/bin"}, env])
            self.assertEqual(markers, tuple(env), env)
            caller = replace(owner_cli(), automation=markers)
            self.assertEqual(core.caller_verdict(caller, core.support_report(FULL)).code, "automation_origin")
        self.assertEqual(core.env_markers([{"AI_AGENT": "  "}, {"PATH": "/bin"}]), ())

    def test_authority_only_the_launchers_own_advertisement_is_discounted(self):
        launched = {"PATH": "/bin", "AI_AGENT": "hermes-agent", "HERMES_AGENT": "true"}
        self.assertEqual(core.env_markers(core.caller_environs(launched, [{"SHELL": "/bin/zsh"}])), ())
        for own, ancestors in (({**launched, "HERMES_SESSION_ID": "s1"}, []),
                               ({**launched, "AI_AGENT": "claude-code"}, []),
                               (launched, [{"AI_AGENT": "hermes-agent", "HERMES_EXEC_ASK": "1"}])):
            self.assertTrue(core.env_markers(core.caller_environs(own, ancestors)), (own, ancestors))

    def test_authority_cli_caller_reads_the_terminal_that_launched_hermes(self):
        launched = {"PATH": "/bin", "AI_AGENT": "hermes-agent", "HERMES_AGENT": "true"}
        with mock.patch.dict(dh.os.environ, launched, clear=True), \
                mock.patch("factonio.config.config.is_worker_profile", return_value=False):
            with mock.patch.object(dh, "ancestor_environs", return_value=[{"SHELL": "/bin/zsh"}]):
                owner = dh.cli_caller(interactive=True)
            with mock.patch.object(dh, "ancestor_environs", return_value=[{"HERMES_EXEC_ASK": "1"}]):
                agent = dh.cli_caller(interactive=True)
        self.assertEqual(owner.automation, ())
        self.assertEqual(agent.automation, ("HERMES_EXEC_ASK",))

    def test_authority_an_unreadable_process_chain_is_unknown_provenance_not_an_unmarked_launch(self):
        with mock.patch.object(dh, "ancestor_environs", return_value=[]), \
                mock.patch.object(dh.sys, "platform", "linux"), \
                mock.patch("factonio.config.config.is_worker_profile", return_value=False):
            facts = dh.host_facts()
            cli_caller = dh.cli_caller(interactive=True)
            web_caller = dh.http_caller("dashboard", user_agent=BROWSER, fetch_site="same-origin")
        self.assertFalse(facts.process_ancestry)
        self.assertIn("ancestry:unreadable", cli_caller.automation)
        self.assertIn("ancestry:unreadable", web_caller.automation)
        report = core.support_report(replace(FULL, process_ancestry=facts.process_ancestry))
        self.assertEqual(core.caller_verdict(replace(owner_cli(), automation=()), report).code,
                         "owner_input_unavailable")

    def test_authority_a_gateway_that_ran_turns_still_serves_the_owner_but_not_an_agent_started_server(self):
        # pinned Hermes's gateway sets these on itself at startup and when an agent turn starts in it
        live = {"PATH": "/bin", "AI_AGENT": "hermes-agent", "HERMES_AGENT": "true", "HERMES_EXEC_ASK": "1",
                "HERMES_SESSION_ID": "local-1"}
        with mock.patch.dict(dh.os.environ, live, clear=True), \
                mock.patch("factonio.config.config.is_worker_profile", return_value=False):
            with mock.patch.object(dh, "ancestor_environs", return_value=[{"SHELL": "/bin/zsh"}]):
                owner = dh.http_caller("dashboard", user_agent=BROWSER, fetch_site="same-origin")
            with mock.patch.object(dh, "ancestor_environs", return_value=[{"HERMES_SESSION_KEY": "agent:main"}]):
                agent = dh.http_caller("dashboard", user_agent=BROWSER, fetch_site="same-origin")
        self.assertEqual(owner.automation, ())
        self.assertEqual(agent.automation, ("HERMES_SESSION_KEY",))

    def test_authority_http_and_ui_automation_clients_are_refused(self):
        for ua in ("curl/8.9.1", "python-requests/2.32", "python-httpx/0.28", "Go-http-client/1.1", "testclient",
                   BROWSER.replace("Chrome/", "HeadlessChrome/"), "Mozilla/5.0 Playwright/1.50", None, ""):
            self.assertTrue(core.http_markers(ua, "same-origin"), ua)
        for ua in ("node", "Node", "bun", "deno"):  # stock runtime fetch clients
            self.assertEqual(core.http_markers(ua, None), (f"user-agent:{ua.lower()}",), ua)
        self.assertEqual(core.http_markers(BROWSER, "cross-site"), ("fetch-site:other-page",))
        self.assertEqual(core.http_markers(BROWSER, "same-origin"), ())
        self.assertEqual(core.http_markers(BROWSER, None), ())

    def test_authority_declared_actor_flags_and_approval_mode_never_grant(self):
        report = core.support_report(FULL)
        for caller in (core.Caller("cli", False, (), False, declared_actor="owner", approval_mode="off"),
                       core.Caller("phone", False, (), True, declared_actor="human"),
                       core.Caller("dashboard", False, ("user-agent:curl",), True, declared_actor="owner")):
            self.assertFalse(core.caller_verdict(caller, report).allowed, caller)
        self.assertEqual(core.caller_verdict(owner_cli(), report), core.ALLOWED)

    def test_authority_intent_binds_request_generation_terms_choice_inputs_and_surface(self):
        terms = core.Terms("d_000000000001", 1, "a" * 64, "confirm", {}, "dashboard")
        digest = core.intent_digest(terms)
        self.assertEqual(core.intent_verdict(digest, terms), core.ALLOWED)
        for changed in (replace(terms, request_id="d_000000000002"), replace(terms, generation=2),
                        replace(terms, terms_digest="b" * 64), replace(terms, choice="decline"),
                        replace(terms, inputs={"why": "x"}), replace(terms, audience="mobile")):
            self.assertEqual(core.intent_verdict(digest, changed).code, "intent_mismatch", changed)
        self.assertEqual(core.intent_verdict(digest[:8], terms).code, "intent_mismatch")
        self.assertEqual(core.intent_verdict(None, terms).code, "intent_missing")
        self.assertEqual(core.typed_prefix_verdict(digest[:8].upper(), terms), core.ALLOWED)
        self.assertFalse(core.typed_prefix_verdict(digest[:7], terms).allowed)

    def test_authority_probe_choice_names_are_reserved_from_notes_and_agent_tools(self):
        for name in TRAIL_DECISIONS:
            self.assertIn(name, RESERVED_SYSTEM_DECISIONS)
            with self.assertRaises(ValueError):
                validate_user_decision(name.upper())
        from factonio.entrypoints import agent_tools_schemas
        self.assertNotIn("decision_host", Path(agent_tools_schemas.__file__).read_text(encoding="utf-8"))


class _Http:
    def __init__(self) -> None:
        _, self.client = _client()

    def open(self, session: Optional[str] = "agent:main:local:dm:local-cli-driver") -> dict[str, Any]:
        """Open a probe as the owner's CLI, then read it as the Dashboard serves it (dashboard-bound intents)."""
        probe_id = dh.open_probe(owner_cli(), driver_session=session)["id"]
        res = self.get(probe_id)
        assert res.status_code == 200, res.text
        return dict(res.json()["request"])

    def get(self, probe_id: str, surface: str = "dashboard") -> Any:
        return self.client.get(f"{API}/v2/decision-host/probes/{probe_id}?surface={surface}")

    def post(self, probe_id: str, body: Any, hdrs: Optional[dict[str, str]] = None, surface: str = "dashboard") -> Any:
        return self.client.post(f"{API}/v2/decision-host/probes/{probe_id}/choices?surface={surface}", json=body,
                                headers=headers() if hdrs is None else hdrs)


class TestAuthorityHttp(unittest.TestCase):
    def test_authority_owner_choice_records_once_wakes_the_named_session_and_replays(self):
        api, host = _Http(), FakeHost()
        with owner_home(host) as home:
            probe = api.open()
            first = api.post(probe["id"], choice_body(probe))
            again = api.post(probe["id"], choice_body(probe))
            rows = trail_rows(home)
            view = api.get(probe["id"]).json()["request"]
        self.assertEqual((first.status_code, again.status_code), (201, 200), first.text)
        self.assertEqual(first.json()["receipt"], again.json()["receipt"])
        self.assertEqual((first.json()["replayed"], again.json()["replayed"]), (False, True))
        self.assertEqual(rows, [("decision_host_probe", "cli"), ("decision_host_choice", "human"),
                                ("decision_host_continuation", "human")])
        self.assertEqual([c[2] for c in host.calls], ["agent:main:local:dm:local-cli-driver"])
        self.assertIn(first.json()["receipt"]["id"], host.calls[0][0])
        self.assertEqual((view["state"], view["choices"], view["continuation"]), ("decided", [], "accepted"))

    def test_authority_refused_callers_get_403_before_any_read_and_write_nothing(self):
        api = _Http()
        with owner_home() as home:
            probe = api.open()
            before = trail_rows(home)
            cases = [(headers(ua="curl/8.9.1"), "dashboard"), (headers(ua=None), "dashboard"),
                     (headers(ua="Mozilla/5.0 HeadlessChrome/140.0"), "dashboard"), (headers(site="cross-site"), "dashboard"),
                     (headers(), "cli"), (headers(), "watch"), (headers(), "desktop"), (headers(), "mobile")]
            codes = [api.post(probe["id"], choice_body(probe), h, surface).status_code for h, surface in cases]
            unknown = api.post("d_ffffffffffff", {"garbage": True}, headers(ua="curl/8.9.1")).json()
            with mock.patch("factonio.config.config.is_worker_profile", return_value=True):
                workers = [api.post(probe["id"], choice_body(probe)).status_code]
            for kind in WORKER_ORIGINS:  # the #674 worker origins `is_worker_profile` alone misses
                with self.subTest(origin=kind), worker_origin(kind):
                    workers.append(api.post(probe["id"], choice_body(probe)).status_code)
            self.assertEqual(trail_rows(home), before)
        self.assertEqual(codes, [403] * len(cases))
        self.assertEqual(unknown["detail"]["code"], "forbidden", "403 comes before the target lookup")
        self.assertEqual(workers, [403] * (1 + len(WORKER_ORIGINS)))

    def test_authority_a_server_started_by_an_agent_is_not_the_owners(self):
        api = _Http()
        with owner_home() as home:
            probe = api.open()
            with mock.patch.object(dh, "_serving_environs", return_value=[{"AI_AGENT": "hermes-agent"}]):
                res = api.post(probe["id"], choice_body(probe))
            self.assertEqual(len(trail_rows(home)), 1)
        self.assertEqual((res.status_code, res.json()["detail"]["code"]), (403, "forbidden"))

    def test_authority_stale_invalid_and_competing_inputs_write_nothing(self):
        api = _Http()
        with owner_home(FakeHost()) as home:
            probe = api.open(session=None)
            intent = intent_of(probe)
            results = {
                "other_choice_intent": api.post(probe["id"], choice_body(probe, intent=intent_of(probe, "decline"))),
                "other_surface_intent": api.post(probe["id"], choice_body(probe), surface="desktop"),
                "prefix_intent": api.post(probe["id"], choice_body(probe, intent=intent[:8])),
                "stale_version": api.post(probe["id"], {**choice_body(probe), "version": "2"}),
                "extra_field": api.post(probe["id"], {**choice_body(probe), "actor": "owner"}),
                "no_intent": api.post(probe["id"], {k: v for k, v in choice_body(probe).items() if k != "intent"}),
                "inputs": api.post(probe["id"], {**choice_body(probe), "inputs": {"x": 1}}),
                "unknown_choice": api.post(probe["id"], choice_body(probe, "approve", intent=intent)),
                "blank_key": api.post(probe["id"], choice_body(probe, key=" ")),
                "unknown_probe": api.post("d_ffffffffffff", choice_body(probe)),
            }
            self.assertEqual(len(trail_rows(home)), 1)
            won = api.post(probe["id"], choice_body(probe))
            lost = api.post(probe["id"], choice_body(probe, "decline", key="key-0002"))
            reused = api.post(probe["id"], choice_body(probe, "decline"))
            self.assertEqual([r[0] for r in trail_rows(home)], ["decision_host_probe", "decision_host_choice"])
        codes = {k: (v.status_code, v.json()["detail"]["code"]) for k, v in results.items()}
        self.assertEqual(codes, {"other_choice_intent": (409, "stale_snapshot"), "other_surface_intent": (403, "forbidden"),
                                 "prefix_intent": (409, "stale_snapshot"), "no_intent": (422, "invalid_request"),
                                 "stale_version": (409, "stale_snapshot"), "extra_field": (422, "invalid_request"),
                                 "inputs": (422, "invalid_request"), "unknown_choice": (422, "invalid_request"),
                                 "blank_key": (422, "invalid_request"), "unknown_probe": (404, "not_found")})
        self.assertEqual((won.status_code, lost.status_code, reused.status_code), (201, 409, 409))
        self.assertEqual(lost.json()["detail"]["code"], "conflict")

    def test_authority_a_malformed_idempotency_key_is_refused_twice_and_records_nothing(self):
        absent = object()
        for choice in ("confirm", "decline"):
            for name, key in (("missing", absent), ("null", None), ("empty", ""), ("blank", " "), ("number", 7),
                              ("bool", True), ("list", ["key-0001"]), ("object", {"k": "key-0001"})):
                api, host = _Http(), FakeHost()
                with self.subTest(choice=choice, key=name), owner_home(host) as home:
                    probe = api.open()
                    before = trail_rows(home)
                    body = choice_body(probe, choice)
                    if key is absent:
                        del body["idempotency_key"]
                    else:
                        body["idempotency_key"] = key
                    codes = [(r.status_code, r.json().get("detail", {}).get("code"))
                             for r in (api.post(probe["id"], body), api.post(probe["id"], body))]
                    self.assertEqual(codes, [(422, "invalid_request")] * 2)
                    self.assertEqual(trail_rows(home), before)
                    self.assertEqual(host.calls, [])
                    self.assertEqual(api.get(probe["id"]).json()["request"]["state"], "open")
            api, host = _Http(), FakeHost()
            with self.subTest(choice=choice, key="valid"), owner_home(host) as home:
                probe = api.open()
                first, again = (api.post(probe["id"], choice_body(probe, choice, key="key-valid")) for _ in range(2))
                self.assertEqual((first.status_code, again.status_code), (201, 200), first.text)
                self.assertEqual((first.json()["receipt"], again.json()["replayed"]), (again.json()["receipt"], True))
                self.assertEqual(len(host.calls), 1)
                self.assertEqual([r[0] for r in trail_rows(home)], list(PROBE_DECISIONS))

    def test_authority_every_probe_entry_point_requires_a_well_formed_key_before_any_write(self):
        with owner_home(FakeHost()) as home:
            probe = dh.open_probe(owner_cli(), driver_session=None)
            before = trail_rows(home)
            for key in (None, "", " ", 7):
                with self.subTest(key=key):
                    with self.assertRaises(dh.DecisionRefused) as refused:
                        dh.decide(probe["id"], owner_cli(), choice="confirm", version=probe["version"],
                                  idempotency_key=key, confirm=lambda _terms: core.ALLOWED)
                    self.assertEqual((refused.exception.status, refused.exception.code), (422, "invalid_request"))
                    with self.assertRaises(ValueError):
                        dh.store.record_choice(probe["id"], {"choice": "confirm"}, expires_at=probe["expires_at"],
                                               actor="cli", idempotency_key=key, now=dh._now)
            self.assertEqual(trail_rows(home), before)

    def test_authority_probe_terms_promise_only_what_the_choice_can_do(self):
        api, host = _Http(), FakeHost()
        with owner_home(host):
            silent, named = api.open(session=None), api.open()
            recorded = api.post(silent["id"], choice_body(silent)).json()["request"]
        self.assertIn("No session is notified", silent["effect"])
        self.assertNotIn("sends", silent["effect"])
        self.assertIn("one attempt", named["effect"])
        self.assertIn("not guaranteed", named["effect"])
        self.assertNotEqual(silent["effect"], named["effect"])
        self.assertEqual((recorded["effect"], recorded["continuation"], host.calls),
                         (silent["effect"], "not_requested", []))

    def test_authority_expired_probe_accepts_no_choice(self):
        api = _Http()
        with owner_home() as home:
            probe = dh.open_probe(owner_cli(), driver_session=None,
                                  now=lambda: datetime.now(timezone.utc) - timedelta(hours=1))
            res = api.post(probe["id"], {"version": probe["version"], "choice": "confirm", "inputs": {},
                                         "idempotency_key": "key-0001", "intent": "0" * 64})
            view = api.get(probe["id"]).json()["request"]
            self.assertEqual(len(trail_rows(home)), 1)
        self.assertEqual((res.status_code, view["state"], view["choices"]), (409, "expired", []))

    def test_authority_page_never_offers_a_retry_on_a_probe_that_expired_under_it(self):
        api, host = _Http(), FakeHost()
        def late() -> datetime:
            return datetime.now(timezone.utc) + timedelta(hours=1)
        with owner_home(host) as home:
            probe = api.open()  # read while open, so the click carries a served intent
            with mock.patch.object(dh, "decide", functools.partial(dh.decide, now=late)), \
                    mock.patch.object(dh, "probe_view", functools.partial(dh.probe_view, now=late)):
                refused = api.post(probe["id"], choice_body(probe))
                refreshed = api.get(probe["id"]).json()["request"]
            self.assertEqual((len(trail_rows(home)), host.calls), (1, []))
        self.assertEqual((refused.status_code, refused.json()["detail"]["code"]), (409, "stale_snapshot"))
        self.assertEqual((refreshed["state"], refreshed["receipt"], refreshed["choices"]), ("expired", None, []))
        still_open = {**refreshed, "state": "open"}
        one, two = probe["choices"][1:], probe["choices"]
        views = [(refreshed, "This probe is expired; nothing can be recorded."),
                 (still_open, "This probe is open; nothing can be recorded."),  # no choice served, whatever the state
                 ({**still_open, "choices": one}, "Review the probe and choose again."),
                 ({**still_open, "choices": two}, "Review the probe and choose again.")]
        pages = drive_review_pages([(probe["id"], [(200, {"request": probe}), (409, refused.json()), (200, {"request": now})],
                                     "Confirm") for now, _ in views])
        for (now, then), page in zip(views, pages, strict=True):
            with self.subTest(state=now["state"], choices=len(now["choices"])):
                self.assertEqual(page["ready"]["buttons"], [{"label": c["label"], "disabled": False} for c in two])
                assert_only_sdk_requests(self, page, probe, ["GET", "POST", "GET"])
                self.assertEqual(page["settled"], {
                    "status": [f"Not recorded: {refused.json()['detail']['message']} {then}"],
                    "buttons": [{"label": c["label"], "disabled": False} for c in now["choices"]]})

    def test_authority_undelivered_continuation_is_recorded_not_retried(self):
        api, host = _Http(), FakeHost(accept=False)
        with owner_home(host) as home:
            probe = api.open()
            res = api.post(probe["id"], choice_body(probe))
            self.assertEqual(trail_rows(home)[-1], ("decision_host_continuation", "human"))
        self.assertEqual((res.status_code, res.json()["request"]["continuation"], len(host.calls)),
                         (201, "not_delivered", 1))

    def test_authority_lost_continuation_outcome_reads_unknown_at_once_and_is_never_resent(self):
        api, host = _Http(), FakeHost()
        with owner_home(host) as home:
            probe = api.open()
            with mock.patch.object(dh.store, "record_continuation", side_effect=sqlite3.OperationalError("locked")):
                first = api.post(probe["id"], choice_body(probe))
            reads = [api.get(probe["id"]).json()["request"], dh.probe_view(probe["id"], "cli")]
            again = api.post(probe["id"], choice_body(probe))
            rows = [r[0] for r in trail_rows(home)]
        self.assertEqual((first.status_code, first.json()["request"]["continuation"]), (201, "unknown"))
        self.assertEqual([r["continuation"] for r in reads], ["unknown", "unknown"], "a reload needs no replay")
        self.assertEqual([r["receipt"] for r in reads], [first.json()["receipt"]] * 2)
        self.assertEqual((again.status_code, again.json()["request"]["continuation"]), (200, "unknown"))
        self.assertEqual(rows, ["decision_host_probe", "decision_host_choice"], "nothing guesses the lost outcome")
        self.assertEqual(len(host.calls), 1, "the notice is never sent twice")

    def test_authority_previous_writer_notes_neither_decide_a_probe_nor_block_the_owner_choice(self):
        api, host = _Http(), FakeHost()
        with owner_home(host):
            probe = api.open()
            notes = [previous_writer_note(dh.store.CHOICE_DECISION, phase, actor, probe_id=probe["id"],
                                          choice="decline", surface="dashboard")
                     for phase, actor in PREVIOUS_WRITERS]
            before = api.get(probe["id"]).json()["request"]
            won = api.post(probe["id"], choice_body(probe))
            replay = api.post(probe["id"], choice_body(probe))
            after = api.get(probe["id"]).json()["request"]
        self.assertEqual((before["state"], before["receipt"], before["continuation"]), ("open", None, "not_started"))
        self.assertEqual([c["id"] for c in before["choices"]], ["confirm", "decline"])
        self.assertEqual((won.status_code, replay.status_code, replay.json()["replayed"]), (201, 200, True), won.text)
        receipt = won.json()["receipt"]
        self.assertNotIn(receipt["id"], notes)
        self.assertEqual((receipt["choice"], replay.json()["receipt"]), ("confirm", receipt))
        self.assertEqual((after["state"], after["receipt"], after["continuation"]), ("decided", receipt, "accepted"))
        self.assertEqual(len(host.calls), 1, "one notice, for the genuine receipt")
        self.assertIn(receipt["id"], host.calls[0][0])

    def test_authority_only_the_winning_receipts_own_outcome_sets_the_continuation(self):
        api = _Http()
        for accept, lost, expected in ((False, False, "not_delivered"), (True, True, "unknown")):
            host = FakeHost(accept=accept)
            with owner_home(host):
                probe = api.open()
                with mock.patch.object(dh.store, "record_continuation",
                                       side_effect=sqlite3.OperationalError("locked") if lost else dh.store.record_continuation):
                    receipt = api.post(probe["id"], choice_body(probe)).json()["receipt"]
                for phase, actor in PREVIOUS_WRITERS:
                    for receipt_id in (receipt["id"], "d_ffffffffffff"):
                        previous_writer_note(dh.store.CONTINUATION_DECISION, phase, actor, probe_id=probe["id"],
                                             receipt_id=receipt_id, accepted=True)
                views = [api.get(probe["id"]).json()["request"], dh.probe_view(probe["id"], "cli")]
                replay = api.post(probe["id"], choice_body(probe))
            self.assertEqual([v["continuation"] for v in views], [expected] * 2, expected)
            self.assertEqual([v["receipt"] for v in views], [receipt] * 2)
            self.assertEqual((replay.status_code, replay.json()["request"]["continuation"]), (200, expected))
            self.assertEqual(len(host.calls), 1, "the notice is attempted once and never resent")

    def test_authority_concurrent_choices_amid_previous_writer_notes_record_exactly_one(self):
        import threading

        with owner_home(FakeHost()) as home:
            probe = dh.open_probe(owner_cli(), driver_session=None)
            for phase, actor in PREVIOUS_WRITERS:
                previous_writer_note(dh.store.CHOICE_DECISION, phase, actor, probe_id=probe["id"], choice="decline")
            start, outcomes = threading.Barrier(4), []

            def claim(n: int) -> None:
                start.wait()
                try:
                    dh.store.record_choice(probe["id"], {"choice": "confirm", "surface": "cli"},
                                           expires_at=probe["expires_at"], actor="cli", idempotency_key=f"key-{n:04}",
                                           now=lambda: datetime.now(timezone.utc))
                    outcomes.append("won")
                except dh.store.ProbeChoiceConflict:
                    outcomes.append("conflict")
            workers = [threading.Thread(target=claim, args=(n,)) for n in range(4)]
            for w in workers:
                w.start()
            for w in workers:
                w.join()
            view = dh.probe_view(probe["id"], "cli")
            owner_rows = [r for r in trail_rows(home) if r == ("decision_host_choice", "cli")]
        self.assertEqual(sorted(outcomes), ["conflict"] * 3 + ["won"])
        self.assertEqual((len(owner_rows), view["state"]), (1, "decided"))

    def test_authority_store_failures_never_deny_a_committed_write(self):
        api, locked = _Http(), sqlite3.OperationalError("locked")
        with owner_home(FakeHost()) as home:
            with mock.patch.object(dh.store, "open_probe", side_effect=locked), self.assertRaises(dh.DecisionRefused) as no_open:
                dh.open_probe(owner_cli(), driver_session=None)
            self.assertEqual(trail_rows(home), [])
            with mock.patch.object(dh.store, "read_probe", side_effect=locked), self.assertRaises(dh.DecisionRefused) as unread:
                dh.open_probe(owner_cli(), driver_session=None)
            probe, driven = api.open(session=None), api.open()
            real = dh.store.read_probe

            def unread_after_commit(body: dict[str, Any], probe_id: str) -> Any:
                reads = iter([real, mock.Mock(side_effect=locked)])
                with mock.patch.object(dh.store, "read_probe", side_effect=lambda *a, **k: next(reads)(*a, **k)):
                    return api.post(probe_id, body)
            lost = unread_after_commit(choice_body(probe), probe["id"])
            again = api.post(probe["id"], choice_body(probe))
            replayed = unread_after_commit(choice_body(probe), probe["id"])
            notified = unread_after_commit(choice_body(driven, "decline", key="key-0009"), driven["id"])
            standing = api.get(driven["id"]).json()["request"]
        self.assertEqual((no_open.exception.status, no_open.exception.message.endswith("nothing was recorded.")), (503, True))
        self.assertEqual(unread.exception.status, 503)
        self.assertIn("opened but could not be read back", unread.exception.message)
        opened = re.search(r"The probe (d_[0-9a-f]{12}) was", unread.exception.message)
        self.assertIsNotNone(opened, unread.exception.message)
        assert opened is not None
        self.assertIn(f"`hermes factonio decision-host show {opened[1]}`", unread.exception.message)
        # A commit whose read-back fails answers with its own receipt: recorded, never an error or unknown.
        self.assertEqual((lost.status_code, lost.json()["request"]["state"]), (201, "decided"))
        receipt = lost.json()["receipt"]
        self.assertEqual((receipt["choice"], receipt["surface"]), ("confirm", "dashboard"))
        self.assertEqual((again.status_code, again.json()["replayed"], again.json()["receipt"]), (200, True, receipt))
        self.assertEqual((replayed.status_code, replayed.json()["receipt"]), (200, receipt))
        self.assertEqual(replayed.json()["request"]["continuation"], "not_requested")
        self.assertEqual(notified.status_code, 201, notified.text)
        self.assertEqual(notified.json()["request"]["continuation"], "accepted")
        self.assertEqual((standing["receipt"], standing["continuation"]), (notified.json()["receipt"], "accepted"))

    def test_authority_a_session_key_the_trail_would_rewrite_is_refused_before_any_write(self):
        host = FakeHost()
        with owner_home(host) as home:
            with self.assertRaises(dh.DecisionRefused) as refused:
                dh.open_probe(owner_cli(), driver_session="agent:main:local:dm:holdout-x")
            self.assertEqual(trail_rows(home), [])
            kept = dh.open_probe(owner_cli(), driver_session="agent:main:local:dm:local-1")
            stored = dh.store.read_probe(kept["id"])["probe"]["evidence"]["driver_session"]
        self.assertEqual((refused.exception.status, refused.exception.code), (422, "invalid_request"))
        self.assertEqual(stored, "agent:main:local:dm:local-1", "the notice targets exactly the named key")

    def test_authority_probe_routes_reject_unknown_query_keys(self):
        api = _Http()
        with owner_home() as home:
            probe = api.open()
            read = api.client.get(f"{API}/v2/decision-host/probes/{probe['id']}?surface=dashboard&unexpected=1")
            post = api.client.post(f"{API}/v2/decision-host/probes/{probe['id']}/choices?surface=dashboard&format=sheet",
                                   json=choice_body(probe), headers=headers())
            self.assertEqual(len(trail_rows(home)), 1)
        self.assertEqual((read.status_code, post.status_code), (422, 422))

    def test_authority_probe_read_refuses_a_surface_no_choice_could_confirm(self):
        api = _Http()
        with owner_home():
            probe = api.open()
            codes = [api.get(probe["id"], surface).status_code for surface in ("watch", "cli", "", "mobile", "desktop")]
        self.assertEqual(codes, [422, 422, 422, 422, 200])


class TestAuthorityContinuation(unittest.TestCase):
    def test_authority_each_choice_continues_only_its_own_named_session_once(self):
        api, host = _Http(), FakeHost()
        driver, sibling = "agent:main:local:dm:local-driver", "agent:main:local:dm:local-sibling"
        with owner_home(host):
            mine, other = api.open(session=driver), api.open(session=sibling)
            first = api.post(mine["id"], choice_body(mine, key="key-mine"))
            replay = api.post(mine["id"], choice_body(mine, key="key-mine"))
            after_mine = [c[2] for c in host.calls]
            api.post(other["id"], choice_body(other, "decline", key="key-other"))
        self.assertEqual((first.status_code, replay.status_code), (201, 200))
        self.assertEqual(after_mine, [driver], "the sibling session gets nothing; a replay sends nothing")
        self.assertEqual([c[2] for c in host.calls], [driver, sibling])
        self.assertIn(mine["id"], host.calls[0][0])
        self.assertNotIn(mine["id"], host.calls[1][0])

    def test_authority_on_the_pinned_host_a_notice_reaches_only_the_named_session_or_none(self):
        """The real Hermes ``PluginContext.inject_message``: a `hermes factonio` CLI process has no gateway, TUI or
        bound REPL, so it declines; a classic REPL host would queue any keyed message into its own REPL, so the
        probe declines there before asking; a gateway receives exactly the named key."""
        from queue import SimpleQueue
        from types import SimpleNamespace

        from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest

        driver, outcomes, routed = "agent:main:local:dm:local-driver", {}, []
        for shape in ("cli_process", "repl_host", "gateway"):
            with self.subTest(shape=shape), owner_home() as home:
                (home / "config.yaml").write_text(
                    "plugins:\n  entries:\n    factonio:\n      allow_gateway_injection: true\n", encoding="utf-8")
                manager = PluginManager()
                ctx = PluginContext(PluginManifest(name="factonio"), manager)
                repl = SimpleNamespace(_agent_running=False, _pending_input=SimpleQueue(), _interrupt_queue=SimpleQueue())
                if shape == "repl_host":
                    manager._cli_ref = repl
                if shape == "gateway":
                    manager.set_gateway_message_injector(self, lambda **target: routed.append(target) or True)
                api = _Http()
                probe = api.open(session=driver)
                with mock.patch("factonio.summaries.worker.get_plugin_host", return_value=ctx), \
                        mock.patch.object(dh, "get_plugin_host", return_value=ctx):
                    outcomes[shape] = api.post(probe["id"], choice_body(probe)).json()["request"]["continuation"]
                self.assertTrue(repl._pending_input.empty() and repl._interrupt_queue.empty(), "no REPL gets it")
        self.assertEqual(outcomes, {"cli_process": "not_delivered", "repl_host": "not_delivered", "gateway": "accepted"})
        self.assertEqual([t["session_key"] for t in routed], [driver])

    def test_authority_no_mobile_chat_command_or_chat_message_entry_point_exists(self):
        package = PLUGIN_ROOT / "src" / "factonio"
        uses = [str(path.relative_to(package)) for path in package.rglob("*.py")
                if re.search(r"\b(register_command|a?post_message|post_card)\b", path.read_text(encoding="utf-8"))]
        self.assertEqual(uses, [], "mobile and chat delivery are deferred to #675")
        self.assertFalse(hasattr(dh, "open_from_chat") or hasattr(cli, "register_probe_command"))

    def test_authority_review_is_the_dashboard_page_never_a_raw_api_page(self):
        """The owner reviews on the Dashboard's Factonio page, which reaches the API only through the host SDK's
        `authedFetch`: a browser navigating to the API carries no host sign-in (the host answers 401), so no route
        serves a review page, and the page never handles a credential or renders server text as markup."""
        api = _Http()
        with owner_home():
            probe = api.open()
            raw = api.client.get(f"{API}/v2/decision-host/probes/{probe['id']}?format=sheet")
            accepted = api.post(probe["id"], choice_body(probe))
        self.assertEqual((raw.status_code, raw.json()["detail"]["code"]), (422, "invalid_request"))
        manifest = json.loads((PLUGIN_ROOT / "dashboard" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["tab"], manifest["entry"]), ({"path": "/factonio", "hidden": True}, "review.js"))
        script = (PLUGIN_ROOT / "dashboard" / manifest["entry"]).read_text(encoding="utf-8")
        [page] = drive_review_pages([(probe["id"], [(200, {"request": probe}), (accepted.status_code, accepted.json())],
                                      "Confirm")])
        self.assertEqual(page["registered"], ["factonio"])
        self.assertEqual(page["ready"]["status"], ["Choose once."])
        assert_only_sdk_requests(self, page, probe, ["GET", "POST"])
        self.assertEqual(page["settled"]["buttons"], [])
        self.assertIn(f"Recorded: confirm (receipt {accepted.json()['receipt']['id']})", page["settled"]["status"][0])
        self.assertEqual(re.findall(r"\bfetch\(", script), [], "every request goes through SDK.authedFetch")
        for forbidden in ("__HERMES_SESSION_TOKEN__", "sessionStorage", "localStorage", "document.cookie",
                          "innerHTML", "dangerouslySetInnerHTML", "eval(", "location.assign", "location.href ="):
            self.assertNotIn(forbidden, script)


class TestAuthorityCli(unittest.TestCase):
    def _run(self, action: str, *, probe_id: Optional[str] = None, choice: Optional[str] = None,
             typed: Any = "", tty: bool = True, as_json: bool = False) -> tuple[int, str, str]:
        args = argparse.Namespace(action=action, probe_id=probe_id, choice=choice, driver_session=None)
        out, err, code = io.StringIO(), io.StringIO(), 0
        with mock.patch.object(cli, "_interactive", return_value=tty), \
                mock.patch("builtins.input", side_effect=[typed]), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            try:
                cli.handle_decision_host(args, as_json, PLUGIN_ROOT)
            except SystemExit as exc:
                code = int(exc.code or 0)
        return code, out.getvalue() + err.getvalue(), out.getvalue()

    def test_authority_cli_decide_json_keeps_the_preview_and_prompt_off_stdout(self):
        with owner_home():
            probe = dh.open_probe(owner_cli(), driver_session=None)
            prefix = intent_of(dh.probe_view(probe["id"], "cli"))[:core.INTENT_PREFIX_CHARS]
            code, both, stdout = self._run("decide", probe_id=probe["id"], choice="confirm", typed=prefix, as_json=True)
        self.assertEqual(code, 0, both)
        self.assertIn(f"Type {prefix}", both)
        self.assertEqual(json.loads(stdout)["receipt"]["choice"], "confirm")

    def test_authority_cli_decide_needs_a_terminal_and_the_typed_prefix_of_these_terms(self):
        with owner_home() as home:
            probe = dh.open_probe(owner_cli(), driver_session=None)
            no_tty = self._run("decide", probe_id=probe["id"], choice="confirm", tty=False)
            wrong = self._run("decide", probe_id=probe["id"], choice="confirm", typed="00000000")
            self.assertEqual(len(trail_rows(home)), 1)
            prefix = intent_of(dh.probe_view(probe["id"], "cli"))[:core.INTENT_PREFIX_CHARS]
            ok = self._run("decide", probe_id=probe["id"], choice="confirm", typed=prefix)
            rows = trail_rows(home)
        self.assertEqual(no_tty[0], 1)
        self.assertIn("interactive", no_tty[1])
        self.assertEqual(wrong[0], 1)
        self.assertEqual(ok[0], 0)
        self.assertIn("Recorded.", ok[1])
        self.assertEqual(rows[-1], ("decision_host_choice", "cli"))

    def test_authority_cli_decide_on_a_decided_probe_reports_the_standing_receipt_without_prompting(self):
        host, driver = FakeHost(), "agent:main:local:dm:local-1"
        with owner_home(host) as home:
            probe = dh.open_probe(owner_cli(), driver_session=driver)
            prefix = intent_of(dh.probe_view(probe["id"], "cli"))[:core.INTENT_PREFIX_CHARS]
            self.assertEqual(self._run("decide", probe_id=probe["id"], choice="confirm", typed=prefix)[0], 0)
            receipt, rows = dh.probe_view(probe["id"], "cli")["receipt"], trail_rows(home)
            runs = {}
            with mock.patch.object(dh, "decide", wraps=dh.decide) as submitted:
                for choice in ("confirm", "decline"):
                    runs[choice, "text"] = self._run("decide", probe_id=probe["id"], choice=choice, typed=prefix)
                    runs[choice, "json"] = self._run("decide", probe_id=probe["id"], choice=choice, typed=prefix,
                                                     as_json=True)
            self.assertEqual((trail_rows(home), len(host.calls), submitted.call_count), (rows, 1, 0))
        for (choice, mode), (code, both, stdout) in runs.items():
            with self.subTest(choice=choice, mode=mode):
                self.assertEqual(code, 1)
                self.assertNotIn("Type ", both, "no confirmation is asked for")
                self.assertIn(f"already has an owner choice: confirm (receipt {receipt['id']})", both)
                self.assertIn("Nothing new was recorded.", both)
                for wrong in ("does not match", "stale_snapshot", "Recorded.", "Already recorded"):
                    self.assertNotIn(wrong, both)
                if mode == "json":
                    result = json.loads(stdout)
                    self.assertEqual((result["ok"], result["receipt"], result["request"]["state"]),
                                     (False, receipt, "decided"))

    def test_authority_cli_decide_on_an_expired_probe_still_refuses_as_expired(self):
        with owner_home() as home:
            probe = dh.open_probe(owner_cli(), driver_session=None,
                                  now=lambda: datetime.now(timezone.utc) - timedelta(hours=1))
            code, both, stdout = self._run("decide", probe_id=probe["id"], choice="confirm", as_json=True)
            self.assertEqual(len(trail_rows(home)), 1)
        self.assertEqual((code, json.loads(stdout)["ok"]), (1, False))
        self.assertIn("(expired)", both)
        self.assertIn("expired", json.loads(stdout)["error"])
        self.assertNotIn("Type ", both)
        self.assertNotIn("already has an owner choice", both)

    def test_authority_cli_interrupt_after_submitting_never_claims_nothing_was_recorded(self):
        with owner_home():
            probe = dh.open_probe(owner_cli(), driver_session=None)
            code, both, _ = self._run("decide", probe_id=probe["id"], choice="decline", typed=KeyboardInterrupt())
            again = dh.probe_view(probe["id"], "cli")
        self.assertEqual((code, again["state"]), (1, "open"))
        self.assertIn("Cancelled; nothing was recorded.", both, "an interrupt at the prompt submits nothing")
        with owner_home(FakeHost()):
            probe = dh.open_probe(owner_cli(), driver_session="agent:main:local:dm:local-1")
            prefix = intent_of(dh.probe_view(probe["id"], "cli"))[:core.INTENT_PREFIX_CHARS]
            with mock.patch.object(dh, "_wake", side_effect=KeyboardInterrupt):
                code, both, _ = self._run("decide", probe_id=probe["id"], choice="confirm", typed=prefix)
            after = dh.probe_view(probe["id"], "cli")
        self.assertEqual((code, after["state"]), (1, "decided"))
        self.assertIn("may have been recorded", both)
        self.assertNotIn("nothing was recorded", both)
        real_open = dh.store.open_probe

        def opened_then_interrupted(*args: Any, **kwargs: Any) -> Any:
            real_open(*args, **kwargs)
            raise KeyboardInterrupt
        with owner_home() as home, mock.patch.object(dh.store, "open_probe", side_effect=opened_then_interrupted):
            code, both, _ = self._run("open")
            rows = trail_rows(home)
        self.assertEqual((code, rows), (1, [("decision_host_probe", "cli")]))
        self.assertIn("a probe may have been created", both)
        self.assertNotIn("nothing was recorded", both)

    def test_authority_an_unreadable_trail_after_a_committed_choice_is_unverified_never_unrecorded(self):
        api = _Http()
        with owner_home():
            probe = api.open(session=None)
            self.assertEqual(api.post(probe["id"], choice_body(probe)).status_code, 201)
            with mock.patch.object(dh.store, "read_probe", side_effect=sqlite3.OperationalError("locked")):
                got = api.get(probe["id"])
                code, shown, _ = self._run("show", probe_id=probe["id"])
            after = api.get(probe["id"]).json()["request"]
        self.assertEqual((got.status_code, got.json()["detail"]["code"], code), (503, "store_unavailable", 1))
        for message in (got.json()["detail"]["message"], shown):
            self.assertIn("could not be checked", message)
            self.assertNotIn("nothing was recorded", message)
        self.assertEqual((after["state"], after["receipt"]["choice"]), ("decided", "confirm"))

    def test_authority_cli_open_reports_an_unavailable_store_as_json(self):
        with owner_home(), mock.patch.object(dh.store, "open_probe", side_effect=sqlite3.OperationalError("x")):
            code, _, stdout = self._run("open", as_json=True)
        self.assertEqual((code, json.loads(stdout)["ok"]), (1, False))
        self.assertIn("unavailable", json.loads(stdout)["error"])

    def test_authority_cli_in_an_agent_terminal_is_refused_before_anything_is_read(self):
        with owner_home() as home, \
                mock.patch.object(dh, "_process_environs", return_value=[{"HERMES_SESSION_KEY": "agent:main"}]):
            opened = self._run("open")
            decided = self._run("decide", probe_id="d_ffffffffffff", choice="confirm", typed="x")
            self.assertEqual(trail_rows(home), [])
        self.assertEqual((opened[0], decided[0]), (1, 1))
        self.assertIn("agent terminal", decided[1])
        self.assertNotIn("No such", decided[1])


if __name__ == "__main__":
    unittest.main()
