"""Decision host trust (Domain Operations): the installation's `decision_support` report, the caller facts each
adapter observes, and the disposable probe that proves one owner choice end to end.

Owner amendment 1: Factonio trusts the OS, the Hermes host and the installed plugin. The host authenticates every
plugin route; Factonio additionally refuses worker, agent, agent-terminal and known automation callers and records
only an explicit choice bound to the exact probe, generation, terms, choice and surface
(`verification.decision_host`). It cannot detect a process with the owner's OS access deliberately impersonating the
owner, and it never claims attested human presence.

A probe's only effects are its own reserved Trail rows (`trail.decision_host`) and, after a new choice commits, one
fixed notice to the session key the owner named when opening it, through the host's public keyed
``inject_message``. Host acceptance is recorded as accepted, never as proof that the session acted. Mobile is
deferred (omnim-ai/factonio#675): no chat command, chat message or phone page is offered.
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
from ..summaries import get_plugin_host
from ..trail import decision_host as store
from ..trail import scrub_public
from ..verification.decision_host import (
    HTTP_SURFACES,
    INTENT_PREFIX_CHARS,
    Caller,
    HostFacts,
    Terms,
    Verdict,
    caller_environs,
    caller_verdict,
    env_markers,
    http_markers,
    intent_digest,
    request_verdict,
    support_report,
    terms_digest,
)

PROBE_TTL = timedelta(minutes=30)
PROBE_CHOICES: tuple[str, ...] = ("confirm", "decline")
PROBE_QUESTION = "Confirm this harmless decision-host probe?"
PROBE_EFFECT = ("Records your choice on the Decision Trail and sends one fixed notice to the session named when the "
                "probe was opened. Nothing else changes.")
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


def _valid_session(driver_session: Optional[str]) -> bool:
    """A well-formed key the Trail stores verbatim (a key its public scrub would rewrite could never be notified)."""
    return driver_session is None or (bool(_SESSION_KEY_RE.fullmatch(driver_session))
                                      and scrub_public(driver_session) == driver_session)


def _open(driver_session: Optional[str], actor: str, surface: str, now: Callable[[], datetime]) -> dict[str, Any]:
    if not _valid_session(driver_session):
        raise DecisionRefused(422, "invalid_request", "The session key is malformed; nothing was recorded.")
    expires = (now() + PROBE_TTL).isoformat()
    try:
        row = store.open_probe({"generation": 1, "question": PROBE_QUESTION, "choices": list(PROBE_CHOICES),
                                "effect": PROBE_EFFECT, "expires_at": expires, "driver_session": driver_session},
                               actor=actor)
    except (sqlite3.Error, OSError):
        raise DecisionRefused(503, "store_unavailable", _UNAVAILABLE) from None
    return _view(_load(str(row["id"]), _UNREAD_OPEN), surface, now())


def open_probe(caller: Caller, *, driver_session: Optional[str], now: Callable[[], datetime] = _now) -> dict[str, Any]:
    """Open one disposable probe for the owner (refused like a decision for any non-owner caller)."""
    _refuse(caller_verdict(caller, support()), 403)
    return _open(driver_session, "cli" if caller.surface == "cli" else "human", caller.surface, now)


@dataclass(frozen=True)
class _Probe:
    record: Mapping[str, Any]

    @property
    def evidence(self) -> Mapping[str, Any]:
        return self.record["probe"]["evidence"]

    @property
    def id(self) -> str:
        return str(self.record["probe"]["id"])

    def digest(self) -> str:
        e = self.evidence
        return terms_digest({k: e.get(k) for k in ("probe_id", "generation", "question", "choices", "effect",
                                                   "expires_at")} | {"driver": e.get("driver_session") is not None})

    def terms(self, choice: str, surface: str) -> Terms:
        return Terms(self.id, int(self.evidence["generation"]), self.digest(), choice, {}, surface)

    def state(self, now: datetime) -> str:
        if self.record["choice"] is not None:
            return "decided"
        return "expired" if now >= datetime.fromisoformat(str(self.evidence["expires_at"])) else "open"


_UNREAD_OPEN = "The probe was opened but could not be read back; check it with decision-host show."
_UNREAD_CHOICE = "The choice was recorded but could not be read back; check the probe again."


def _load(probe_id: str, unavailable: str = _UNAVAILABLE) -> _Probe:
    """The probe's record; ``unavailable`` is the 503 message (after a write it must not deny that write)."""
    try:
        record = store.read_probe(probe_id)
    except (sqlite3.Error, OSError):
        raise DecisionRefused(503, "store_unavailable", unavailable) from None
    if record is None:
        raise DecisionRefused(404, "not_found", "No such decision-host probe.")
    return _Probe(record)


def _outcome(probe: _Probe) -> Optional[Mapping[str, Any]]:
    """The recorded continuation outcome: the newest attempt's, else a recovered ``unknown`` one, else ``None``."""
    rows = [c["evidence"] for c in probe.record["continuations"]]
    known = [e for e in rows if e.get("accepted") is not None]
    return (known or rows or [None])[-1]


def _continuation(probe: _Probe) -> str:
    if probe.evidence.get("driver_session") is None:
        return "not_requested"
    outcome = _outcome(probe)
    if outcome is None:
        return "pending" if probe.record["choice"] is not None else "not_started"
    return {True: "accepted", None: "unknown"}.get(outcome.get("accepted"), "not_delivered")


def _view(probe: _Probe, surface: str, now: datetime) -> dict[str, Any]:
    state, choice = probe.state(now), probe.record["choice"]
    choices = [{"id": c, "label": c.capitalize(), "intent": intent_digest(probe.terms(c, surface))}
               for c in probe.evidence["choices"]] if state == "open" else []
    receipt = None if choice is None else {"id": choice["id"], "choice": choice["evidence"].get("choice"),
                                           "surface": choice["evidence"].get("surface"), "recorded_at": choice["ts"]}
    return {"id": probe.id, "version": str(probe.evidence["generation"]), "kind": "decision_host_probe",
            "state": state, "question": probe.evidence["question"], "effect": probe.evidence["effect"],
            "expires_at": probe.evidence["expires_at"], "terms_digest": probe.digest(),
            "driver": probe.evidence.get("driver_session") is not None, "choices": choices,
            "intent_prefix_chars": INTENT_PREFIX_CHARS, "receipt": receipt, "continuation": _continuation(probe)}


def _read(probe_id: str, surface: str, now: Callable[[], datetime] = _now) -> dict[str, Any]:
    return _view(_load(probe_id), surface, now())


def probe_view(probe_id: str, surface: str, now: Callable[[], datetime] = _now) -> dict[str, Any]:
    """The public view of one probe for ``surface`` (each open choice carries its binding ``intent``)."""
    return _read(probe_id, surface, now)


def result_text(probe_id: str, receipt: Mapping[str, Any]) -> str:
    """The fixed text of the continuation notice of a recorded choice."""
    return (f"Factonio decision-host probe {probe_id}: the owner's choice ({receipt['evidence'].get('choice')}) is "
            f"recorded as receipt {receipt['id']} via {receipt['evidence'].get('surface')}. This was a harmless "
            "test; no action is needed.")


def _wake(probe: _Probe, receipt: Mapping[str, Any]) -> None:
    """After a new choice: send one fixed continuation notice to the named session and record the host's answer."""
    key = probe.evidence.get("driver_session")
    if key is None:
        return
    text = result_text(probe.id, receipt)
    inject = getattr(get_plugin_host(), "inject_message", None)
    try:
        accepted = callable(inject) and inject(text, role="user", session_key=key) is True
    except Exception:  # a host failure is reported as not delivered, never retried blindly
        accepted = False
    try:
        store.record_continuation(probe.id, str(receipt["id"]), accepted=accepted)
    except (sqlite3.Error, OSError):  # the choice stands; a replay records the lost outcome as unknown
        pass


def _recover_continuation(probe: _Probe) -> None:
    """On a replayed choice whose continuation outcome was never recorded: record it as ``unknown`` (the notice may
    or may not have been sent), never sending the notice again."""
    choice = probe.record["choice"]
    if probe.evidence.get("driver_session") is None or choice is None or probe.record["continuations"]:
        return
    with contextlib.suppress(sqlite3.Error, OSError):
        store.record_continuation(probe.id, str(choice["id"]), accepted=None)


def _record(probe: _Probe, terms: Terms, intent: str, key: Any, now: Callable[[], datetime]) -> tuple[Any, bool]:
    evidence = {"generation": terms.generation, "terms_digest": terms.terms_digest, "choice": terms.choice,
                "surface": terms.audience, "intent": intent}
    try:
        return store.record_choice(probe.id, evidence, expires_at=str(probe.evidence["expires_at"]),
                                   actor="cli" if terms.audience == "cli" else "human", idempotency_key=key, now=now)
    except store.ProbeChoiceConflict as exc:
        raise DecisionRefused(409, "conflict", str(exc)) from None
    except ValueError as exc:  # a malformed idempotency key, refused before any write
        raise DecisionRefused(422, "invalid_request", str(exc)) from None
    except (sqlite3.Error, OSError):
        raise DecisionRefused(503, "store_unavailable", _UNAVAILABLE) from None


def decide(probe_id: str, caller: Caller, *, choice: Any, version: Any, idempotency_key: Any,
           confirm: Callable[[Terms], Verdict], now: Callable[[], datetime] = _now) -> dict[str, Any]:
    """Record the owner's one choice on probe ``probe_id``: ``{request, receipt, replayed}``.

    The caller is refused (403) before the probe is read; then an unknown probe is 404, an unknown choice or a
    malformed version 422, a changed version or a confirmation that does not match these exact terms 409
    ``stale_snapshot``, a malformed idempotency key 422, an existing choice, expiry or reused key 409 ``conflict``.
    Every refusal writes nothing."""
    _refuse(caller_verdict(caller, support()), 403)
    probe = _load(probe_id)
    if choice not in probe.evidence["choices"] or not isinstance(version, str):
        raise DecisionRefused(422, "invalid_request", "Unknown choice or malformed version; nothing was recorded.")
    if version != str(probe.evidence["generation"]):
        raise DecisionRefused(409, "stale_snapshot", "The probe changed; review it again.")
    if probe.state(now()) == "expired":
        raise DecisionRefused(409, "stale_snapshot", request_verdict("expired").reason)
    terms = probe.terms(choice, caller.surface)
    _refuse(confirm(terms), 409)
    row, replayed = _record(probe, terms, intent_digest(terms), idempotency_key, now)
    if replayed:
        _recover_continuation(_load(probe_id, _UNREAD_CHOICE))
    else:
        _wake(probe, row)
    view = _view(_load(probe_id, _UNREAD_CHOICE), caller.surface, now())
    return {"request": view, "receipt": view["receipt"], "replayed": replayed}
