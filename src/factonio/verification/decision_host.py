"""Decision host trust (Pure Core): which owner-decision surfaces this installation supports, and whether one caller
may record an owner choice on one exact set of terms.

Owner amendment 1 (application-level safeguards): Factonio trusts the OS, the Hermes host and the installed plugin.
It requires an explicit owner choice bound to the exact request, generation, terms, choice and inputs, and refuses
worker, agent, agent-terminal and known automation callers whatever their approval mode. It does not detect
deliberate tampering or impersonation by a process with the owner's OS access, and it never claims attested human
presence. A self-declared actor, a flag, prose or an approval mode never grants anything.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional

SURFACES: tuple[str, ...] = ("desktop", "dashboard", "cli", "mobile")
HTTP_SURFACES: tuple[str, ...] = ("desktop", "dashboard")
CAPABILITIES: tuple[str, ...] = ("owner_input", "review", "edit_in_place", "driver")
STATES: tuple[str, ...] = ("supported", "unavailable", "unproven")
# What each surface needs before it is reported supported. No surface here edits a chat message in place.
REQUIRED: Mapping[str, tuple[str, ...]] = {
    "desktop": ("owner_input", "review", "driver"),
    "dashboard": ("owner_input", "review", "driver"),
    "cli": ("owner_input", "review"),
}
# Surfaces this delivery reports unavailable whatever the host offers, with no owner controls (owner amendment 3).
DEFERRED: Mapping[str, str] = {
    "mobile": "Deferred to omnim-ai/factonio#675 pending upstream Hermes support; no mobile owner controls.",
}
# (surface, capability) pairs that depend on a real device, delivery or session and were demonstrated by the owner on
# a real configuration. Empty until the Unit 1 owner checkpoint records evidence: a simulated channel, a test double
# or a preview never adds one.
DEMONSTRATED: frozenset[tuple[str, str]] = frozenset()
# Environment keys that mark an agent, agent terminal, scheduled or CI process (the Hermes terminal exports
# `AI_AGENT` / `HERMES_AGENT` and its session keys to every command it runs).
AGENT_ENV_MARKERS: tuple[str, ...] = (
    "AI_AGENT", "HERMES_AGENT", "HERMES_SESSION_KEY", "HERMES_SESSION_ID", "HERMES_GATEWAY_SESSION",
    "HERMES_CRON_SESSION", "HERMES_EXEC_ASK", "CLAUDECODE", "CODEX_SANDBOX", "CI", "GITHUB_ACTIONS",
)
# Lower-case User-Agent fragments of HTTP clients and browser automation; a browser or the Desktop app carries none.
AUTOMATION_USER_AGENTS: tuple[str, ...] = (
    "curl/", "wget/", "python-requests", "python-httpx", "python-urllib", "aiohttp", "go-http-client", "node-fetch",
    "undici", "axios/", "httpie", "libwww-perl", "postmanruntime", "okhttp", "headlesschrome", "playwright",
    "puppeteer", "selenium", "webdriver", "electron-fetch", "testclient",
)
# The exact values `hermes` and the gateway `setdefault` into their own environment to advertise themselves to their
# children. In the caller's own environment they say nothing about who launched it; an agent terminal still shows
# them, and its session keys, on the initial environment of the shell or tool process that ran ``hermes``.
LAUNCHER_ADVERTISEMENT: Mapping[str, str] = {"AI_AGENT": "hermes-agent", "HERMES_AGENT": "true"}
# Whole User-Agent values of stock clients too short to match a fragment safely (Node's built-in fetch sends `node`).
AUTOMATION_USER_AGENT_VALUES: frozenset[str] = frozenset({"node", "bun", "deno"})
OTHER_PAGE_FETCH_SITES: frozenset[str] = frozenset({"cross-site", "same-site"})
INTENT_PREFIX_CHARS = 8
PROBE_CHOICES: tuple[str, ...] = ("confirm", "decline")


@dataclass(frozen=True)
class HostFacts:
    """Facts the shell observed about this installation; none of them is authority for a caller."""

    hermes_version: Optional[str]
    host_admission: bool  # the host gates plugin routes behind its own sign-in (dashboard auth seam present)
    process_ancestry: bool  # this process could read its ancestors' initial environments (Linux `/proc`)
    keyed_injection: bool  # the host exposes keyed `inject_message` to this plugin
    demonstrated: frozenset[tuple[str, str]] = DEMONSTRATED


_HERMES = "a Hermes host with a known version"
_ANCESTRY = "process ancestry to tell a human launch from an agent terminal"
_ADMISSION = "the host's authenticated plugin routes"
_INJECTION = "keyed session injection"


def _prerequisites(surface: str, capability: str, facts: HostFacts) -> list[str]:
    """The absent host prerequisites of one capability of ``surface``, as safe phrases. Owner input on every surface
    needs process ancestry: the CLI and the server behind the HTTP surfaces are told apart from an agent-started one
    only by their process chain."""
    missing = [] if facts.hermes_version else [_HERMES]
    if capability == "owner_input" and not facts.process_ancestry:
        missing.append(_ANCESTRY)
    if surface == "cli":
        return missing
    missing += [] if facts.host_admission else [_ADMISSION]
    if capability == "driver" and not facts.keyed_injection:
        missing.append(_INJECTION)
    return missing


def _capability(surface: str, capability: str, facts: HostFacts) -> bool:
    """Review, and owner input on the CLI and the Dashboard's Factonio page (``/factonio?probe=<id>``, which reaches
    the host's signed-in plugin routes through the host plugin SDK), are checks Factonio enforces itself, so they count
    once their prerequisites hold. Desktop owner input (the host forwards `ctx.rest` calls as it sees fit) and
    exact-session continuation depend on the real host and session and also need `HostFacts.demonstrated` evidence."""
    if capability not in REQUIRED[surface] or _prerequisites(surface, capability, facts):
        return False
    local = capability == "review" or (capability == "owner_input" and surface != "desktop")
    return local or (surface, capability) in facts.demonstrated


def surface_support(surface: str, facts: HostFacts) -> dict[str, Any]:
    """``{state, reason, owner_input, review, edit_in_place, driver}`` for one surface of this installation."""
    if surface in DEFERRED:
        return {"state": "unavailable", "reason": DEFERRED[surface], **dict.fromkeys(CAPABILITIES, False)}
    caps = {capability: _capability(surface, capability, facts) for capability in CAPABILITIES}
    missing = list(dict.fromkeys(m for c in REQUIRED[surface] for m in _prerequisites(surface, c, facts)))
    if missing:
        return {"state": "unavailable", "reason": "Missing " + "; ".join(missing) + ".", **caps}
    unproven = [c for c in REQUIRED[surface] if not caps[c]]
    if not unproven:
        return {"state": "supported", "reason": None, **caps}
    reason = "Not yet demonstrated on a real configuration: " + ", ".join(c.replace("_", " ") for c in unproven) + "."
    return {"state": "unproven", "reason": reason, **caps}


def support_report(facts: HostFacts) -> dict[str, dict[str, Any]]:
    """`decision_support`: every surface of the current installation (never authority for any one caller)."""
    return {surface: surface_support(surface, facts) for surface in SURFACES}


@dataclass(frozen=True)
class Caller:
    """What the adapter observed about one decision caller. ``declared_actor`` and ``approval_mode`` are recorded
    for the refusal message only: neither ever grants anything."""

    surface: str
    worker: bool
    automation: tuple[str, ...]
    interactive: bool
    declared_actor: Optional[str] = None
    approval_mode: Optional[str] = None


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    code: str
    reason: str


ALLOWED = Verdict(True, "allowed", "")


def env_markers(environs: Iterable[Mapping[str, str]]) -> tuple[str, ...]:
    """The sorted `AGENT_ENV_MARKERS` set non-blank in any of ``environs``."""
    found = {key for env in environs for key in AGENT_ENV_MARKERS if str(env.get(key) or "").strip()}
    return tuple(sorted(found))


def caller_environs(own: Mapping[str, str], ancestors: Iterable[Mapping[str, str]]) -> list[Mapping[str, str]]:
    """The environments `env_markers` reads for one process: its own, less the `LAUNCHER_ADVERTISEMENT` its launcher
    set on itself, then its ancestors' initial environments unchanged (nearest first)."""
    mine = {key: value for key, value in own.items() if LAUNCHER_ADVERTISEMENT.get(key) != value}
    return [mine, *ancestors]


def http_markers(user_agent: Optional[str], fetch_site: Optional[str]) -> tuple[str, ...]:
    """Automation markers of one HTTP request: an absent or automation User-Agent, or a request the browser itself
    says another page made (``Sec-Fetch-Site``)."""
    agent = (user_agent or "").strip().lower()
    markers = [f"user-agent:{frag.rstrip('/')}" for frag in AUTOMATION_USER_AGENTS if frag in agent]
    if agent in AUTOMATION_USER_AGENT_VALUES:
        markers.append(f"user-agent:{agent}")
    if not agent:
        markers.append("user-agent:absent")
    if (fetch_site or "").strip().lower() in OTHER_PAGE_FETCH_SITES:
        markers.append("fetch-site:other-page")
    return tuple(markers)


def caller_verdict(caller: Caller, support: Mapping[str, Mapping[str, Any]]) -> Verdict:
    """Whether ``caller`` may submit an owner choice at all, before any target is read."""
    entry = support.get(caller.surface)
    if entry is None:
        return Verdict(False, "unsupported_surface", "This surface cannot record owner decisions.")
    if not entry.get("owner_input"):
        return Verdict(False, "owner_input_unavailable", str(entry.get("reason") or "Owner input is unavailable."))
    if caller.worker:
        return Verdict(False, "worker_origin", "Owner decisions cannot be recorded from a Factonio worker.")
    if caller.automation:
        return Verdict(False, "automation_origin",
                       "Owner decisions cannot be recorded by an agent, agent terminal or automated client.")
    if not caller.interactive:
        return Verdict(False, "not_interactive", "Owner decisions need an explicit choice in an interactive surface.")
    return ALLOWED


@dataclass(frozen=True)
class Terms:
    """The exact reviewed terms one owner choice is bound to."""

    request_id: str
    generation: int
    terms_digest: str
    choice: str
    inputs: Mapping[str, Any]
    audience: str


def intent_digest(terms: Terms) -> str:
    """The binding digest of ``terms`` (request, generation, terms digest, choice, inputs and audience surface)."""
    raw = json.dumps([terms.request_id, terms.generation, terms.terms_digest, terms.choice, dict(terms.inputs),
                      terms.audience], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def terms_digest(fields: Mapping[str, Any]) -> str:
    """The digest of a request's canonical displayed terms."""
    return hashlib.sha256(json.dumps(dict(fields), sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def intent_verdict(presented: Optional[str], current: Terms) -> Verdict:
    """Whether ``presented`` is the binding digest of exactly the ``current`` terms (no prefix, no other choice)."""
    if not isinstance(presented, str) or not presented:
        return Verdict(False, "intent_missing", "The owner's explicit choice for these exact terms is missing.")
    if presented != intent_digest(current):
        return Verdict(False, "intent_mismatch", "The choice does not match the current terms; review them again.")
    return ALLOWED


def typed_prefix_verdict(typed: Optional[str], current: Terms) -> Verdict:
    """The CLI's explicit confirmation: the owner types the first `INTENT_PREFIX_CHARS` characters of the binding
    digest it was shown (friction bound to these terms, not a credential)."""
    expected = intent_digest(current)[:INTENT_PREFIX_CHARS]
    if (typed or "").strip().lower() != expected:
        return Verdict(False, "intent_mismatch", "The typed confirmation does not match; nothing was recorded.")
    return ALLOWED


def request_verdict(state: str) -> Verdict:
    """Whether a request in ``state`` still accepts a choice."""
    if state == "open":
        return ALLOWED
    if state == "expired":
        return Verdict(False, "expired", "This request expired; nothing was recorded.")
    return Verdict(False, "closed", "This request already has an owner choice.")
