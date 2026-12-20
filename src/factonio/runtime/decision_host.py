"""Decision host trust (Domain Operations): the installation's `decision_support` report, the caller facts each
adapter observes, and the disposable probe that proves one owner choice end to end.

Owner amendment 1: Factonio trusts the OS, the Hermes host and the installed plugin. The host authenticates every
plugin route; Factonio additionally refuses worker, agent, agent-terminal and known automation callers and records
only an explicit choice bound to the exact probe, generation, terms, choice and surface
(`verification.decision_host`). It cannot detect a process with the owner's OS access deliberately impersonating the
owner, and it never claims attested human presence.

A probe's only effects are its own reserved Trail rows (`trail.decision_host`) and, after a new choice commits, one
fixed notice to the session key the owner named when opening it, through the host's public keyed
``inject_message``. Host acceptance is recorded as accepted, never as proof that the session acted.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import sys
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional

from ..config import config as _config
from ..config.config import ancestor_environs, in_worker_context
from ..summaries import get_plugin_host
from ..trail import decision_host as store
from ..verification.decision_host import (
    HTTP_SURFACES,
    INTENT_PREFIX_CHARS,
    Caller,
    ChatOrigin,
    HostFacts,
    Terms,
    Verdict,
    caller_environs,
    caller_verdict,
    chat_verdict,
    env_markers,
    http_markers,
    intent_digest,
    owner_chat_digest,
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
# The live chat summary handle and expiry of each probe opened from a chat, in this gateway process only (the host's
# `post_message` handle cannot be rebuilt after a restart; the outcome then reads ``not_live``).
_SUMMARIES: dict[str, tuple[Any, datetime]] = {}
_SUMMARIES_LOCK = threading.Lock()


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


def _owner_chats() -> frozenset[str]:
    try:
        return store.owner_chats()
    except (sqlite3.Error, OSError):
        raise DecisionRefused(503, "store_unavailable", "The Decision Trail is unavailable; nothing was recorded.") from None


def host_facts() -> HostFacts:
    """What this process can observe about the installation (read-only)."""
    host = get_plugin_host()
    try:
        owner_chat = bool(_owner_chats())
    except DecisionRefused:
        owner_chat = False
    return HostFacts(
        hermes_version=_hermes_version(),
        host_admission=_importable("hermes_cli.dashboard_auth"),
        process_ancestry=sys.platform.startswith("linux"),
        keyed_injection=callable(getattr(host, "inject_message", None)),
        conversation_messages=callable(getattr(host, "post_message", None)),
        owner_chat=owner_chat,
    )


def support() -> dict[str, dict[str, Any]]:
    """`GET /status` ``decision_support``: the installation's surfaces, never authority for one caller."""
    return support_report(host_facts())


def _process_environs() -> list[Mapping[str, str]]:
    """This process's environment and its ancestors' initial ones (`caller_environs`, over the `ancestor_environs`
    walk `in_worker_context` already uses)."""
    return caller_environs(os.environ, ancestor_environs())


def cli_caller(*, interactive: bool) -> Caller:
    """The human CLI caller: worker context, agent-terminal markers on this process chain and a real terminal."""
    return Caller(surface="cli", worker=in_worker_context(), automation=env_markers(_process_environs()),
                  interactive=interactive)


def http_caller(surface: str, *, user_agent: Optional[str], fetch_site: Optional[str]) -> Caller:
    """One Dashboard / Desktop / phone request. The serving process itself must carry no worker or agent markers
    (a server an agent started is not the owner's), and the request must not come from a known automated client."""
    markers = http_markers(user_agent, fetch_site) + env_markers(_process_environs())
    return Caller(surface=surface if surface in HTTP_SURFACES else "unknown", worker=in_worker_context(),
                  automation=markers, interactive=True)


def _refuse(verdict: Verdict, status: int) -> None:
    if not verdict.allowed:
        raise DecisionRefused(status, "forbidden" if status == 403 else "stale_snapshot", verdict.reason)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _open(driver_session: Optional[str], actor: str, surface: str, now: Callable[[], datetime]) -> dict[str, Any]:
    if driver_session is not None and not _SESSION_KEY_RE.fullmatch(driver_session):
        raise DecisionRefused(422, "invalid_request", "The session key is malformed; nothing was recorded.")
    expires = (now() + PROBE_TTL).isoformat()
    row = store.open_probe({"generation": 1, "question": PROBE_QUESTION, "choices": list(PROBE_CHOICES),
                            "effect": PROBE_EFFECT, "expires_at": expires, "driver_session": driver_session},
                           actor=actor)
    return _read(str(row["id"]), surface, now)


def open_probe(caller: Caller, *, driver_session: Optional[str], now: Callable[[], datetime] = _now) -> dict[str, Any]:
    """Open one disposable probe for the owner (refused like a decision for any non-owner caller)."""
    _refuse(caller_verdict(caller, support()), 403)
    return _open(driver_session, "cli" if caller.surface == "cli" else "human", caller.surface, now)


_CHAT_ID_RE = re.compile(r"\A[^\s\x00]{1,256}\Z")


def parse_owner_chat(value: Any) -> tuple[str, str]:
    """``<platform>:<user id>`` as typed by the owner: ``(platform, user_id)``, else a 422 refusal."""
    platform, sep, user_id = str(value or "").partition(":")
    platform = platform.strip().lower()
    if not sep or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", platform) or not _CHAT_ID_RE.fullmatch(user_id):
        raise DecisionRefused(422, "invalid_request", "Name the chat as <platform>:<user id>; nothing was recorded.")
    return platform, user_id


def enroll_owner_chat(caller: Caller, chat: str, *, enrolled: bool, confirm: Callable[[str], bool]) -> dict[str, Any]:
    """Enroll (or revoke) the owner's private chat ``<platform>:<user id>``: an owner caller only, after ``confirm``
    returns true for the exact chat; the Trail keeps only its digest."""
    _refuse(caller_verdict(caller, support()), 403)
    platform, user_id = parse_owner_chat(chat)
    if not confirm(f"{platform}:{user_id}"):
        raise DecisionRefused(409, "stale_snapshot", "The typed confirmation does not match; nothing was recorded.")
    store.set_owner_chat(owner_chat_digest(platform, user_id), enrolled=enrolled)
    return {"chat": f"{platform}:{user_id}", "enrolled": enrolled}


def _text(value: Any) -> str:
    return value if isinstance(value, str) and _CHAT_ID_RE.fullmatch(value) else ""


def chat_origin(source: Any) -> Optional[ChatOrigin]:
    """The documented transport identity of a chat command's ``source`` (`gateway.session.SessionSource`); ``None``
    when the host passed none (a sensitive command then fails closed)."""
    if source is None:
        return None
    platform = getattr(getattr(source, "platform", None), "value", getattr(source, "platform", None))
    shared = getattr(source, "shared_session", False) is not False or getattr(source, "is_bot", False) is not False
    return ChatOrigin(platform=str(platform or "").strip().lower(),
                      chat_type=str(getattr(source, "chat_type", "") or "").strip().lower(),
                      user_id=_text(getattr(source, "user_id", None)), chat_id=_text(getattr(source, "chat_id", None)),
                      shared=shared)


def open_chat_probe(session_key: str, now: Callable[[], datetime] = _now) -> dict[str, Any]:
    """Open one probe from the owner's own chat command, bound to that chat's session. Opening is harmless and
    grants nothing: the choice still needs an owner caller on the authenticated review sheet."""
    if in_worker_context():
        raise DecisionRefused(403, "forbidden", "Probes cannot be opened from a Factonio worker.")
    return _open(session_key, "human", "mobile", now)


def register_summary(probe_id: str, handle: Any, expires_at: datetime, now: Callable[[], datetime] = _now) -> None:
    """Keep the live chat summary handle of ``probe_id`` until its probe expires, for the in-place update after the
    choice; handles of expired probes (which can no longer take a choice) are dropped here."""
    current = now()
    with _SUMMARIES_LOCK:
        for stale in [k for k, (_, until) in _SUMMARIES.items() if until <= current]:
            del _SUMMARIES[stale]
        _SUMMARIES[probe_id] = (handle, expires_at)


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


def _load(probe_id: str) -> _Probe:
    try:
        record = store.read_probe(probe_id)
    except (sqlite3.Error, OSError):
        raise DecisionRefused(503, "store_unavailable", "The Decision Trail is unavailable; nothing was recorded.") from None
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


def _summary(probe: _Probe) -> Optional[str]:
    """The recorded outcome of the chat summary's update, ``None`` before one."""
    outcome = _outcome(probe)
    return str(outcome["summary"]) if outcome and outcome.get("summary") else None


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
            "intent_prefix_chars": INTENT_PREFIX_CHARS, "receipt": receipt, "continuation": _continuation(probe),
            "summary": _summary(probe)}


def _read(probe_id: str, surface: str, now: Callable[[], datetime] = _now) -> dict[str, Any]:
    return _view(_load(probe_id), surface, now())


def probe_view(probe_id: str, surface: str, now: Callable[[], datetime] = _now) -> dict[str, Any]:
    """The public view of one probe for ``surface`` (each open choice carries its binding ``intent``)."""
    return _read(probe_id, surface, now)


def result_text(probe_id: str, receipt: Mapping[str, Any]) -> str:
    """The fixed text of a recorded choice (the chat summary's update and the continuation notice)."""
    return (f"Factonio decision-host probe {probe_id}: the owner's choice ({receipt['evidence'].get('choice')}) is "
            f"recorded as receipt {receipt['id']} via {receipt['evidence'].get('surface')}. This was a harmless "
            "test; no action is needed.")


def _update_summary(probe_id: str, text: str) -> str:
    """Edit the probe's live chat summary in place: ``updated``, ``posted_new`` (the host fell back to a new message),
    ``failed`` or ``not_live`` (no handle in this process, e.g. after a restart). Never posts on its own."""
    with _SUMMARIES_LOCK:
        handle, _ = _SUMMARIES.pop(probe_id, (None, None))
    if handle is None:
        return "not_live"
    try:
        result = handle.edit(text)
    except Exception:  # the host's edit never raises by contract; a failure is reported, never retried
        return "failed"
    if not isinstance(result, Mapping) or not result.get("ok"):
        return "failed"
    return "posted_new" if result.get("fallback") else "updated"


def _wake(probe: _Probe, receipt: Mapping[str, Any]) -> None:
    """After a new choice: update the chat summary in place, then send one fixed continuation notice to the named
    session; both outcomes are recorded."""
    key = probe.evidence.get("driver_session")
    if key is None:
        return
    text = result_text(probe.id, receipt)
    summary = _update_summary(probe.id, text)
    inject = getattr(get_plugin_host(), "inject_message", None)
    try:
        accepted = callable(inject) and inject(text, role="user", session_key=key) is True
    except Exception:  # a host failure is reported as not delivered, never retried blindly
        accepted = False
    try:
        store.record_continuation(probe.id, str(receipt["id"]), accepted=accepted, summary=summary)
    except (sqlite3.Error, OSError):  # the choice stands; a replay records the lost outcome as unknown
        pass


def _recover_continuation(probe: _Probe) -> None:
    """On a replayed choice whose continuation outcome was never recorded: record it as ``unknown`` (the notice may
    or may not have been sent), never sending the notice again."""
    choice = probe.record["choice"]
    if probe.evidence.get("driver_session") is None or choice is None or probe.record["continuations"]:
        return
    with contextlib.suppress(sqlite3.Error, OSError):
        store.record_continuation(probe.id, str(choice["id"]), accepted=None, summary="unknown")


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
        raise DecisionRefused(503, "store_unavailable", "The Decision Trail is unavailable; nothing was recorded.") from None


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
        _recover_continuation(_load(probe_id))
    else:
        _wake(probe, row)
    view = _view(_load(probe_id), caller.surface, now())
    return {"request": view, "receipt": view["receipt"], "replayed": replayed}


SHEET_PATH = "/api/plugins/factonio/v2/decision-host/probes/{probe_id}?format=sheet"


def _webapp_url() -> Optional[str]:
    """The root config's ``webapp.public_url`` when it is a plain ``https://`` origin (read-only), else ``None``."""
    path = _config.get_root_hermes_home_path() / "config.yaml"
    try:
        node = _config.load_yaml_text(path, path.read_text(encoding="utf-8"))
        url = node["webapp"]["public_url"]
    except Exception:  # absent, unreadable or not a mapping: the summary names the path instead
        return None
    ok = isinstance(url, str) and re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?", url)
    return url.rstrip("/") if ok else None


def summary_text(view: Mapping[str, Any]) -> str:
    """The chat summary of a newly opened probe: what it is, where to review it and until when."""
    path = SHEET_PATH.format(probe_id=view["id"])
    base = _webapp_url()
    where = f"{base}{path}" if base else f"your Hermes Webapp at {path}"
    return (f"Factonio decision-host probe {view['id']} (harmless test): {view['question']} "
            f"Review and choose on the signed-in sheet: {where} . Expires {view['expires_at']}.")


def _chat_refusal(session_key: str, source: Any) -> Optional[str]:
    """Why a chat command may not open a probe (before anything is written or posted), else ``None``."""
    try:
        verdict = chat_verdict(chat_origin(source), _owner_chats())
    except DecisionRefused as exc:
        return exc.message
    if not verdict.allowed:
        return verdict.reason
    return None if _SESSION_KEY_RE.fullmatch(session_key or "") else "This chat has no session to continue."


async def open_from_chat(*, session_key: str, source: Any, post: Callable[[str], Any]) -> str:
    """`/factonio-probe` in the owner's enrolled private messaging chat (`chat_verdict`): open a probe bound to that
    chat's session and post its summary there (kept for the in-place update). Any other or unknown chat is refused
    before anything is written or posted. Returns the command's reply."""
    refusal = _chat_refusal(session_key, source)
    if refusal:
        return f"{refusal} Nothing was opened."
    try:
        view = open_chat_probe(session_key)
    except DecisionRefused as exc:
        return f"{exc.message} Nothing was opened."
    try:
        handle = await post(summary_text(view))
    except Exception as exc:  # e.g. `plugins.isolation: host`, where the host refuses conversation messages
        return f"Opened probe {view['id']}, but its summary could not be posted ({type(exc).__name__})."
    if getattr(handle, "ok", False):
        register_summary(str(view["id"]), handle, datetime.fromisoformat(str(view["expires_at"])))
        return f"Opened probe {view['id']}."
    return f"Opened probe {view['id']}, but its summary could not be posted ({getattr(handle, 'error', None)})."
