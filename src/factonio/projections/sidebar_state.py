"""`/v2` sidebar states (pure, zero I/O): the one mark, phrase, reason and age of each row the Desktop sidebar draws, a
Workstream's own rows and folds, and the totals of a whole list scope.

Presentation only, never an authorization, and no rule of its own: it words facts other modules decided. An owner need is an
Inbox item (`inbox.workstream_items`), what a round came to is its current box (`sidebar`), CI progress the served checks
under their freshness (`ci_freshness`), the Retry limit `retry_limit`, a queued Unit's wait `dependencies` and `stack_parent`,
Publish availability `workstream_units.PUBLISH_HOLD_LINES`, Define and Design `framing`, and whether a Workstream is settled
`work_facts`. `states` runs at the read boundary, after the clock, stack and pause overlays, and the list and the detail both
serve it, so they agree.

Needs you outranks stopped, then moving, then waiting. ``stop`` is unfinished work nothing is seen to move, never a timeout.
Missing evidence is said in words, or is ``unknown``; an age nobody recorded is ``None``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from .workstream_units import PUBLISH_HOLD_LINES, QUEUED, WorkstreamFacts, epoch_ms, unit_plan

Row = Mapping[str, Any]
State = dict[str, Any]
MARKS = ("you", "stop", "move", "wait", "park", "unknown", "open", "closed", "done")  # most urgent first
TALLIED = MARKS[:4]
_SETTLED = ("merged", "closed")
_ASKS = {"approve_design": "Approve the design", "publish_change": "Approve publishing", "land_change": "Approve the merge",
         "review_rejection": "Accept or dismiss the rejection", "specialist_rejection": "Decide on a rejected review",
         "retry_limit_decision": "Choose what happens next", "plan_decision": "Approve the plan",
         "merge_only_limit": "Decide on one more merge-only Build", "approve_harness": "Approve a changed Harness"}
_REPLIES = {"decision": "Answer a question", "blocker": "Unblock the worker"}  # by intervention type
# What failed, by stage, when it is the only one.
_FAILED = {"build": "Build is blocked", "mechanical_verification": "Mechanical checks failed", "ai_verification": "AI checks rejected it",
           "merge_gate": "CI failed"}
_CHECKERS = {"mechanical_verification": "Mechanical", "ai_verification": "AI", "merge_gate": "CI"}
_REVIEW_ENDS = {"reject": "{} rejected it", "crashed": "{} crashed", "malformed": "{} gave no readable result",
                "inconclusive": "{} was inconclusive", "stale": "{} reviewed another commit"}
_HELD = {("branch", "Conflicts"): "Conflicts with its base", ("reviews", "Changes requested"): "Changes requested on the pull request",
         ("branch", "Behind"): "Behind its base"}
_FRAMING = {"define": "Defining", "design": "Designing"}
IDLE = "Nothing is running."
NO_RETRY = "No retry has started."


def _state(mark: str, phrase: str, reason: Optional[str] = None, since_ms: Optional[int] = None,
           ask: Optional[tuple[str, str]] = None, affected: Sequence[str] = ()) -> State:
    """One served state; ``ask``: the label and text of a message the owner may edit and send (never a decision)."""
    return {"mark": mark, "phrase": phrase, "reason": reason, "since_ms": since_ms, "affected_units": list(affected),
            "message": None if ask is None else {"label": ask[0], "text": ask[1]}}


def _said(*parts: Optional[str]) -> Optional[str]:
    return " ".join(p for p in parts if p) or None


def _filters(state: State) -> list[str]:
    return [state["mark"]] if state["mark"] in TALLIED else []


# --- recorded facts (memoized with the view) ----------------------------------------------------------------------


def recorded(units: Sequence[Row], keys: Sequence[str], leads: Mapping[str, str], facts: WorkstreamFacts) -> dict[str, Any]:
    """What `states` needs beyond the detail, by served Unit key: ``leads`` (the entry that holds its newest Build), the
    Units whose accepted Verify still holds its live snapshot (``verifying``: checks run, or its Cards are being created) and
    the last recorded try to land each at its head (``landing``)."""
    live, landing = facts.evidence.receipts.live, dict[str, Any]()
    rows = [r for r in facts.meta.get("governing_trail") or () if r.get("decision") == "land_change" and not r.get("is_superseded")]
    for unit, key in zip(units, keys, strict=True):
        head = unit_plan(unit)[-1].head
        tries = [r for r in rows if head is not None and (e := r["evidence"]).get("head_sha") == head
                 and (e.get("change_id"), str(e.get("repo")).lower()) == (unit["number"], str(unit["repo"]).lower())]
        if tries:
            last = max(tries, key=lambda r: epoch_ms(r.get("ts")) or 0)
            landing[key] = {"result": last["result"], "ts_ms": epoch_ms(last.get("ts")), "unconfirmed": last["evidence"].get("unconfirmed") is True}
    return {"leads": dict(leads), "landing": landing, "owner_session_id": facts.owner_session_id,
            "verifying": [key for unit, key in zip(units, keys, strict=True)
                          if (target := unit_plan(unit)[-1].target) is not None and live.get(target)]}


# --- one Inbox item -----------------------------------------------------------------------------------------------


def item_state(item: Row, asked_ms: Optional[int] = None) -> Optional[State]:
    """The state of one needs-you Inbox item, else ``None``. ``asked_ms``: when its worker stopped to ask. Any other item is
    dated only where its ``created_ms`` is when it began to wait."""
    if item["lane"] != "needs_you":
        return None
    kind = item["kind"]
    phrase = _ASKS.get(kind) or _REPLIES.get(str((item["intervention"] or {}).get("type")), "Answer the worker")
    dated = kind in ("publish_change", "review_rejection", "specialist_rejection")
    return _state("you", phrase, item["reason"], item["created_ms"] if dated else asked_ms)


# --- one Unit ----------------------------------------------------------------------------------------------------


class _Unit(NamedTuple):
    """A Unit's detail beside the entry its newest Build is on."""

    row: Row
    stages: Mapping[str, Row]  # its sidebar's, by stage
    ref: str  # how a message names it
    verifying: bool
    landing: Optional[Row]
    titles: Mapping[str, str]


def _tally(rows: Sequence[Any], done: Callable[[Any], bool]) -> str:
    return f" · {sum(map(done, rows))} of {len(rows)}" if rows else ""


def _rows(unit: _Unit, group: str) -> list[Row]:
    return [c for c in unit.row["checks"] if c["group"] == group and c["state"] != "skipped"]


def _checks(unit: _Unit) -> list[Row]:
    """The governing AI check Cards of the newest round."""
    rounds = unit.row["rounds"]
    return [c for c in rounds[-1]["cards"] if str(c["phase"]).startswith("verify-") and c["phase"] != "verify-specialist"
            and not c["superseded"]] if rounds else []


def _failing(unit: _Unit, stage: str) -> Optional[str]:
    """The first failing check of ``stage`` by its public name, and how many more."""
    groups = {"mechanical_verification": ("harness", "formal"), "merge_gate": ("ci",)}.get(stage, ())
    names = [c["name"] for group in groups for c in _rows(unit, group) if c["state"] == "fail"]
    return None if not names else f"{names[0]}{f' and {len(names) - 1} more' if len(names) > 1 else ''}."


def _ci_phrase(unit: _Unit) -> str:
    return "CI" + _tally(_rows(unit, "ci"), lambda c: c["state"] == "pass")


def _ci(unit: _Unit) -> Optional[State]:
    """What is known of CI at the Change's head while no local check, AI check or reviewer runs: progress, a first read under
    way, or lost sight of it; ``None`` when it settled, reported nothing, or is never read."""
    fresh, gate, since = unit.row["ci_freshness"], unit.row["merge_gate"], unit.stages["merge_gate"]["started_ms"]
    if fresh is None:
        return None
    built = unit.stages["build"]["ended_ms"]
    if fresh["state"] == "missing" or fresh["state"] == "outdated" and built is not None and (gate["snapshot_ms"] or 0) < built:
        return _state("move", "Checking CI", "CI of this commit has not been read yet.", since)
    if fresh["state"] in ("unavailable", "outdated"):
        seen = f"Last seen as {_ci_phrase(unit)}." if _rows(unit, "ci") else None
        why = "The last read of CI failed." if fresh["state"] == "unavailable" else "The last read of CI is of another commit."
        return _state("stop", "Lost sight of CI", _said(why, seen), fresh["last_ok_ms"])
    if _rows(unit, "ci") and any(c["key"] == "ci" and c["value"] == "Running" for c in gate["cells"]):
        return _state("move", _ci_phrase(unit), "As last read; it is due to be read again." if fresh["state"] == "expired" else None, since)
    return None


def _running(unit: _Unit) -> Optional[State]:
    """The first thing seen to run in the current round."""
    stage = next((s for s in unit.stages.values() if s["status"] == "running"), None)
    name, since = (stage["stage"], stage["started_ms"]) if stage is not None else (None, None)
    if name == "build":
        return _state("move", "Building", None, since)
    if name == "mechanical_verification":
        return _state("move", "Mechanical checks" + _tally([*_rows(unit, "harness"), *_rows(unit, "formal")], lambda c: c["state"] == "pass"),
                      None, since)
    if name == "ai_verification":
        panel = unit.row["panel"]
        return _state("move", f"AI panel · {panel['decided_lanes']} of {panel['expected_lanes']}" if panel is not None
                      else "AI checks" + _tally(_checks(unit), lambda c: c["status"] == "done"), None, since)
    reviewers = unit.row["sidebar"]["reviewers"]["items"] or ()
    if any(r["state"] in ("pending", "queued") for r in reviewers):
        since = min((r["anchor_epoch_ms"] for r in reviewers if r["anchor_epoch_ms"] is not None), default=None)
        return _state("move", "Reviewers" + _tally(reviewers, lambda r: r["state"] not in ("pending", "queued", "not_started")), None, since)
    queued = [c for c in _checks(unit) if c["status"] in QUEUED]
    if unit.verifying or queued and unit.stages["ai_verification"]["status"] == "pending" and unit.stages["build"]["status"] == "pass":
        return _state("move", "Starting Verify", None, unit.stages["mechanical_verification"]["ended_ms"])
    return _ci(unit) if name == "merge_gate" else None


def _limit(unit: _Unit) -> Optional[State]:
    """The Retry-limit step the Unit is at (`retry_limit.FEATURED`)."""
    step = unit.row["retry_limit"]
    if step is None or not step["featured"]:
        return None
    state, status, count = step["state"], step["status"], unit.row["sidebar"]["rounds"]["current"]
    if state == "stopped":
        return _state("park", "Parked by you", step["sentence"], (step["decision"] or {}).get("decided_ms"))
    if state == "owner_decision":
        return _state("stop", "The Retry assessment gave no usable result", step["sentence"])
    amending = state == "amendment"
    since = min(unit.row["live_anchors_ms"], default=None)
    if unit.row["badge"] in ("Assessing", "Amending"):
        rounds = "the failed rounds" if count is None else f"{count} failed round{'' if count == 1 else 's'}"
        return _state("move", "Amending the Specification" if amending else f"Assessing {rounds}", None, since)
    if status in ("fail", "needs_input"):
        return _state("stop", "The amendment is blocked" if amending else "The Retry assessment is blocked", step["sentence"])
    return _state("wait", "Waits for its amendment" if amending else "Waits for an assessment", step["sentence"])


def _failed(unit: _Unit) -> Optional[State]:
    """What failed or came out unusable in the current round, whatever still runs beside it."""
    failed = [name for name, s in unit.stages.items() if s["status"] == "fail"]
    moving = next((s for s in unit.stages.values() if s["status"] == "running"), None)
    beside = f"{_CHECKERS.get(moving['stage'], 'Build')} is still running." if moving is not None else None
    if failed:
        stage, builds = failed[0], [c for r in unit.row["rounds"][-1:] for c in r["cards"] if c["phase"] == "build"]
        crashed = stage == "build" and any(c["crash_stop"] for c in builds)
        phrase = "Build crashed" if crashed else _FAILED[stage] if len(failed) == 1 or stage == "build" else \
            f"{' and '.join(_CHECKERS[s] for s in failed)} checks failed"
        # The Merge Gate ends when CI was last read, which is not when it failed.
        since = None if failed == ["merge_gate"] else unit.stages[stage]["ended_ms"]
        return _state("stop", phrase, _said(_failing(unit, failed[-1]), beside or NO_RETRY), since,
                      ("Ask for a retry", f"{phrase}: {unit.ref}. Start a retry."))
    if unit.stages["ai_verification"]["status"] == "warn" and unit.row["countersign"] is None:
        return _state("stop", "AI checks were inconclusive", beside or NO_RETRY, unit.stages["ai_verification"]["ended_ms"],
                      ("Verify again", f"The AI checks of {unit.ref} were inconclusive. Run them again."))
    blocking = [r for r in unit.row["sidebar"]["reviewers"]["items"] or () if r["blocks"]]
    if unit.stages["ai_verification"]["status"] not in ("pass", "warn") or not blocking or any(r["state"] in ("pending", "queued") for r in blocking):
        return None
    # A review that ended badly says more than one that never started.
    worst = next((r for r in blocking if r["state"] in _REVIEW_ENDS), blocking[0])
    ended = _REVIEW_ENDS.get(worst["state"])
    phrase = (ended or "{} never reviewed it").format(worst["name"])
    return _state("stop", phrase, _said("Required before the merge.", beside or IDLE), None,
                  ("Ask for a retry", f"{phrase}: {unit.ref}. Start a retry.") if worst["state"] == "reject" else
                  ("Ask for the review", f"{phrase}: {unit.ref}. Start this required review."))


def _queued(unit: _Unit) -> Optional[State]:
    """Why a Unit that is not verified waits. A Build that passed without a Verify is stopped: nobody holds it."""
    why, rounds, cards = unit.row["queue_reason"] or {}, unit.row["rounds"], unit.row["rounds"][-1]["cards"] if unit.row["rounds"] else []
    since = rounds[-1]["started_ms"] if rounds else None
    if why.get("kind") == "upstream_unit":
        names = [unit.titles.get(key, key) for key in why["on"]]
        return _state("wait", f"Waits for “{names[0]}”{f' and {len(names) - 1} more' if len(names) > 1 else ''}", None, since)
    if why.get("kind") == "stack_parent":
        return _state("wait", f"Waits for {why['parent']['ref']} to merge", None, unit.stages["build"]["ended_ms"])
    if unit.stages["build"]["status"] == "pass" and unit.stages["ai_verification"]["status"] == "pending":
        began = unit.stages["mechanical_verification"]["status"] != "pending" or unit.row["state"] == "gate_wait"
        return _state("stop", "Verify has not resumed" if began else "Verify never started", f"Build passed. {IDLE}", unit.stages["build"]["ended_ms"],
                      ("Start Verify", f"Start Verify for {unit.ref}."))
    if any(c["status"] == "ready" for c in cards):
        return _state("wait", "Waits for a worker", None, since)
    if unit.stages["build"]["status"] == "pending" and cards:
        return _state("stop", "Queued, no reason recorded", IDLE, since,
                      ("Ask what it waits for", f"{unit.ref} is queued with no recorded reason. Find out why and start it."))
    return None


def _verified(unit: _Unit) -> State:
    """A Unit whose checks passed and that has not landed."""
    row, gate, tried = unit.row, unit.row["merge_gate"], unit.landing
    if (line := PUBLISH_HOLD_LINES.get((row["badge"], row["tone"]))) is not None:
        phrase = line.rpartition(" · ")[2]
        missing = row["tone"] == "warn"
        return _state("stop" if missing else "unknown", phrase, "Verified locally. No pull request yet.", None,
                      ("Restore the base branch", f"The base branch of {unit.ref} is missing, so it cannot be published. Recreate it or retarget it.")
                      if missing else None)
    if tried is not None and tried["result"] == "queued":
        return _state("move", "Merging", "The forge accepted the merge and has not finished it.", tried["ts_ms"])
    if _unconfirmed(tried, gate):
        return _state("stop", "Can’t tell if it merged", UNCONFIRMED, tried["ts_ms"] if tried is not None else None)
    if ci := _ci(unit):
        return ci
    cells = {(c["key"], c["value"]) for c in gate["cells"]} if gate is not None else set()
    held = next((phrase for cell, phrase in _HELD.items() if cell in cells), None)
    if held is not None:
        return _state("stop", held, IDLE, None, ("Ask for a repair", f"{held}: {unit.ref}. Repair it and verify it again."))
    if gate is not None and gate["ready_to_land"]:
        if tried is not None and tried["result"] == "refused":
            return _state("stop", "The merge was refused", IDLE, tried["ts_ms"])
        return _state("unknown", "Ready to merge", "Nothing says a merge has started.")
    if ("ci", "Running") in cells:
        return _state("unknown", "No CI result yet", "CI has reported no check for this commit.")
    if ("reviews", "Pending") in cells:
        return _state("wait", "Waits for a review on the pull request")
    return _state("unknown", "Can’t tell what it waits for", "Its checks passed. Nothing says what holds it.")


UNCONFIRMED = "The merge was sent, then the forge stopped answering."


def _unconfirmed(tried: Optional[Row], gate: Optional[Row]) -> bool:
    """Whether the last merge sent is still unanswered: no read of the open Change came after it."""
    return tried is not None and tried["unconfirmed"] and ((gate or {}).get("snapshot_ms") or 0) <= (tried["ts_ms"] or 0)


def _ended(row: Row) -> Optional[State]:
    change = row["change"] or {}
    if row["activity"] == "merged":
        over = row["countersign"] is not None or any(r["accepted"] for r in row["sidebar"]["reviewers"]["items"] or ())
        return _state("done", "Merged over a rejection" if over else "Merged", "You accepted it." if over else None, change.get("merged_ms"))
    if change.get("state") == "closed" and row["activity"] not in ("running", "queued"):
        return _state("closed", "Closed, not merged")
    return None


def _unit_state(unit: _Unit) -> State:
    if found := _limit(unit) or _failed(unit) or _running(unit):
        return found
    building = unit.stages["build"]["status"] in ("pending", "running")
    if not building and unit.stages["ai_verification"]["status"] == "pending" and unit.row["change"] is not None and (ci := _ci(unit)):
        return ci
    if queued := _queued(unit):
        return queued
    if building or unit.stages["ai_verification"]["status"] not in ("pass", "warn", "skipped"):
        return _state("unknown", "Can’t tell what it is doing", "Its records are incomplete.")
    return _verified(unit)


# --- one Workstream ----------------------------------------------------------------------------------------------


class Source(NamedTuple):
    """One Workstream of a read: its overlaid detail (`with_attention`, freshness, stack waits), its view's facts and its Inbox
    items in `inbox.order_items` order, each with its ``sidebar`` state."""

    detail: Row
    facts: Row
    items: Sequence[Row]


def _ref(row: Row, workstream: str) -> str:
    change = (row["change"] or {}).get("change_id")
    return f"{f'#{change}' if type(change) is int else change or f'Unit {row['key']}'} of Workstream {workstream}"


def _unit_states(source: Source) -> dict[str, State]:
    detail, extra = source.detail, source.facts["sidebar"]
    rows = {u["key"]: u for u in detail["units"]}
    titles = {key: row["title"] for key, row in rows.items()}
    out: dict[str, State] = {}
    for key, row in rows.items():
        lead = rows.get(extra["leads"].get(key, key), row)
        need = next((i for i in source.items if i["unit_key"] == key and i["lane"] == "needs_you"), None)
        if need is not None:
            sent = need["kind"] == "land_change" and _unconfirmed(extra["landing"].get(key), row["merge_gate"])
            out[key] = {**need["sidebar"], **({"reason": UNCONFIRMED} if sent else {})}
        elif (ended := _ended(row)) is not None:
            out[key] = ended
        else:
            out[key] = _unit_state(_Unit(lead, {s["stage"]: s for s in lead["sidebar"]["stages"]},
                                         _ref(row, detail["workstream"]), lead["key"] in extra["verifying"], extra["landing"].get(lead["key"]), titles))
    return out


def _framing_rows(detail: Row) -> list[tuple[str, State]]:
    """Define and Design where they run, wait or stopped; one that needs the owner is its Inbox item's row."""
    out = []
    for step in detail["framing_steps"]:
        phase, label, latest = step["phase"], step["label"], step["latest"]
        if step["need"] is not None or latest is None:
            continue
        if step["status"] == "running":
            count = max((a["candidate_count"] for a in detail["arenas"] if a["target"] == phase), default=0)
            word = "Investigating" if detail["mode"] == "investigate" else _FRAMING[phase]
            state = _state("move", f"{word} · {count} candidates" if count > 1 else word, None, step["started_ms"])
        elif step["status"] in ("fail", "warn"):
            state = _state("stop", f"{label} {'is blocked' if step['status'] == 'fail' else 'gave no usable result'}", IDLE, step["ended_ms"],
                           (f"Restart {label}", f"{label} of Workstream {detail['workstream']} stopped. Find out why and start it again."))
        elif step["status"] == "pending":
            state = _state("wait", f"{label} waits for a worker")
        else:
            continue
        out.append((f"framing:{phase}", state))
    return out


def _shared_rows(source: Source, states: Mapping[str, State]) -> tuple[list[tuple[str, State]], set[str]]:
    """One row per cause that holds several Units (one missing base branch, one Unit or Change they all wait for), and the
    Units it speaks for: each keeps its own state but is counted there once."""
    held: dict[tuple[str, ...], list[str]] = {}
    for unit in source.detail["units"]:
        state, why = states[unit["key"]], unit["queue_reason"] or {}
        bases = [a["pins"] for a in unit["actions"] if a["kind"] == "publish_change" and not a["enabled"]]
        if state["mark"] == "stop" and bases and (unit["badge"], unit["tone"]) in PUBLISH_HOLD_LINES:
            held.setdefault(("base", str(bases[0]["repo"]).lower(), str(bases[0].get("base_branch"))), []).append(unit["key"])
        elif state["mark"] == "wait" and why.get("kind") in ("upstream_unit", "stack_parent"):
            held.setdefault((why["kind"], *why["on"], *([why["parent"]["ref"]] if why.get("parent") else [])), []).append(unit["key"])
    out, spoken = [], set[str]()
    for cause, keys in held.items():
        if len(keys) < 2:
            continue
        first, spoken = states[keys[0]], spoken | set(keys)
        ask = ("Restore the base branch", f"A missing base branch holds {len(keys)} verified Units of Workstream {source.detail['workstream']}. "
               "Recreate it or retarget them.") if cause[0] == "base" else None
        since = min((s for k in keys if (s := states[k]["since_ms"]) is not None), default=None)
        out.append((f"shared:{keys[0]}", _state(first["mark"], first["phrase"], f"Holds {len(keys)} Units.", since, ask, keys)))
    return out, spoken


def _tail(source: Source, states: Mapping[str, State]) -> Optional[State]:
    """What an open Workstream whose every known Unit is settled is: between Units, or left open."""
    detail, work, name = source.detail, source.facts["work"], source.detail["workstream"]
    total = len(states)
    since = max((u["change"]["merged_ms"] for u in detail["units"] if (u["change"] or {}).get("merged_ms") is not None), default=None)
    if any(s["mark"] not in ("done", "closed") for s in states.values()):
        return None
    if work["live"]:
        return _state("unknown", "Can’t tell what it is doing", "A Card is open that belongs to no Unit.")
    if work["plan"] == "left" or not total and detail["planned_units"]:
        return _state("stop", "Next Unit never started" if total else "No Unit has started", IDLE, since,
                      ("Start the next Unit", f"Start the next Unit of Workstream {name}."))
    if not total:
        return _state("unknown", "No Unit has started", "Nothing says how many Units it needs.")
    known = f"{'The one known Unit is' if total == 1 else f'All {total} known Units are'} {'merged' if all(s['mark'] == 'done' for s in states.values()) else 'finished'}."
    why = {"complete": "It is not marked Done.", "unreadable": "Its plan could not be read, so it may not be finished."}.get(
        work["plan"], "No plan size, so it may not be finished.")
    return _state("open", "Left open", f"{known} {why}", since, ("Ask if it is finished", f"Is Workstream {name} finished? Close it if so."))


def _closed(detail: Row) -> State:
    changes = [(u["change"] or {}).get("state") for u in detail["units"]]
    if changes and set(changes) == {"closed"}:
        return _state("closed", "Abandoned", "No pull request was merged.")
    return _state("done", "Report ready" if detail["mode"] == "investigate" else "Done")


def _parked(state: State) -> State:
    """A state of a paused Workstream: what only waits or stopped is held by the pause, and nobody is asked to start it."""
    held = state["mark"] in ("stop", "wait")
    return {**state, "message": None, **({"mark": "park", "phrase": "Paused by you", "reason": f"{state['phrase']}."} if held else {})}


def _not_started(detail: Row) -> Optional[int]:
    """Planned Units without a Card; ``None`` when no plan says how many there will be."""
    if detail["dependency_plan"] is not None:
        return sum(1 for n in detail["dependency_plan"]["nodes"] if n["unit_key"] is None)
    return None if detail["planned_units"] is None else max(0, detail["planned_units"] - len(detail["units"]))


def _summary(states: Sequence[State]) -> State:
    """The most urgent state, whose reason also counts the other kinds of trouble and motion beside it."""
    first = min(states, key=lambda s: MARKS.index(s["mark"]))
    words = {"you": "needing you", "stop": "stopped", "move": "moving", "wait": "waiting"}
    others = [f"{n} {word}" for mark, word in words.items() if mark != first["mark"] and (n := sum(1 for s in states if s["mark"] == mark))]
    return {**first, "reason": _said(first["reason"], f"Also {', '.join(others)}." if others else None)}


def states(source: Source, paused: Optional[bool]) -> dict[str, Any]:
    """``{sidebar, units}`` of one Workstream: its own ``sidebar`` and each Unit's ``state``, ``group`` and ``filters``. A
    situation is under a filter once: a Unit one shared row speaks for is not under any itself."""
    detail, closed = source.detail, source.facts["closed"] is True
    units = _unit_states(source)
    rows: list[tuple[str, State]] = []
    spoken: set[str] = set()
    if closed:
        units = {key: s if s["mark"] in ("done", "closed") else _state("open", "Not finished", "Its Workstream is Done.") for key, s in units.items()}
        rows.append(("workstream", _closed(detail)))
    else:
        loose = [i for i in source.items if i["lane"] == "needs_you" and i["unit_key"] not in units]
        rows += [(i["id"], i["sidebar"]) for i in loose] + _framing_rows(detail)
        shared, spoken = _shared_rows(source, units)
        rows += shared
        if not rows and (tail := _tail(source, units)) is not None:
            rows.append(("workstream", tail))
        if paused:
            units, rows = {k: _parked(s) for k, s in units.items()}, [(i, _parked(s)) for i, s in rows]
            count = detail["running_count"]
            rows.insert(0, ("pause", _state("park", "Paused by you", f"{count} Card{' is' if count == 1 else 's are'} still finishing." if count else None)))
        elif paused is None:
            rows.append(("pause", _state("unknown", "Can’t tell if this is paused")))
    served = [{"id": rid, "item_id": rid if any(i["id"] == rid for i in source.items) else None, "state": s, "filters": _filters(s)} for rid, s in rows]
    placed = {key: {"state": s, "group": s["mark"] if s["mark"] in ("done", "closed") else "current",
                    "filters": [] if key in spoken else _filters(s)} for key, s in units.items()}
    top = _summary([s for _, s in rows] + [s for key, s in units.items() if key not in spoken]) if rows or units else \
        _state("unknown", "Can’t tell what it is doing", "Its records are incomplete.")
    filters = {f for r in (*served, *placed.values()) for f in r["filters"]}
    return {"units": placed, "sidebar": {
        "state": top, "header_mark": top["mark"], "merged_count": sum(1 for u in detail["units"] if u["activity"] == "merged"),
        "not_started_count": _not_started(detail), "owner_session_id": source.facts["sidebar"]["owner_session_id"], "rows": served,
        "group": "done" if closed else "left_open" if top["mark"] == "open" else "active", "filters": [m for m in TALLIED if m in filters]}}


def attach(payload: Row, found: Mapping[str, Any]) -> dict[str, Any]:
    """A list summary or a detail with its `states`; never mutates the shared memoized ``payload``."""
    return {**payload, "sidebar": found["sidebar"],
            "units": [{**u, "sidebar": {**u["sidebar"], **found["units"][u["key"]]}} for u in payload["units"]]}


def totals(found: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The list's ``sidebar_totals`` over every matching Workstream, whatever the page: how many are active (not Done) and in
    all, and under each the visible situations per filter."""
    active = [f for f in found if f["sidebar"]["group"] != "done"]

    def tally(some: Sequence[Mapping[str, Any]]) -> dict[str, int]:
        filters = [m for f in some for r in (*f["sidebar"]["rows"], *f["units"].values()) for m in r["filters"]]
        return {mark: filters.count(mark) for mark in TALLIED}

    return {"active": len(active), "all": len(found), "tallies": {"active": tally(active), "all": tally(found)}}
