"""Decision host trust (Domain Operations): the installation's `decision_support` report, the caller facts each
adapter observes, and the disposable probe that proves one owner choice end to end.

Owner amendment 1: Factonio trusts the OS, the Hermes host and the installed plugin. The host authenticates every
plugin route; Factonio additionally refuses worker, agent, agent-terminal and known automation callers and records
only an explicit choice bound to the exact probe, generation, terms, choice and surface
(`verification.decision_host`). It cannot detect a process with the owner's OS access deliberately impersonating the
owner, and it never claims attested human presence.

A probe's only effects are its own reserved Trail rows (`trail.decision_host`) and, after a new choice commits, one
attempt to queue a fixed notice for the session key the owner named when opening it, through the host's public keyed
``inject_message``, never retried. Host acceptance is recorded as accepted, never as proof that the session acted; a
lost outcome reads ``unknown``. Mobile is deferred (omnim-ai/factonio#675): no chat command, chat message or phone page
is offered.

A Desktop test (``open --desktop``) is the one probe Hermes Desktop may answer before Desktop owner input is
demonstrated. It names no session, notifies nothing and changes no support: its receipt says a choice was recorded for
the Desktop audience, never who or which app sent it.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional

from ..config.config import ancestor_environs, in_worker_context
from ..summaries import get_plugin_host, inject_session_notice
from ..trail import decision_host as store
from ..trail import scrub_public
from ..verification.decision_host import (
    DESKTOP_TEST,
    HTTP_SURFACES,
    INTENT_PREFIX_CHARS,
    INVALID,
    PROBE_CHOICES,
    PROBE_QUESTION,
    Caller,
    HostFacts,
    Terms,
    Verdict,
    caller_environs,
    caller_verdict,
    choice_evidence,
    desktop_test_evidence,
    desktop_test_verdict,
    env_markers,
    http_markers,
    intent_digest,
    probe_purpose,
    request_verdict,
    submission_verdict,
    support_report,
    target_verdict,
    terms_digest,
)

PROBE_TTL = timedelta(minutes=30)
PROBE_EFFECTS = {False: "Records your choice on the Decision Trail. No session is notified; nothing else changes.",
                 True: ("Records your choice on the Decision Trail, then makes one attempt to queue a fixed notice for "
                        "the session named when the probe was opened (delivery is not guaranteed and is never "
                        "retried). Nothing else changes.")}
_SESSION_KEY_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}\Z")
class DecisionRefused(Exception):
    """A refused decision-host request: nothing was written. ``status`` follows the public error contract."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _hermes_version() -> Optional[str]:
    try:
        import hermes_cli
    except ImportError:
        return None
    version = getattr(hermes_cli, "__version__", None)
    return version if isinstance(version, str) and version.strip() else None


def _importable(name: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def host_facts() -> HostFacts:
    """What this process can observe about the installation (read-only). Ancestry counts only when the walk actually
    read an ancestor's environment: an empty walk would make every caller look unmarked."""
    host = get_plugin_host()
    return HostFacts(
        hermes_version=_hermes_version(),
        host_admission=_importable("hermes_cli.dashboard_auth"),
        process_ancestry=sys.platform.startswith("linux") and bool(ancestor_environs()),
        keyed_injection=callable(getattr(host, "inject_message", None)),
    )


def support() -> dict[str, dict[str, Any]]:
    """`GET /status` ``decision_support``: the installation's surfaces, never authority for one caller."""
    return support_report(host_facts())


def _process_environs() -> list[Mapping[str, str]]:
    """This process's environment and its ancestors' initial ones (`caller_environs`, over the `ancestor_environs`
    walk `in_worker_context` already uses)."""
    return caller_environs(os.environ, ancestor_environs())


def _serving_environs() -> list[Mapping[str, str]]:
    """The initial environments of the serving process's ancestors only. A Hermes gateway writes agent session keys
    into its own ``os.environ`` as it runs turns (pinned `agent/agent_init_session.py` sets ``HERMES_SESSION_ID``;
    its startup sets ``HERMES_EXEC_ASK``), so the host's live environment says nothing about who started it; the
    terminal an agent started a server from still shows its markers."""
    return list(ancestor_environs())


def _chain_markers(environs: list[Mapping[str, str]], ancestors: list[Mapping[str, str]]) -> tuple[str, ...]:
    """`env_markers` of ``environs``, plus ``ancestry:unreadable`` when no ancestor environment could be read (an
    unread chain is unknown provenance, never an unmarked launch)."""
    return env_markers(environs) + (() if ancestors else ("ancestry:unreadable",))


def cli_caller(*, interactive: bool) -> Caller:
    """The human CLI caller: worker context, agent-terminal markers on this process chain and a real terminal."""
    environs = _process_environs()
    return Caller(surface="cli", worker=in_worker_context(), automation=_chain_markers(environs, environs[1:]),
                  interactive=interactive)


def http_caller(surface: str, *, user_agent: Optional[str], fetch_site: Optional[str]) -> Caller:
    """One Dashboard / Desktop request. The process chain that started the server must carry no worker or
    agent markers (a server an agent started is not the owner's), and the request must not come from a known
    automated client."""
    serving = _serving_environs()
    markers = http_markers(user_agent, fetch_site) + _chain_markers(serving, serving)
    return Caller(surface=surface if surface in HTTP_SURFACES else "unknown", worker=in_worker_context(),
                  automation=markers, interactive=True)


def _refuse(verdict: Verdict, status: int) -> None:
    if not verdict.allowed:
        raise DecisionRefused(status, "forbidden" if status == 403 else "stale_snapshot", verdict.reason)


def _now() -> datetime:
    return datetime.now(timezone.utc)


_UNAVAILABLE = "The Decision Trail is unavailable; nothing was recorded."
_UNVERIFIED = "The Decision Trail could not be read, so this probe and any recorded choice could not be checked."
_INCONSISTENT = ("The stored opening or receipt of this Desktop test is inconsistent, so the test cannot be shown or "
                 "answered.")
_UNCHECKED = ("The Decision Trail is unavailable, so this choice could not be checked or recorded now; an earlier "
              "submission of it may already be recorded. Check the probe's status before choosing again.")


def _valid_session(driver_session: Optional[str]) -> bool:
    """A well-formed key the Trail stores verbatim (a key its public scrub would rewrite could never be notified)."""
    return driver_session is None or (bool(_SESSION_KEY_RE.fullmatch(driver_session))
                                      and scrub_public(driver_session) == driver_session)


def _probe_evidence(driver_session: Optional[str], expires: str) -> dict[str, Any]:
    return {"generation": 1, "question": PROBE_QUESTION, "choices": list(PROBE_CHOICES),
            "effect": PROBE_EFFECTS[driver_session is not None], "expires_at": expires, "driver_session": driver_session}


def _open(driver_session: Optional[str], desktop_test: bool, actor: str, surface: str,
          now: Callable[[], datetime]) -> dict[str, Any]:
    if desktop_test and driver_session is not None:
        raise DecisionRefused(422, "invalid_request", "A Desktop test takes no session; nothing was recorded.")
    if not _valid_session(driver_session):
        raise DecisionRefused(422, "invalid_request", "The session key is malformed; nothing was recorded.")
    expires = (now() + PROBE_TTL).isoformat()
    try:
        row = store.open_probe(desktop_test_evidence(expires) if desktop_test else _probe_evidence(driver_session, expires),
                               actor=actor)
    except (sqlite3.Error, OSError):
        raise DecisionRefused(503, "store_unavailable", _UNAVAILABLE) from None
    probe_id = str(row["id"])
    return _view(_load(probe_id, _UNREAD_OPEN.format(probe_id=probe_id)), surface, now())


def open_probe(caller: Caller, *, driver_session: Optional[str], desktop_test: bool = False,
               now: Callable[[], datetime] = _now) -> dict[str, Any]:
    """Open one disposable probe for the owner (refused like a decision for any non-owner caller). ``desktop_test``
    opens the sessionless one that only Hermes Desktop can answer."""
    _refuse(caller_verdict(caller, support()), 403)
    return _open(driver_session, desktop_test, "cli" if caller.surface == "cli" else "human", caller.surface, now)


@dataclass(frozen=True)
class _Probe:
    record: Mapping[str, Any]

    @property
    def evidence(self) -> Mapping[str, Any]:
        return self.record["probe"]["evidence"]

    @property
    def id(self) -> str:
        return str(self.record["probe"]["id"])

    @property
    def purpose(self) -> str:
        return probe_purpose(self.evidence, self.record["probe"].get("actor"))

    @property
    def replaced(self) -> bool:
        """A Desktop test whose opening was superseded before any choice."""
        return self.purpose == DESKTOP_TEST and self.record["choice"] is None and bool(self.record["probe"]["is_superseded"])

    def digest(self) -> str:
        e = self.evidence
        bound = {k: e.get(k) for k in ("probe_id", "generation", "question", "choices", "effect", "expires_at")}
        purpose = {"purpose": e["purpose"]} if "purpose" in e else {}
        return terms_digest(bound | purpose | {"driver": e.get("driver_session") is not None})

    def terms(self, choice: str, surface: str) -> Terms:
        return Terms(self.id, int(self.evidence["generation"]), self.digest(), choice, {}, surface)

    def state(self, now: datetime) -> str:
        if self.record["choice"] is not None:
            return "decided"
        return "expired" if now >= datetime.fromisoformat(str(self.evidence["expires_at"])) else "open"


_UNREAD_OPEN = ("The probe {probe_id} was opened but could not be read back; check it with "
                "`hermes factonio decision-host show {probe_id}`.")


def _load(probe_id: str, unavailable: str = _UNAVAILABLE) -> _Probe:
    """The probe's record; ``unavailable`` is the 503 message (after a write it must not deny that write)."""
    try:
        record = store.read_probe(probe_id)
    except (sqlite3.Error, OSError):
        raise DecisionRefused(503, "store_unavailable", unavailable) from None
    if record is None:
        raise DecisionRefused(404, "not_found", "No such decision-host probe.")
    return _Probe(record)


def _continuation(probe: _Probe) -> str:
    """A committed choice's notice attempt runs in the request that committed it, so a choice with no recorded
    outcome lost that evidence: ``unknown`` (it may or may not have been queued; it is never sent again)."""
    if probe.evidence.get("driver_session") is None:
        return "not_requested"
    if probe.record["choice"] is None:
        return "not_started"
    outcome = probe.record["continuation"]
    if outcome is None:
        return "unknown"
    return "accepted" if outcome["evidence"].get("accepted") is True else "not_delivered"


def _consistent(probe: _Probe) -> bool:
    """Whether a purpose-bound opening is exactly a Desktop test and any choice row is that test's own receipt."""
    choice = probe.record["choice"]
    if probe.purpose != DESKTOP_TEST or choice is None:
        return probe.purpose != INVALID
    stored = {k: v for k, v in choice["evidence"].items() if k != "probe_id"}
    return any(stored == choice_evidence(probe.terms(c, "desktop")) for c in PROBE_CHOICES)


def _desktop_test_fields(probe: _Probe, state: str, caller: Optional[Caller]) -> dict[str, bool]:
    """The additive fields of a Desktop test's view (none for an ordinary probe); ``can_submit`` is this request's."""
    if probe.purpose != DESKTOP_TEST:
        return {}
    return {"desktop_test": True, "can_submit": caller is not None and state == "open" and not probe.replaced
            and desktop_test_verdict(caller, host_facts()).allowed}


def _view(probe: _Probe, surface: str, now: datetime, caller: Optional[Caller] = None) -> dict[str, Any]:
    if not _consistent(probe):
        raise DecisionRefused(503, "store_unavailable", _INCONSISTENT)
    state, choice = probe.state(now), probe.record["choice"]
    extra = _desktop_test_fields(probe, state, caller)
    choices = [{"id": c, "label": c.capitalize(), "intent": intent_digest(probe.terms(c, surface))}
               for c in probe.evidence["choices"]] if state == "open" and extra.get("can_submit", True) else []
    receipt = None if choice is None else {"id": choice["id"], "choice": choice["evidence"].get("choice"),
                                           "surface": choice["evidence"].get("surface"), "recorded_at": choice["ts"]}
    return {"id": probe.id, "version": str(probe.evidence["generation"]), "kind": "decision_host_probe",
            "state": state, "question": probe.evidence["question"], "effect": probe.evidence["effect"],
            "expires_at": probe.evidence["expires_at"], "terms_digest": probe.digest(),
            "driver": probe.evidence.get("driver_session") is not None, "choices": choices,
            "intent_prefix_chars": INTENT_PREFIX_CHARS, "receipt": receipt, "continuation": _continuation(probe), **extra}


def probe_view(probe_id: str, surface: str, now: Callable[[], datetime] = _now,
               caller: Optional[Caller] = None) -> dict[str, Any]:
    """The public view of one probe for ``surface`` (each open choice carries its binding ``intent``). An unreadable
    Trail is a 503 that cannot say whether a choice was recorded. A Desktop test serves choices only to a ``caller``
    that may answer it now; every submission is checked again."""
    return _view(_load(probe_id, _UNVERIFIED), surface, now(), caller)


def result_text(probe_id: str, receipt: Mapping[str, Any]) -> str:
    """The fixed text of the continuation notice of a recorded choice."""
    return (f"Factonio decision-host probe {probe_id}: the owner's choice ({receipt['evidence'].get('choice')}) is "
            f"recorded as receipt {receipt['id']} via {receipt['evidence'].get('surface')}. This was a harmless "
            "test; no action is needed.")


def _keyed_route(key: str) -> Optional[str]:
    """``key`` when the host routes an injection by it, else ``None`` (no attempt; recorded not delivered). A classic
    CLI host queues every injection into its own REPL whatever key it names, and reports ``session_surface()``
    ``cli``; a host that cannot say is treated the same."""
    surface = getattr(get_plugin_host(), "session_surface", None)
    return key if callable(surface) and surface() != "cli" else None


def _wake(probe: _Probe, receipt: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """After a new choice: one attempt to queue the fixed notice for the named session; record the host's answer.
    The recorded outcome row, or ``None`` when no session was named or the outcome could not be recorded."""
    key = probe.evidence.get("driver_session")
    if key is None:
        return None
    accepted = inject_session_notice(lambda: _keyed_route(key), lambda: result_text(probe.id, receipt))
    with contextlib.suppress(sqlite3.Error, OSError):  # the choice stands; its outcome then reads unknown
        return store.record_continuation(probe.id, receipt, accepted=accepted)
    return None


def submission(caller: Caller) -> Verdict:
    """Whether ``caller`` may submit a choice at all (`submission_verdict` on this installation)."""
    return submission_verdict(caller, host_facts())


def _record(probe: _Probe, terms: Terms, key: Any, now: Callable[[], datetime]) -> tuple[Any, bool]:
    def still_current(opening: Mapping[str, Any]) -> bool:
        current = _Probe({**probe.record, "probe": opening})
        return current.purpose == DESKTOP_TEST and current.terms(terms.choice, terms.audience) == terms

    try:
        return store.record_choice(probe.id, choice_evidence(terms), expires_at=str(probe.evidence["expires_at"]),
                                   actor="cli" if terms.audience == "cli" else "human", idempotency_key=key, now=now,
                                   still_current=still_current if probe.purpose == DESKTOP_TEST else None)
    except store.ProbeChoiceConflict as exc:
        raise DecisionRefused(409, "conflict", str(exc)) from None
    except ValueError as exc:  # a malformed idempotency key, refused before any write
        raise DecisionRefused(422, "invalid_request", str(exc)) from None
    except (sqlite3.Error, OSError):  # e.g. a write-lock timeout: an earlier identical submission may have committed
        raise DecisionRefused(503, "store_unavailable", _UNCHECKED) from None


def _finish(probe: _Probe, row: Mapping[str, Any], replayed: bool) -> Mapping[str, Any]:
    """The record that answers a committed (or replayed) choice. A Desktop test wakes nothing and is answered from its
    own commit. Any other probe makes its notice attempt, then reads back."""
    if probe.purpose == DESKTOP_TEST:
        return {**probe.record, "choice": row}
    outcome = None if replayed else _wake(probe, row)
    try:
        record = store.read_probe(probe.id)
    except (sqlite3.Error, OSError):
        record = None
    if record is None or record["choice"] is None:
        # The choice committed but the Trail could not be read back: answer from the commit itself, so a recorded
        # choice is never reported as failed or unknown. A replay keeps the notice outcome its first read saw.
        return {**probe.record, "choice": row, "continuation": probe.record["continuation"] if replayed else outcome}
    return record


def decide(probe_id: str, caller: Caller, *, choice: Any, version: Any, idempotency_key: Any,
           confirm: Callable[[Terms], Verdict], now: Callable[[], datetime] = _now) -> dict[str, Any]:
    """Record the owner's one choice on probe ``probe_id``: ``{request, receipt, replayed}``.

    The caller is refused (403) before the probe is read; then an unknown probe is 404, a target this caller may not
    answer (`target_verdict`: a Desktop test only from Desktop, and there nothing else) 403, an unknown choice or a
    malformed version 422, a changed version or a confirmation that does not match these exact terms 409
    ``stale_snapshot``, a malformed idempotency key 422, an existing choice, expiry or reused key 409 ``conflict``.
    Every refusal writes nothing. An unavailable Trail is 503 ``_UNCHECKED``: it cannot rule out that an earlier
    submission of this choice committed. Once the choice commits the answer is its receipt, even when the Trail
    cannot be read back afterwards."""
    _refuse(submission(caller), 403)
    probe = _load(probe_id, _UNCHECKED)
    _refuse(target_verdict(probe.purpose, caller, host_facts()), 403)
    if choice not in probe.evidence["choices"] or not isinstance(version, str):
        raise DecisionRefused(422, "invalid_request", "Unknown choice or malformed version; nothing was recorded.")
    if version != str(probe.evidence["generation"]) or probe.replaced:
        raise DecisionRefused(409, "stale_snapshot", "The probe changed; review it again.")
    if probe.state(now()) == "expired":
        raise DecisionRefused(409, "stale_snapshot", request_verdict("expired").reason)
    terms = probe.terms(choice, caller.surface)
    _refuse(confirm(terms), 409)
    row, replayed = _record(probe, terms, idempotency_key, now)
    view = _view(_Probe(_finish(probe, row, replayed)), caller.surface, now())
    return {"request": view, "receipt": view["receipt"], "replayed": replayed}
