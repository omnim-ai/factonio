"""Unit 1 host-trust: the public `decision_support` capability report (``-k capability``) and the application-level
owner authorization boundary of the disposable decision-host probe (``-k authority``), over the pure core, the
isolated `/api/plugins/factonio` router and the human CLI against throwaway stores (never a live profile)."""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import importlib.util
import inspect
import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import types
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.entrypoints import commands_decision_host as cli  # noqa: E402
from factonio.runtime import decision_host as dh  # noqa: E402
from factonio.trail.decisions import RESERVED_SYSTEM_DECISIONS, validate_user_decision  # noqa: E402
from factonio.verification import decision_host as core  # noqa: E402
from tests.test_v2_workstreams import API, _client  # noqa: E402

FULL = core.HostFacts(hermes_version="1.0.6", host_admission=True, process_ancestry=True, keyed_injection=True,
                      conversation_messages=True)
BROWSER = "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
PROBE_DECISIONS = ("decision_host_probe", "decision_host_choice", "decision_host_continuation")


class FakeHost:
    def __init__(self, accept: bool = True) -> None:
        self.accept, self.calls = accept, []

    def inject_message(self, content: str, role: str = "user", *, session_key: Optional[str] = None) -> bool:
        self.calls.append((content, role, session_key))
        return self.accept

    def post_message(self, text: str) -> Any:
        raise AssertionError("the probe never posts outside a session")


@contextlib.contextmanager
def owner_home(host: Optional[FakeHost] = None, facts: core.HostFacts = FULL) -> Iterator[Path]:
    """An isolated home whose serving process carries no worker or agent markers, on ``facts``."""
    with isolated_hermes_home() as home, \
            mock.patch.object(dh, "_process_environs", return_value=[]), \
            mock.patch.object(dh, "_serving_environs", return_value=[]), \
            mock.patch.object(dh, "host_facts", return_value=facts), \
            mock.patch.object(dh, "get_plugin_host", return_value=host):
        yield home


def trail_rows(home: Path) -> list[tuple[str, str]]:
    db = home / "plugin-data" / "factonio" / "trail.db"
    if not db.exists():
        return []
    with contextlib.closing(sqlite3.connect(db)) as conn:
        marks = ",".join("?" * len(PROBE_DECISIONS))
        return conn.execute(f"SELECT decision, actor FROM decisions WHERE decision IN ({marks}) ORDER BY rowid",
                            PROBE_DECISIONS).fetchall()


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


class TestCapabilityReport(unittest.TestCase):
    def test_capability_full_host_supports_local_owner_paths_and_reports_device_paths_unproven(self):
        report = core.support_report(FULL)
        self.assertEqual(report["cli"], {"state": "supported", "reason": None, "owner_input": True, "review": True,
                                         "edit_in_place": False, "driver": False})
        self.assertEqual((report["dashboard"]["state"], report["dashboard"]["owner_input"], report["dashboard"]["driver"]),
                         ("unproven", True, False))
        self.assertEqual(report["dashboard"]["reason"], "Not yet demonstrated on a real configuration: driver.")
        desktop = report["desktop"]
        self.assertEqual((desktop["state"], desktop["owner_input"], desktop["review"]), ("unproven", False, True))
        self.assertIn("owner input, driver", desktop["reason"], "Desktop forwarding is the host's, so it needs a demo")
        mobile = report["mobile"]
        self.assertEqual((mobile["state"], mobile["owner_input"], mobile["review"]), ("unproven", True, True))
        self.assertFalse(mobile["edit_in_place"] or mobile["driver"], "no device delivery is claimed without evidence")
        self.assertIn("edit in place, driver", mobile["reason"])

    def test_capability_missing_hermes_makes_every_surface_unavailable(self):
        report = core.support_report(replace(FULL, hermes_version=None))
        for surface, entry in report.items():
            self.assertEqual(entry["state"], "unavailable", surface)
            self.assertIn("Hermes host", entry["reason"])
            self.assertFalse(entry["owner_input"], surface)

    def test_capability_partial_host_without_message_edits_makes_only_mobile_unavailable(self):
        report = core.support_report(replace(FULL, conversation_messages=False))
        self.assertEqual(report["mobile"]["state"], "unavailable")
        self.assertIn("in-place edits", report["mobile"]["reason"])
        self.assertEqual((report["cli"]["state"], report["dashboard"]["state"]), ("supported", "unproven"))

    def test_capability_partial_host_without_keyed_injection_has_no_driver_but_keeps_owner_input(self):
        report = core.support_report(replace(FULL, keyed_injection=False))
        for surface in ("desktop", "dashboard", "mobile"):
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
        no_gate = core.support_report(replace(FULL, host_admission=False))
        self.assertFalse(no_gate["dashboard"]["owner_input"])
        web = core.Caller(surface="dashboard", worker=False, automation=(), interactive=True)
        self.assertEqual(core.caller_verdict(web, no_gate).code, "owner_input_unavailable")

    def test_capability_only_demonstrated_evidence_counts_as_device_coverage(self):
        self.assertEqual(core.DEMONSTRATED, frozenset(), "no device or session path is demonstrated in code yet")
        shown = frozenset(("mobile", c) for c in core.CAPABILITIES) | {("dashboard", "driver")}
        report = core.support_report(replace(FULL, demonstrated=shown))
        self.assertEqual((report["mobile"]["state"], report["dashboard"]["state"]), ("supported", "supported"))
        self.assertEqual(report["desktop"]["state"], "unproven")
        self.assertFalse(core.support_report(replace(FULL, demonstrated=shown, hermes_version=None))["mobile"]["review"])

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
        self.assertNotEqual(body["decision_support"]["mobile"]["state"], "supported")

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
        self.assertIn("mobile    unproven", out.getvalue())


class TestAuthorityCore(unittest.TestCase):
    def test_authority_worker_origin_is_refused_in_every_approval_mode(self):
        report = core.support_report(FULL)
        for mode in (None, "off", "smart", "manual", "yolo"):
            for surface in ("dashboard", "cli", "mobile"):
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

    def test_authority_a_gateway_that_ran_turns_still_serves_the_owner_but_not_an_agent_started_server(self):
        # pinned Hermes's gateway sets these on itself at startup and when an agent turn starts in it
        live = {"PATH": "/bin", "AI_AGENT": "hermes-agent", "HERMES_AGENT": "true", "HERMES_EXEC_ASK": "1",
                "HERMES_SESSION_ID": "local-1"}
        with mock.patch.dict(dh.os.environ, live, clear=True), \
                mock.patch("factonio.config.config.is_worker_profile", return_value=False):
            with mock.patch.object(dh, "ancestor_environs", return_value=[{"SHELL": "/bin/zsh"}]):
                owner = dh.http_caller("mobile", user_agent=BROWSER, fetch_site="same-origin")
            with mock.patch.object(dh, "ancestor_environs", return_value=[{"HERMES_SESSION_KEY": "agent:main"}]):
                agent = dh.http_caller("mobile", user_agent=BROWSER, fetch_site="same-origin")
        self.assertEqual(owner.automation, ())
        self.assertEqual(agent.automation, ("HERMES_SESSION_KEY",))

    def test_authority_http_and_ui_automation_clients_are_refused(self):
        for ua in ("curl/8.9.1", "python-requests/2.32", "python-httpx/0.28", "Go-http-client/1.1", "testclient",
                   BROWSER.replace("Chrome/", "HeadlessChrome/"), "Mozilla/5.0 Playwright/1.50", None, ""):
            self.assertTrue(core.http_markers(ua, "same-origin"), ua)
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
        for name in PROBE_DECISIONS:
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
                                ("decision_host_continuation", "orchestrator")])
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
                     (headers(), "cli"), (headers(), "watch"), (headers(), "desktop")]
            codes = [api.post(probe["id"], choice_body(probe), h, surface).status_code for h, surface in cases]
            unknown = api.post("d_ffffffffffff", {"garbage": True}, headers(ua="curl/8.9.1")).json()
            with mock.patch("factonio.config.config.is_worker_profile", return_value=True):
                worker = api.post(probe["id"], choice_body(probe))
            self.assertEqual(trail_rows(home), before)
        self.assertEqual(codes, [403] * len(cases))
        self.assertEqual(unknown["detail"]["code"], "forbidden", "403 comes before the target lookup")
        self.assertEqual(worker.status_code, 403)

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
                "other_surface_intent": api.post(probe["id"], choice_body(probe), surface="mobile"),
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
        self.assertEqual(codes, {"other_choice_intent": (409, "stale_snapshot"), "other_surface_intent": (409, "stale_snapshot"),
                                 "prefix_intent": (409, "stale_snapshot"), "no_intent": (422, "invalid_request"),
                                 "stale_version": (409, "stale_snapshot"), "extra_field": (422, "invalid_request"),
                                 "inputs": (422, "invalid_request"), "unknown_choice": (422, "invalid_request"),
                                 "blank_key": (422, "invalid_request"), "unknown_probe": (404, "not_found")})
        self.assertEqual((won.status_code, lost.status_code, reused.status_code), (201, 409, 409))
        self.assertEqual(lost.json()["detail"]["code"], "conflict")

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

    def test_authority_undelivered_continuation_is_recorded_not_retried(self):
        api, host = _Http(), FakeHost(accept=False)
        with owner_home(host) as home:
            probe = api.open()
            res = api.post(probe["id"], choice_body(probe))
            self.assertEqual(trail_rows(home)[-1], ("decision_host_continuation", "orchestrator"))
        self.assertEqual((res.status_code, res.json()["request"]["continuation"], len(host.calls)),
                         (201, "not_delivered", 1))

    def test_authority_lost_continuation_outcome_reads_unknown_on_replay_without_a_second_notice(self):
        api, host = _Http(), FakeHost()
        with owner_home(host):
            probe = api.open()
            with mock.patch.object(dh.store, "record_continuation", side_effect=sqlite3.OperationalError("locked")):
                first = api.post(probe["id"], choice_body(probe))
            again = api.post(probe["id"], choice_body(probe))
            later = api.post(probe["id"], choice_body(probe))
        self.assertEqual((first.status_code, first.json()["request"]["continuation"]), (201, "pending"))
        self.assertEqual((again.status_code, again.json()["request"]["continuation"]), (200, "unknown"))
        self.assertEqual(later.json()["request"]["summary"], "unknown")
        self.assertEqual(len(host.calls), 1, "the notice is never sent twice")

    def test_authority_probe_read_refuses_a_surface_no_choice_could_confirm(self):
        api = _Http()
        with owner_home():
            probe = api.open()
            codes = [api.get(probe["id"], surface).status_code for surface in ("watch", "cli", "", "mobile")]
        self.assertEqual(codes, [422, 422, 422, 200])


class FakeSummary:
    def __init__(self, ok: bool = True, fallback: bool = False, delivered: Optional[bool] = None) -> None:
        self.ok, self.fallback, self.delivered, self.edits = ok, fallback, delivered, []

    def edit(self, text: str) -> dict[str, Any]:
        self.edits.append(text)
        seen = {} if self.delivered is None else {"delivered": self.delivered}
        return {"ok": True, "message_id": "m1", "edited": not self.fallback, **seen,
                **({"fallback": True} if self.fallback else {})}


class FakeChat:
    def __init__(self, summary: FakeSummary) -> None:
        self.summary, self.posts = summary, []

    async def post(self, text: str) -> FakeSummary:
        self.posts.append(text)
        return self.summary


# A gateway-owned local session as pinned Hermes hands its command to a plugin (observed on a disposable 050b618
# daemon): platform `local`, a `dm` source whose chat id is the session id, the operator principal as user id.
SID = "local-" + "a" * 64
KEY = f"agent:main:local:dm:{SID}"


def source(platform: str = "local", user_id: Any = "uid:1000", chat_type: Any = "dm", **extra: Any) -> Any:
    """A host `SessionSource` as a plugin command receives it (transport identity only)."""
    fields = {"chat_id": SID, "thread_id": None, "shared_session": False, "is_bot": False, **extra}
    return types.SimpleNamespace(platform=types.SimpleNamespace(value=platform), user_id=user_id, chat_type=chat_type,
                                 **fields)


DM = object()


def chat_open(chat: FakeChat, src: Any = DM, key: str = KEY, platform: str = "local", session_id: str = SID) -> str:
    origin = dh.chat_origin(platform, session_id, source() if src is DM else src)
    return asyncio.run(dh.open_from_chat(session_key=key, origin=origin, post=chat.post))


class TestAuthorityChat(unittest.TestCase):
    def _choose_on_sheet(self, api: _Http, probe_id: str) -> Any:
        probe = api.get(probe_id, "mobile").json()["request"]
        return api.post(probe_id, choice_body(probe, key=f"sheet-{probe_id}"), surface="mobile")

    def test_authority_chat_probe_posts_one_summary_and_updates_it_in_place_after_the_sheet_choice(self):
        api, host, chat = _Http(), FakeHost(), FakeChat(FakeSummary(delivered=True))
        with owner_home(host) as home:
            reply = chat_open(chat)
            probe_id = re.search(r"probe (d_[0-9a-f]{12})", reply).group(1)
            res = self._choose_on_sheet(api, probe_id)
            rows = trail_rows(home)
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(len(chat.posts), 1)
        self.assertIn(f"/api/plugins/factonio/v2/decision-host/probes/{probe_id}?format=sheet", chat.posts[0])
        self.assertEqual(chat.summary.edits, [host.calls[0][0]])
        self.assertIn("via mobile", chat.summary.edits[0])
        self.assertEqual([c[2] for c in host.calls], [KEY], "the notice reaches only the chat's own session")
        body = res.json()["request"]
        self.assertEqual((body["summary"], body["continuation"]), ("updated", "accepted"))
        self.assertEqual([r[0] for r in rows], list(PROBE_DECISIONS))

    def test_authority_chat_summary_is_never_reposted_after_restart_or_reported_edited_on_fallback(self):
        api, chat, fallback = _Http(), FakeChat(FakeSummary()), FakeChat(FakeSummary(fallback=True))
        unseen = FakeChat(FakeSummary(delivered=False))
        with owner_home(FakeHost()):
            lost = re.search(r"d_[0-9a-f]{12}", chat_open(chat)).group(0)
            dh._SUMMARIES.clear()  # a gateway restart drops the host's in-memory message handle
            first = self._choose_on_sheet(api, lost).json()["request"]
            moved = re.search(r"d_[0-9a-f]{12}", chat_open(fallback)).group(0)
            second = self._choose_on_sheet(api, moved).json()["request"]
            nobody = re.search(r"d_[0-9a-f]{12}", chat_open(unseen)).group(0)
            third = self._choose_on_sheet(api, nobody).json()["request"]
        self.assertEqual((first["summary"], len(chat.posts), chat.summary.edits), ("not_live", 1, []))
        self.assertEqual(second["summary"], "posted_new")
        self.assertEqual((third["summary"], len(unseen.posts)), ("no_viewer", 1), "an unseen edit is never reposted")

    def test_authority_summary_handles_of_expired_probes_are_dropped(self):
        now = datetime.now(timezone.utc)
        with mock.patch.dict(dh._SUMMARIES, clear=True):
            dh.register_summary("d_000000000001", FakeSummary(), now + timedelta(minutes=1), now=lambda: now)
            dh.register_summary("d_000000000002", FakeSummary(), now + timedelta(minutes=30), now=lambda: now)
            dh.register_summary("d_000000000003", FakeSummary(), now + timedelta(minutes=30),
                                now=lambda: now + timedelta(minutes=2))
            kept = sorted(dh._SUMMARIES)
        self.assertEqual(kept, ["d_000000000002", "d_000000000003"])

    def test_authority_chat_probe_needs_the_native_chat_and_is_refused_in_workers(self):
        chat = FakeChat(FakeSummary())
        bot_dms = [("telegram", source("telegram", user_id="42", chat_id="42")), ("signal", source("signal")),
                   ("local", source("telegram")), ("telegram", source()), ("", source()), ("api_server", source())]
        with owner_home() as home:
            replies = [chat_open(chat, src, platform=p) for p, src in bot_dms]
            replies.append(chat_open(chat, key=""))
            with mock.patch("factonio.config.config.is_worker_profile", return_value=True):
                replies.append(chat_open(chat))
            self.assertEqual(trail_rows(home), [])
        self.assertEqual(chat.posts, [])
        self.assertTrue(all("nothing was opened" in r.lower() for r in replies), replies)
        self.assertIn("not the native driving chat", replies[0])

    def test_authority_chat_probe_refuses_group_shared_unknown_and_inconsistent_chats_without_effects(self):
        refused = {
            "no source": None, "group": source(chat_type="group"), "channel": source(chat_type="channel"),
            "thread": source(chat_type="thread"), "blank type": source(chat_type=""), "no type": source(chat_type=None),
            "shared": source(shared_session=True), "bot": source(is_bot=True), "no sender": source(user_id=None),
            "blank sender": source(user_id=" "), "numeric sender": source(user_id=1000), "no chat": source(chat_id=""),
            "other session": source(chat_id="local-" + "b" * 64),
        }
        chat = FakeChat(FakeSummary())
        with owner_home(FakeHost()) as home:
            replies = {name: chat_open(chat, src) for name, src in refused.items()}
            replies["no session id"] = chat_open(chat, session_id="")
            self.assertEqual(trail_rows(home), [])
        self.assertEqual(chat.posts, [])
        for name, reply in replies.items():
            self.assertIn("Nothing was opened.", reply, name)
        self.assertIn("private one-to-one chat", replies["group"])
        self.assertIn("could not be verified", replies["no source"])
        self.assertIn("session could not be verified", replies["other session"])

    def test_authority_chat_command_handler_reads_only_the_hosts_calling_session(self):
        registered: dict[str, Any] = {}
        chat = FakeChat(FakeSummary())
        ctx = types.SimpleNamespace(register_command=lambda name, handler, **kw: registered.update({name: handler}),
                                    apost_message=chat.post)
        cli.register_probe_command(ctx)
        handler = registered["factonio-probe"]
        native = {"session_key": KEY, "session_id": SID, "platform": "local"}
        with owner_home(FakeHost()) as home:
            refused = asyncio.run(handler("", **native, source=source(chat_type="group")))
            missing = asyncio.run(handler("", **native))
            self.assertEqual(trail_rows(home), [])
            opened = asyncio.run(handler("", **native, source=source()))
            rows = trail_rows(home)
        self.assertTrue({"source", "session_id", "platform", "session_key"} <= set(inspect.signature(handler).parameters))
        self.assertNotIn("Opened", refused + missing)
        self.assertIn("Opened probe d_", opened)
        self.assertEqual((rows, len(chat.posts)), ([("decision_host_probe", "human")], 1))

    @unittest.skipUnless(importlib.util.find_spec("gateway"), "needs the pinned Hermes gateway on sys.path")
    def test_authority_chat_entry_reads_the_real_hosts_source_through_its_dispatcher(self):
        from gateway.config import Platform
        from gateway.session import SessionSource
        from hermes_cli.plugin_command_dispatch import invoke_plugin_command
        registered: dict[str, Any] = {}
        chat = FakeChat(FakeSummary())
        cli.register_probe_command(types.SimpleNamespace(
            register_command=lambda name, handler, **kw: registered.update({name: handler}), apost_message=chat.post))
        native = SessionSource(platform=Platform.LOCAL, chat_id=SID, chat_type="dm", user_id="uid:1000")
        bot_dm = SessionSource(platform=Platform.TELEGRAM, chat_id="42", chat_type="dm", user_id="42")

        def run(src: Any, platform: str = "local", key: str = KEY) -> str:
            return asyncio.run(invoke_plugin_command(registered["factonio-probe"], "", source=src, session_id=SID,
                                                     session_key=key, platform=platform))
        with owner_home(FakeHost()) as home:
            refused = [run(bot_dm, "telegram", "agent:main:telegram:dm:42"), run(replace(native, chat_type="group")),
                       run(None)]
            self.assertEqual(trail_rows(home), [])
            opened = run(native)
        self.assertTrue(all("Nothing was opened." in r for r in refused), refused)
        self.assertIn("Opened probe d_", opened)
        self.assertEqual(len(chat.posts), 1)

    def test_authority_sheet_is_static_text_rendering_under_a_strict_policy(self):
        api = _Http()
        with owner_home():
            probe = api.open()
            page = api.client.get(f"{API}/v2/decision-host/probes/{probe['id']}?format=sheet")
            bad = api.client.get(f"{API}/v2/decision-host/probes/{probe['id']}?format=html")
        self.assertEqual((page.status_code, bad.status_code), (200, 422))
        self.assertTrue(page.headers["content-type"].startswith("text/html"))
        policy = page.headers["content-security-policy"]
        script = page.text.partition("<script>")[2].rpartition("</script>")[0]
        self.assertTrue(script.strip(), "the sheet carries one inline script")
        digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
        self.assertIn(f"script-src 'sha256-{digest}'", policy)
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertNotIn(probe["id"], page.text, "the page embeds no probe data")
        self.assertNotIn("innerHTML", script)

    @unittest.skipUnless(shutil.which("node"), "needs node to run the sheet script")
    def test_authority_sheet_reports_an_unknown_outcome_when_the_lost_answer_cannot_be_read_back(self):
        from dashboard.decision_host_sheet import SHEET_SCRIPT
        statuses = {after: run_sheet(SHEET_SCRIPT, after) for after in ("unreadable", "open", "recorded")}
        self.assertTrue(statuses["unreadable"].startswith("Outcome unknown: the request did not complete."),
                        statuses)
        self.assertTrue(statuses["open"].startswith("Not recorded: the request did not complete."), statuses)
        self.assertTrue(statuses["recorded"].startswith("Recorded: confirm (receipt d_000000000009)"), statuses)


# Runs the sheet script under node with a minimal DOM: the first read serves an open probe, the POST of the first
# choice loses its answer, and the recovery read is ``AFTER`` (unreadable, still open, or recorded).
_SHEET_HARNESS = r"""
const AFTER = process.argv[1];
const el = () => ({ textContent: "", kids: [], replaceChildren() { this.kids = []; }, append(b) { this.kids.push(b); },
                    querySelectorAll() { return this.kids; }, addEventListener(t, f) { this.click = f; } });
const ids = { status: el(), choices: el(), question: el(), effect: el(), meta: el() };
globalThis.document = { getElementById: (id) => ids[id], createElement: () => el() };
globalThis.location = { pathname: "/api/plugins/factonio/v2/decision-host/probes/d_000000000001" };
const probe = { id: "d_000000000001", version: "1", state: "open", question: "q", effect: "e", expires_at: "x",
                terms_digest: "0".repeat(64), choices: [{ id: "confirm", label: "Confirm", intent: "i" }],
                receipt: null, continuation: "not_started", summary: null };
let reads = 0;
globalThis.fetch = async (url, opts) => {
  if (opts && opts.method === "POST") throw new Error("connection lost");
  reads += 1;
  if (reads > 1 && AFTER === "unreadable") throw new Error("offline");
  const receipt = reads > 1 && AFTER === "recorded"
    ? { id: "d_000000000009", choice: "confirm", surface: "mobile" } : null;
  const request = receipt ? { ...probe, state: "decided", choices: [], receipt, continuation: "accepted" } : probe;
  return { ok: true, status: 200, json: async () => ({ request }) };
};
eval(SCRIPT);
setTimeout(() => { ids.choices.kids[0].click(); setTimeout(() => process.stdout.write(ids.status.textContent), 50); }, 50);
"""


def run_sheet(script: str, after: str) -> str:
    code = _SHEET_HARNESS.replace("eval(SCRIPT);", f"eval({json.dumps(script)});")
    done = subprocess.run(["node", "-e", code, after], capture_output=True, text=True, timeout=30, check=True)
    return done.stdout


class TestAuthorityCli(unittest.TestCase):
    def _run(self, action: str, *, probe_id: Optional[str] = None, choice: Optional[str] = None,
             typed: str = "", tty: bool = True, as_json: bool = False) -> tuple[int, str, str]:
        args = argparse.Namespace(action=action, probe_id=probe_id, choice=choice, driver_session=None)
        out, err, code = io.StringIO(), io.StringIO(), 0
        with mock.patch.object(cli, "_interactive", return_value=tty), \
                mock.patch("builtins.input", return_value=typed), contextlib.redirect_stdout(out), \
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
