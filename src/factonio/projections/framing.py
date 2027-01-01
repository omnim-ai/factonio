"""`/v2` Define and Design steps of a workstream (pure, zero I/O): ``framing_steps`` of `GET /v2/workstreams` summaries
and `GET /v2/workstreams/{workstream}` detail, the two framing stages served like a unit's stage flow.

Each step's status comes from the workstream's served ``framing``: the `metrics.workstream_summary` words, except that a
blocked newest card decides its step (`framing_words`). Its cards, latest card, current-attempt timers and arena count
come from the workstream's Define / Design cards outside every unit and its served arenas. `with_needs` links each step
to the first needs-you inbox item on one of its cards.
"""

from __future__ import annotations

from typing import Any, Container, Mapping, Optional, Sequence

from ..metrics.workstream_summary import block_display, design_awaiting
from ..metrics.workstream_summary.core import chrono_key, norm_phase
from .workstream_units import Attempt, Card, WorkstreamFacts, attempts_span, card_view

FRAMING_PHASES: tuple[tuple[str, str], ...] = (("define", "Define"), ("design", "Design"))
FRAMING_STATUSES: tuple[str, ...] = ("pending", "running", "pass", "warn", "fail", "skipped", "awaiting",
                                 "needs_input")
# `metrics.workstream_summary` framing words -> step status (``attention`` splits on the latest card: `_attention`).
_WORD_STATUS = {"queued": "pending", "running": "running", "done": "pass", "awaiting": "awaiting",
                "skipped": "skipped", "needs_input": "needs_input"}
_BLOCKED = frozenset({"blocked", "triage"})
Timers = Mapping[str, Attempt]  # card id -> its `current_attempt`


def _status(word: Optional[str], latest: Optional[Mapping[str, Any]], skipped: bool) -> str:
    """The step status of one served framing word: no word is ``pending`` (``skipped`` when later work started
    without a card of the step); ``attention`` is ``fail`` on a blocked latest card, else ``warn``."""
    if word is None:
        return "skipped" if skipped else "pending"
    if word == "attention":
        return "fail" if latest is not None and latest["status"] in _BLOCKED else "warn"
    return _WORD_STATUS.get(word, "pending")


def _phase_cards(cards: Sequence[Card], phase: str) -> list[Card]:
    return sorted((c for c in cards if norm_phase(c) == phase), key=chrono_key)


def framing_words(words: Mapping[str, Optional[str]], cards: Sequence[Card]) -> dict[str, Optional[str]]:
    """The `/v2` ``framing``: ``words`` with a step whose newest card in ``cards`` is blocked reading ``needs_input`` (a
    question to the owner) or ``attention`` (any other block), over an older Design's approval wait."""
    out = dict(words)
    for phase, _ in FRAMING_PHASES:
        block = next((block_display(c) for c in _phase_cards(cards, phase)[-1:]), None)
        if block is not None:
            out[phase] = "needs_input" if block == "needs_input" else "attention"
    return out


def _latest(card: Optional[Card], timers: Timers, roots: Sequence[str], awaiting: bool) -> Optional[dict[str, Any]]:
    if card is None:
        return None
    return latest_view(card_view(card, timers, roots, awaiting))


def latest_view(view: Mapping[str, Any]) -> dict[str, Any]:
    return {"card_id": view["id"], "title": view["title"], "status": view["status"], "vendor": view["vendor"],
            "model_short": view["model_short"], "active_seconds": view["active_seconds"],
            "anchor_epoch_ms": view["anchor_epoch_ms"], "display_status": view["display_status"]}


def framing_steps(framing: Mapping[str, Optional[str]], cards: Sequence[Card], arenas: Sequence[Mapping[str, Any]],
                  timers: Timers, *, has_units: bool, roots: Sequence[str] = (),
                  awaiting: Container[int] = ()) -> list[dict[str, Any]]:
    """Exactly two steps, ``define`` then ``design``, from the served ``framing`` words, the workstream's Define /
    Design ``cards`` outside every unit, its served ``arenas`` (``target`` = phase) and the cards' current-attempt
    ``timers``. ``awaiting``: the ``id()`` of each Design card the owner must decide on; an ``awaiting`` step's
    ``latest`` is the newest of those, any other step's its newest card, whose current attempt alone times the step. ``need`` stays ``None`` here (`with_needs`)."""
    by_phase = {phase: _phase_cards(cards, phase) for phase, _ in FRAMING_PHASES}
    later = {"define": bool(by_phase["design"]) or has_units, "design": has_units}
    out = []
    for phase, label in FRAMING_PHASES:
        own = by_phase[phase]
        waiting = [c for c in own if id(c) in awaiting] if framing.get(phase) == "awaiting" else []
        shown = (waiting or own)[-1:]
        latest = _latest(shown[0] if shown else None, timers, roots, bool(shown) and id(shown[0]) in awaiting)
        status = _status(framing.get(phase), latest, later[phase])
        started, ended = attempts_span(shown, timers, shown[0].get("status") == "running") if shown else (None, None)
        out.append({"phase": phase, "label": label, "status": status, "card_count": len(own), "latest": latest,
                    "wall_seconds": (ended - started) // 1000 if started and ended and ended >= started else None,
                    "started_ms": started, "ended_ms": ended, "need": None,
                    "arena_count": sum(1 for a in arenas if a["target"] == phase)})
    return out


def served(words: Mapping[str, Optional[str]], cards: Sequence[Card], arenas: Sequence[Mapping[str, Any]],
           facts: WorkstreamFacts, has_units: bool) -> dict[str, Any]:
    """The detail's ``framing``, ``framing_cards`` and ``framing_steps`` from one reading of the Define / Design
    ``cards`` outside every unit."""
    trail, roots, framing = facts.meta.get("governing_trail"), facts.host_roots, framing_words(words, cards)
    awaiting = {id(c) for c in cards if design_awaiting(c, facts.cards, trail)}
    return {"framing": framing,
            "framing_cards": [card_view(c, facts.attempts, roots, id(c) in awaiting) for c in cards],
            "framing_steps": framing_steps(framing, cards, arenas, facts.attempts, has_units=has_units, roots=roots,
                                           awaiting=awaiting)}


def with_needs(steps: Sequence[Mapping[str, Any]], framing_cards: Sequence[Mapping[str, Any]],
               items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``steps`` with each ``need`` set to ``{item_id, kind}`` of the first needs-you item in ``items`` (inbox order,
    each carrying ``card_id``) on one of the step's served ``framing_cards``; other steps keep ``None``."""
    phase_of = {c["id"]: c["phase"] for c in framing_cards}
    out = []
    for step in steps:
        item = next((i for i in items if phase_of.get(i.get("card_id")) == step["phase"]), None)
        out.append({**step, "need": None if item is None else {"item_id": item["item_id"], "kind": item["kind"]}})
    return out


def active(cards: Sequence[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The newest running Define / Design card of the served ``framing_cards`` as ``{phase, label, vendor,
    model_short, active_seconds, anchor_epoch_ms}``, else ``None``."""
    labels = dict(FRAMING_PHASES)
    running = [c for c in cards if c["status"] == "running" and c["phase"] in labels]
    if not running:
        return None
    card = running[-1]
    return {"phase": card["phase"], "label": labels[card["phase"]], "vendor": card["vendor"],
            "model_short": card["model_short"], "active_seconds": card["active_seconds"],
            "anchor_epoch_ms": card["anchor_epoch_ms"]}
