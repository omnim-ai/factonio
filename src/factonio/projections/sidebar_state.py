"""`/v2` sidebar states (pure, zero I/O): the one mark, phrase, reason and age of each row the Desktop sidebar draws, a
Workstream's own rows and folds, and the totals of a whole list scope.

Presentation only, never an authorization, and no rule of its own: it words facts other modules decided. An owner need is an
Inbox item (`inbox.workstream_items`), what a round came to is its current box (`sidebar`), CI progress the served checks
under their freshness (`ci_freshness`), the Retry limit `retry_limit`, a queued Unit's wait `dependencies` and `stack_parent`,
Publish availability `publish_rules.UNAVAILABLE_WORDS`, Define and Design `framing`, and whether a Workstream is settled
`work_facts`. `states` runs at the read boundary, after the clock, stack and pause overlays, and the list and the detail both
serve it, so they agree.

A Unit is decided once, however many entries it has, and each of them says that (`_decide`). First what still applies: its current
Build or Retry-limit step displaces what failed before, else one of its Changes decides (`sidebar.with_sidebar` ``units``). Then
urgency, over that and over everything that is seen to run for the Unit: the most urgent is its mark, and the reason names the rest.
Only a forge read that succeeded answers anything: a failed one never ends a doubt, and never starts or keeps a claim of its own.

Needs you outranks stopped, then moving, then waiting. ``stop`` is unfinished work that something holds or nothing is seen to move, never a timeout.
Missing evidence is said in words, or is ``unknown``, and that nothing runs is never claimed; an age nobody recorded is ``None``.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..metrics.workstream_summary.core import verdict_tone
from ..repos.publish_rules import UNAVAILABLE_WORDS
from .workstream_units import QUEUED

Row = Mapping[str, Any]
State = dict[str, Any]
MARKS = ("you", "stop", "move", "wait", "park", "unknown", "open", "closed", "done")  # most urgent first
TALLIED = MARKS[:4]
_ASKS = {"approve_design": "Approve the design", "publish_change": "Approve publishing", "land_change": "Approve the merge",
         "review_rejection": "Accept or dismiss the rejection", "specialist_rejection": "Decide on a rejected review",
         "retry_limit_decision": "Choose what happens next", "plan_decision": "Approve the plan",
         "merge_only_limit": "Decide on one more merge-only Build", "approve_harness": "Approve a changed Harness"}
# The same requests over a review nobody rejected.
_UNSURE = {"review_rejection": "Accept or dismiss an inconclusive result", "specialist_rejection": "Decide on an inconclusive review"}
_REPLIES = {"decision": "Answer a question", "blocker": "Unblock the worker"}  # by intervention type
# What failed, by stage, when it is the only one.
_FAILED = {"mechanical_verification": "Mechanical checks failed", "ai_verification": "AI checks rejected it",
           "merge_gate": "CI failed"}
_CHECKERS = {"mechanical_verification": "Mechanical", "ai_verification": "AI", "merge_gate": "CI"}
_REVIEW_ENDS = {"reject": "{} rejected it", "crashed": "{} crashed", "malformed": "{} gave no readable result",
                "inconclusive": "{} was inconclusive", "stale": "{} reviewed another commit", "blocked": "{} is blocked"}
_HELD = {("branch", "Conflicts"): "Conflicts with its base", ("reviews", "Changes requested"): "Changes requested on the pull request",
         ("branch", "Behind"): "Behind its base"}
_UNPUBLISHABLE = {(badge, tone): line for badge, tone, line in UNAVAILABLE_WORDS.values()}  # a verified Unit whose Publish is unavailable
_FRAMING = {"define": "Defining", "design": "Designing"}
# What runs for a Unit (`sidebar.recorded` ``working``; any other phase is an AI check): its name beside something more urgent, and its phrase.
_WORKING = {"Assessing": ("The assessment", "Assessing the failed rounds"), "Amending": ("The amendment", "Amending the Specification"), "build": ("Build", "Building"),
            "mechanical": ("Mechanical checks", "Mechanical checks"), "verify-specialist": ("Reviewers", "Reviewers"), "handoff": ("Verify", "Starting Verify")}
_AI = ("AI", "AI checks")
_PLURAL = ("Mechanical checks", "Reviewers")
PAUSED = "Paused by you"
RETRY_CLOSED = "Its retry was closed."
UNREAD = "CI has not been read since its last Build."
UNLISTED = "Not all of its checks are listed."
AGED = "As last read; it is due to be read again."
UNCONFIRMED = "The merge was sent, then the forge stopped answering."


def _state(mark: str, phrase: str, reason: Optional[str] = None, since_ms: Optional[int] = None, affected: Sequence[str] = ()) -> State:
    """One served state; ``affected``: the keys of the Units one shared cause holds."""
    return {"mark": mark, "phrase": phrase, "reason": reason, "since_ms": since_ms, "affected_units": list(affected)}


def _said(*parts: Optional[str]) -> Optional[str]:
    """The sentences of a reason, or ``None``; a single one stays as it was served."""
    said = [p for p in parts if p]
    return " ".join([*(p if p.endswith((".", "?", "!")) else f"{p}." for p in said[:-1]), *said[-1:]]) or None


# --- one Inbox item -----------------------------------------------------------------------------------------------


def item_state(item: Row, asked_ms: Optional[int] = None) -> Optional[State]:
    """The state of one needs-you Inbox item, else ``None``. ``asked_ms``: when its worker stopped to ask. Any other item is
    dated only where its ``created_ms`` is when it began to wait."""
    if item["lane"] != "needs_you":
        return None
    kind = item["kind"]
    unsure = str(item["reason"]).partition(":")[0].endswith("review inconclusive")
    phrase = (_UNSURE if unsure else _ASKS).get(kind) or _REPLIES.get(str((item["intervention"] or {}).get("type")), "Answer the worker")
    dated = kind in ("publish_change", "review_rejection", "specialist_rejection")
    return _state("you", phrase, item["reason"], item["created_ms"] if dated else asked_ms)


# --- one Unit ----------------------------------------------------------------------------------------------------


class _Unit(NamedTuple):
    """What still applies to one Unit: the entry that decides, and what else is known of the Unit."""

    row: Row
    facts: Row  # its `sidebar.with_sidebar` ``units``
    stages: Mapping[str, Row]  # of the entry that decides, by stage
    live: Mapping[str, Optional[int]]  # the phases that really run, wherever in the Unit, and since when
    elsewhere: Sequence[str]  # other CI just seen to run: of an earlier Change, or of the commit a new Build replaces
    verifying: bool  # its Verify passed its checks and is creating its Cards
    reading: bool  # its Change is being read right now
    cut: bool  # the last read listed only some of its CI checks
    landing: Optional[Row]
    reviews: Mapping[str, Sequence[Any]]  # the Card of each reviewer: its id and status
    titles: Mapping[str, str]
    merge: Optional[State] = None  # `_landing`, while that is what decides


class _Move(NamedTuple):
    """One thing that moves a Unit; ``name``: what it is called beside a more urgent state (``None``: nothing is known to run yet)."""

    state: State
    name: Optional[str] = None
    queued: bool = False  # only its queued Card says so, which a pause holds


def _tally(rows: Sequence[Any], done: Callable[[Any], bool]) -> str:
    return f" · {sum(map(done, rows))} of {len(rows)}" if rows else ""


def _rows(unit: _Unit, group: str) -> list[Row]:
    return [c for c in unit.row["checks"] if c["group"] == group and c["state"] != "skipped"]


def _checks(unit: _Unit) -> list[Row]:
    """The governing AI check Cards of the newest round."""
    rounds = unit.row["rounds"]
    return [c for c in rounds[-1]["cards"] if str(c["phase"]).startswith("verify-") and c["phase"] != "verify-specialist"
            and not c["superseded"]] if rounds else []


def _reviewers(unit: _Unit) -> list[Row]:
    """Its reviewers; one that is pending is what its Card is, and ``unseen`` without one."""
    def stands(r: Row) -> str:
        status = unit.reviews.get(r["id"], (None, None))[1]
        return str(r["state"]) if r["state"] not in ("pending", "queued") else "blocked" if status == "blocked" else \
            "running" if status == "running" else "queued" if status in QUEUED else "unseen"
    return [{**r, "state": stands(r)} for r in unit.facts["reviewers"]]


def _failing(unit: _Unit, stage: str) -> Optional[str]:
    """The first failing check of ``stage`` by its public name, and how many more."""
    groups = {"mechanical_verification": ("harness", "formal"), "merge_gate": ("ci",)}.get(stage, ())
    names = [c["name"] for group in groups for c in _rows(unit, group) if c["state"] == "fail"]
    more = len(names) > 1 and not (stage == "merge_gate" and unit.cut)
    return None if not names else f"{names[0]}{f' and {len(names) - 1} more' if more else ''}."


def _cells(row: Row) -> dict[str, Optional[str]]:
    """The words of the last Merge Gate read, by cell; the CI one is ``None`` when its list was cut short and nothing in it failed."""
    return {c["key"]: c["value"] for c in (row["merge_gate"] or {"cells": ()})["cells"]}


def _held(row: Row) -> Optional[str]:
    return next((phrase for cell, phrase in _HELD.items() if cell in _cells(row).items()), None)


def _aged(unit: _Unit) -> Optional[str]:
    return AGED if (unit.row["ci_freshness"] or {}).get("state") == "expired" else None


def _ci(unit: _Unit) -> Optional[State]:
    """What is known of CI at the Change's head while no local check, AI check or reviewer runs: progress, not read yet, or lost
    sight of; ``None`` when it settled, reported nothing, or is never read."""
    fresh, gate, since = unit.row["ci_freshness"], unit.row["merge_gate"], unit.stages["merge_gate"]["started_ms"]
    if fresh is None:
        return None
    built = unit.stages["build"]["ended_ms"] or 0  # to the second: a read within that one may still be of what was there before
    if fresh["state"] == "missing" or fresh["state"] == "outdated" and built and (gate["snapshot_ms"] or 0) < built + 1000:
        return _state("move", "Checking CI", UNREAD) if unit.reading else _state("unknown", "CI not read yet", UNREAD)
    if fresh["state"] == "outdated":
        return _state("stop", "Lost sight of CI", "The last read of CI is of another commit.")
    if fresh["state"] == "unavailable":
        seen = fresh["last_ok_ms"] or 0
        return _state("stop", "Lost sight of CI", "The last read of CI failed.", seen if seen > built else None)
    rows, cell = _rows(unit, "ci"), _cells(unit.row).get("ci")
    running = any(c["state"] == "running" for c in rows)
    if running or rows and cell == "Running":  # with none of them running, the forge still expects one it has not listed
        whole = running and not unit.cut
        return _state("move", "CI" + _tally(rows, lambda c: c["state"] == "pass") if whole else "CI running",
                      _said(None if whole else UNLISTED, _aged(unit)), since)
    return _state("unknown", "Can’t tell if CI ended", _said(UNLISTED, _aged(unit))) if cell is None else None


def _still(names: Sequence[str]) -> Optional[str]:
    """What else runs, each named once."""
    said = [n if n in ("AI",) or n.startswith("CI") or not at else n[0].lower() + n[1:] for at, n in enumerate(dict.fromkeys(names))]
    if not said:
        return None
    return f"{', '.join(said[:-1])}{' and ' if said[1:] else ''}{said[-1]} {'are' if said[1:] or said[0] in _PLURAL else 'is'} still running."


def _verify_moves(unit: _Unit) -> list[_Move]:
    """The local checks, AI checks and reviewers of the round that decides, and its Verify handing off or waiting for a worker."""
    out, ai = list[_Move](), unit.stages["ai_verification"]
    if unit.stages["mechanical_verification"]["status"] == "running":
        run = unit.row["rounds"][-1]["mechanical"] if unit.row["rounds"] else None
        count = f" · {run['harness_passed']} of {run['harness_total']}" if run is not None and run["harness_total"] else ""
        out.append(_Move(_state("move", f"Mechanical checks{count}", None, unit.stages["mechanical_verification"]["started_ms"]), "Mechanical checks"))
    if ai["status"] == "running":
        panel = unit.row["panel"]
        out.append(_Move(_state("move", f"AI panel · {panel['decided_lanes']} of {panel['expected_lanes']}" if panel is not None
                                else "AI checks" + _tally(_checks(unit), lambda c: c["status"] == "done"), None, ai["started_ms"]), "AI"))
    reviewers = _reviewers(unit)
    if busy := {r["state"] for r in reviewers} & {"running", "queued"}:
        since = min((r["anchor_epoch_ms"] for r in reviewers if r["anchor_epoch_ms"] is not None), default=None)
        count = _tally(reviewers, lambda r: r["state"] not in ("running", "queued", "unseen", "not_started", "blocked"))
        out.append(_Move(_state("move", f"Reviewers{count}", None, since), "Reviewers", busy == {"queued"}))
    queued = ai["status"] == "pending" and any(c["status"] in QUEUED for c in _checks(unit))
    if unit.stages["build"]["status"] == "pass" and (unit.verifying or queued):
        out.append(_Move(_state("move", "Starting Verify", None, unit.stages["mechanical_verification"]["ended_ms"]), "Verify", not unit.verifying))
    return out


def _moves(unit: _Unit) -> tuple[list[_Move], list[_Move]]:
    """What moves the Unit now: of what decides, the furthest behind first, and whatever else really runs for it."""
    count, now = unit.facts["round"], list[_Move]()
    step = next((phase for phase in ("Assessing", "Amending") if phase in unit.live), None)
    if step is not None:
        name, phrase = _WORKING[step]
        rounds = "" if count is None or step == "Amending" else f"Assessing {count} failed round{'' if count == 1 else 's'}"
        now.append(_Move(_state("move", rounds or phrase, None, unit.live[step]), name))
    if unit.facts["build"] == "running":
        now.append(_Move(_state("move", "Building", None, unit.stages["build"]["started_ms"]), "Build"))
    if unit.facts["build"] is None and unit.facts["ended"] is None:
        now += _verify_moves(unit)
        merge = unit.merge
        if merge is not None and merge["mark"] == "move":
            now.append(_Move(merge, "The merge"))
        ci = _ci(unit) if merge is None or merge["mark"] == "move" and _answered(unit.row, merge["since_ms"] or 0) else None
        if ci is not None and ci["mark"] == "move":
            now.append(_Move(ci, None if ci["phrase"] == "Checking CI" else "CI"))
    named, left = {m.name for m in now if not m.queued}, dict[str, _Move]()
    for phase, since in unit.live.items():
        name, phrase = _WORKING.get(phase, _AI)
        if name not in named:
            left.setdefault(name, _Move(_state("move", phrase, None, since), name))
    return now, list(left.values())


def _at_step(unit: _Unit) -> bool:
    """Whether the Unit is at a Retry-limit step, which displaces what failed before. One that no Card carries yet counts only while the newest
    Change goes on, and once all of them ended only an assessment or amendment does."""
    step, ended = unit.facts["step"], unit.facts["ended"]
    if step is None or unit.facts["delivered"]:
        return False
    if step["state"] == "not_started":
        return not (ended or unit.facts["closed_retry"] or unit.facts["retired_ms"])
    return not ended or step["state"] in ("assessment", "amendment")


def _step(unit: _Unit) -> Optional[State]:
    """What the Retry-limit step of the Unit waits for or stopped at; ``None`` while it runs."""
    step = unit.facts["step"]
    if unit.live.keys() & {"Assessing", "Amending"}:
        return None
    state, amending = step["state"], step["state"] == "amendment"
    if state == "stopped":
        return _state("park", "Parked by you", step["sentence"], (step["decision"] or {}).get("decided_ms"))
    if state == "owner_decision":
        usable = (step["assessment"] or {}).get("outcome") is not None  # then only an offer lets the owner choose, and the Inbox has none
        return _state("stop", "The Retry choice is not offered" if usable else "The Retry assessment gave no usable result", step["sentence"])
    if step["status"] in ("fail", "needs_input"):
        return _state("stop", "The amendment is blocked" if amending else "The Retry assessment is blocked", step["sentence"])
    return _state("wait", "Waits for its amendment" if amending else "Waits for an assessment", step["sentence"])


def _failed(unit: _Unit, asked: Optional[str]) -> Optional[State]:
    """The stages that failed in the round that decides, but the one the owner is ``asked`` about."""
    failed = [name for name, s in unit.stages.items() if s["status"] == "fail" and not (name == "ai_verification" and asked == "review_rejection")
              and not (name == "merge_gate" and unit.merge is not None)]  # a merge under way is newer than what that said
    if not failed:
        return None
    stage = failed[0]
    alone = "An AI check is blocked" if stage == "ai_verification" and unit.row["stage_hints"].get(stage) == "blocked" else _FAILED[stage]
    phrase = alone if len(failed) == 1 else f"{' and '.join(_CHECKERS[s] for s in failed)} checks failed"
    # The Merge Gate ends when CI was last read, which is not when it failed.
    since = None if failed == ["merge_gate"] else unit.stages[stage]["ended_ms"]
    return _state("stop", phrase, _said(_failing(unit, failed[-1]), _aged(unit) if "merge_gate" in failed else None), since)


def _review_trouble(unit: _Unit, asks: Optional[str]) -> Optional[State]:
    """The required reviewer that holds the merge once the AI checks passed, but the one whose Card ``asks`` the owner."""
    blocking = [r for r in _reviewers(unit) if r["blocks"] and (asks is None or unit.reviews.get(r["id"], (None,))[0] != asks)]
    if unit.stages["ai_verification"]["status"] not in ("pass", "warn"):
        return None
    # A review that ended badly says more than one that never started, and that is not known while another still goes on.
    worst = next((r for r in blocking if r["state"] in _REVIEW_ENDS), None)
    if worst is None and (not blocking or any(r["state"] in ("running", "queued", "unseen") for r in blocking)):
        return None
    worst = worst or blocking[0]
    return _state("stop", (_REVIEW_ENDS.get(worst["state"]) or "{} never reviewed it").format(worst["name"]), "Required before the merge.")


def _trouble(unit: _Unit, need: Optional[Row] = None) -> Optional[State]:
    """What holds the round that decides, whatever runs beside it: the first of what failed, naming the others. ``need``: what the owner is
    asked, which is not said again."""
    asked, inconclusive = need["kind"] if need is not None else None, unit.stages["ai_verification"]["status"] == "warn"
    found = [_failed(unit, asked),
             _state("stop", "AI checks were inconclusive", None, unit.stages["ai_verification"]["ended_ms"])
             if inconclusive and unit.row["countersign"] is None and asked != "review_rejection" else None,
             None if asked == "specialist_rejection" else _review_trouble(unit, need["card_id"] if need is not None else None), _hold(unit)]
    states = [s for s in found if s is not None]
    if not states:
        return None
    return {**states[0], "reason": _said(states[0]["reason"], *(f"{s['phrase']}." for s in states[1:]), RETRY_CLOSED if unit.facts["closed_retry"] else None)}


def _hold(unit: _Unit) -> Optional[State]:
    """What the last read of the Change that can still be used says holds its merge. Being behind matters only once its checks passed."""
    row = unit.row
    if row["merge_gate"] is None or row["merge_gate"]["stale"] or (row["ci_freshness"] or {"state": "fresh"})["state"] not in ("fresh", "expired") \
            or unit.merge is not None:
        return None
    phrase = _held(row)
    if phrase is None or phrase == _HELD["branch", "Behind"] and unit.stages["ai_verification"]["status"] not in ("pass", "warn", "skipped"):
        return None
    return _state("stop", phrase, _said(UNLISTED if _cells(row).get("ci") is None else None, _aged(unit)))


def _waits(unit: _Unit) -> Optional[State]:
    """The Unit or Change it is known to wait for."""
    why = unit.row["queue_reason"] or {}
    if why.get("kind") == "upstream_unit":
        names, since = [unit.titles.get(key, key) for key in why["on"]], unit.row["rounds"][-1]["started_ms"] if unit.row["rounds"] else None
        return _state("wait", f"Waits for “{names[0]}”{f' and {len(names) - 1} more' if len(names) > 1 else ''}", None, since)
    if why.get("kind") == "stack_parent":
        return _state("wait", f"Waits for {why['parent']['ref']} to merge", None, unit.stages["build"]["ended_ms"])
    return None


def _build(unit: _Unit) -> Optional[State]:
    """What its current Build waits for or stopped at; ``None`` while it runs or asks the owner."""
    status, build = unit.facts["build"], unit.stages["build"]
    if status not in QUEUED:
        crashed = any(c["crash_stop"] for r in unit.row["rounds"][-1:] for c in r["cards"] if c["phase"] == "build")
        return _state("stop", "Build crashed" if crashed else "Build is blocked", None, build["ended_ms"]) if build["status"] == "fail" else None
    since = unit.row["rounds"][-1]["started_ms"] if unit.row["rounds"] else None
    return _waits(unit) or (_state("wait", "Waits for a worker", None, since) if status == "ready" else _state("stop", "Queued, no reason recorded", None, since))


def _answered(row: Row, sent_ms: int) -> bool:
    """Whether a forge read that succeeded after a merge was sent still found the Change open."""
    read_ms = (row["ci_freshness"] or {}).get("last_ok_ms")
    return read_ms is not None and read_ms > sent_ms and (row["change"] or {}).get("state") == "open"


def _landing(unit: _Unit) -> Optional[State]:
    """A merge that was sent and that no later read settled. One the forge accepted is on its way until a read shows what holds
    it, whatever try was refused since, and while the last read cannot be used after one that could, nobody knows."""
    row, tried = unit.row, unit.landing
    if tried is None:
        return None
    if tried["sent_ms"] is not None and not _answered(row, tried["sent_ms"]):
        return _state("stop", "Can’t tell if it merged", UNCONFIRMED, tried["sent_ms"])
    queued, clear = tried["queued_ms"], _held(row) is None and _cells(row).get("ci") != "Rejected"
    if queued is None or _answered(row, queued) and not (clear and row["ci_freshness"]["state"] in ("fresh", "expired")):
        return None
    return _state("move", "Merging", "The forge accepted the merge and has not finished it.", queued)


def _idle(unit: _Unit) -> State:
    """What a Unit that nothing failed or moves is at. A Build that passed without a Verify is stopped: nobody holds it."""
    build, checks, ai = (unit.stages[s]["status"] for s in ("build", "mechanical_verification", "ai_verification"))
    row, ci, waits = unit.row, _ci(unit) if unit.row["change"] is not None else None, _waits(unit)
    if ai in ("pass", "warn", "skipped"):
        line = _UNPUBLISHABLE.get((row["badge"], row["tone"]))
        # The Merge Gate of an open Change has the badge ``Checking`` too: only a disabled Publish says there is none yet.
        if line is not None and any(a["kind"] == "publish_change" and not a["enabled"] for a in row["actions"]):
            return _state("stop" if row["tone"] == "warn" else "unknown", line.rpartition(" · ")[2], "Verified locally. No pull request yet.")
        return ci or _at_gate(unit)
    if (known := ci or waits) is not None:
        return known
    if build == "pass" and ai == "pending" and checks != "unknown":
        began = checks != "pending" or row["state"] == "gate_wait"
        return _state("stop", "Verify has not resumed" if began else "Verify never started", "Build passed.", unit.stages["build"]["ended_ms"])
    return _state("unknown", "Can’t tell what it is doing", "Its records are incomplete.")


def _at_gate(unit: _Unit) -> State:
    """What the last read of its Merge Gate leaves a verified Unit at."""
    cells, gate, tried, aged = _cells(unit.row), unit.row["merge_gate"], unit.landing, _aged(unit)
    if gate is not None and gate["ready_to_land"]:
        if tried is not None and tried["refused_ms"] is not None:
            return _state("stop", "The merge was refused", aged, tried["refused_ms"])
        return _state("unknown", "Ready to merge", _said("Nothing says a merge has started.", aged))
    if cells.get("ci") == "Running":
        return _state("unknown", "No CI result yet", _said("CI has run no check of this commit.", aged))
    if cells.get("reviews") == "Pending":
        return _state("wait", "Waits for a review on the pull request", aged)
    return _state("unknown", "Can’t tell what it waits for", "Its checks passed. Nothing says what holds it.")


def _merged(row: Row, reviewers: Sequence[Row]) -> State:
    """What its owner accepted to merge it: a result of the countersigned round, or a reviewer's."""
    results = next((r["verdicts"].values() for r in reversed(row["rounds"]) if r["verdicts"]), ()) if row["countersign"] else ()
    reviews = [r["state"] for r in reviewers if r["accepted"]]
    over = {verdict_tone(v) for v in (*results, *reviews)} - {"pass"}
    what = "a rejection" if "reject" in over else "an inconclusive result" if "warn" in over else "a missing review"
    return _state("done", f"Merged over {what}" if over else "Merged", "You accepted it." if over else None, (row["change"] or {}).get("merged_ms"))


def _stands(unit: _Unit, moved: bool, queued: Optional[State]) -> Optional[State]:
    """What the Unit is at apart from what moves it, by what displaces what: a merge nobody confirmed, its current Build, its Retry-limit
    step, how it ended, what failed, and, only when nothing of it is ``moved``, what it was left at. ``queued``: what a pause holds of it."""
    if unit.merge is not None and unit.merge["mark"] == "stop":
        return unit.merge
    if unit.facts["build"] is not None:
        return _build(unit)
    if _at_step(unit):
        return _step(unit)
    if unit.facts["ended"] is not None:
        return _merged(unit.row, unit.facts["reviewers"]) if unit.facts["ended"] == "merged" else _state("closed", "Closed, not merged")
    return _trouble(unit) or (_waits(unit) if moved else queued or _idle(unit))


def _asks(unit: _Unit, need: Row) -> State:
    """What the Unit needs from the owner, and what else holds it. A question while it is at a Build or a step is about that."""
    state: State = need["sidebar"]
    if need["kind"] == "land_change" and unit.merge is not None and unit.merge["mark"] == "stop":
        return {**state, "reason": unit.merge["reason"]}
    alone = unit.facts["build"] is not None or unit.facts["ended"] is not None or _at_step(unit)
    trouble = None if alone else _trouble(unit, need)
    return state if trouble is None else {**state, "reason": _said(state["reason"], f"{trouble['phrase']}.")}


class _Decision(NamedTuple):
    state: State  # its reason says all but what else runs
    running: Sequence[str]  # what else runs, by name
    stands: Optional[State]  # what it is at when that is its state, whether or not a pause holds it
    delivered: bool


def _decide(unit: _Unit, need: Optional[Row], paused: bool) -> _Decision:
    """The one state of a Unit. A pause holds what waits, what stopped and what only a queued Card would move before urgency is compared;
    what really runs, and what the owner is asked, it leaves."""
    current, left = _moves(unit)
    held = next(({**m.state, "mark": "wait"} for m in current if m.queued), None) if paused else None
    current = [m for m in current if not (paused and m.queued)]
    moves = [*current, *left]
    stands = _stands(unit, bool(current), held)
    first = moves[0] if moves and not unit.facts["delivered"] else None
    at, stands = stands, _parked(stands) if paused and stands is not None else stands
    delivered = stands is not None and stands["mark"] == "done" and first is None
    if need is not None:
        state, first, at = _asks(unit, need), None, None
    elif first is not None and (stands is None or stands["mark"] != "stop"):
        also = stands["reason"] if stands is not None and stands["phrase"] == PAUSED else f"{stands['phrase']}." if stands is not None and stands["mark"] == "wait" else None
        state, at = {**first.state, "reason": _said(first.state["reason"], also)}, None
    else:
        state, first = stands or _state("unknown", "Can’t tell what it is doing", "Its records are incomplete."), None
    names = [m.name for m in moves if m is not first and m.name is not None and not m.queued]
    return _Decision(state, [*names, *unit.elsewhere], at, delivered)


# --- one Workstream ----------------------------------------------------------------------------------------------


class Source(NamedTuple):
    """One Workstream of a read: its overlaid detail (`with_attention`, freshness, stack waits), its view's facts and its Inbox
    items in `inbox.order_items` order, each with its ``sidebar`` state."""

    detail: Row
    facts: Row
    items: Sequence[Row]
    reading: Collection[str] = ()  # the entries whose Change is being read right now (`ci_freshness.reading`)


def _needs(source: Source, delivered: Collection[str]) -> tuple[dict[str, Row], dict[str, str]]:
    """What each Unit first needs from the owner, by its lead entry: of its entries, else of a reviewer, assessment or amendment
    that works for it, unless it is ``delivered``. The second are the latter Units by the id of that item: it is a row of the
    Workstream, which counts it."""
    leads, helps = source.facts["sidebar"]["leads"], source.facts["sidebar"]["helps"]
    own, asked = dict[str, Row](), dict[str, Row]()
    for item in (i for i in source.items if i["lane"] == "needs_you"):
        helped = leads.get(helps.get(item["card_id"]))
        if item["unit_key"] in leads:
            own.setdefault(leads[item["unit_key"]], item)
        elif helped is not None and helped not in delivered:
            asked.setdefault(helped, item)
    return {**asked, **own}, {item["id"]: key for key, item in asked.items() if key not in own}


def _running_ci(row: Row) -> Optional[str]:
    """CI of a Change that no longer decides, by its number, only while its last read is current: an old one proves nothing still runs."""
    if (row["ci_freshness"] or {}).get("state") != "fresh" or not any(c["group"] == "ci" and c["state"] == "running" for c in row["checks"]):
        return None
    return f"CI of {'!' if row['change']['forge'] == 'gitlab' else '#'}{row['change']['change_id']}"


def _applying(source: Source) -> dict[str, _Unit]:
    """What still applies to each Unit, by the key of its lead entry."""
    extra, rows = source.facts["sidebar"], {u["key"]: u for u in source.detail["units"]}
    titles = {key: row["title"] for key, row in rows.items()}
    verifying, reading, cut = set(extra["verifying"]), set(source.reading), set(extra["cut"])
    out: dict[str, _Unit] = {}
    for lead, facts in extra["units"].items():
        by, live = facts["by"], dict[str, Optional[int]]()
        for phase, since in {card: what for key in facts["entries"] for card, what in extra["working"][key].items()}.values():
            known = [at for at in (since, live.get(phase)) if at is not None]
            live[phase] = min(known, default=None)
        row = rows[by]
        if facts["retired_ms"] is not None and row["ci_freshness"] is not None and ((row["merge_gate"] or {}).get("snapshot_ms") or 0) < facts["retired_ms"]:
            row = {**row, "ci_freshness": {**row["ci_freshness"], "state": "missing"}}  # that read is as old as the results the archived Build retired
        passed = [key for key in facts["entries"] if key != by or facts["build"] is not None]
        if any(key in verifying for key in passed):
            live["handoff"] = None
        unit = _Unit(row, facts, {s["stage"]: s for s in facts["stages"]}, live, [name for key in passed if (name := _running_ci(rows[key]))],
                     by in verifying, by in reading, by in cut, extra["landing"].get(by), extra["reviews"][by], titles)
        out[lead] = unit if facts["build"] is not None or facts["ended"] is not None else unit._replace(merge=_landing(unit))
    return out


def _framing_rows(detail: Row, statuses: Mapping[str, str]) -> list[tuple[str, State]]:
    """Define and Design where they run, wait or stopped; one that needs the owner is its Inbox item's row. ``statuses``: of each phase without
    the amendments of its Units, which are those Units' own."""
    out = []
    for step in detail["framing_steps"]:
        phase, label, latest, status = step["phase"], step["label"], step["latest"], statuses[step["phase"]]
        if step["need"] is not None or latest is None:
            continue
        if status == "running":
            count = max((a["candidate_count"] for a in detail["arenas"] if a["target"] == phase), default=0)
            word = "Investigating" if detail["mode"] == "investigate" else _FRAMING[phase]
            state = _state("move", f"{word} · {count} candidates" if count > 1 else word, None, step["started_ms"])
        elif status in ("fail", "warn"):
            state = _state("stop", f"{label} {'is blocked' if status == 'fail' else 'gave no usable result'}", None, step["ended_ms"])
        elif status == "pending":
            state = _state("wait", f"{label} waits for a worker")
        else:
            continue
        out.append((f"framing:{phase}", state))
    return out


def _shared_rows(source: Source, units: Mapping[str, _Unit], states: Mapping[str, State]) -> tuple[list[tuple[str, State]], set[str]]:
    """One row per cause that holds several Units (one missing base branch, one Unit or Change they all wait for), and the
    Units such a row speaks for: each keeps its own state but is counted there once. A Change is named by its URL: two
    Repositories can each have a #5."""
    held, leads = dict[tuple[str, ...], list[str]](), source.facts["sidebar"]["leads"]
    spoken: set[str] = set()
    for lead, unit in ((u["key"], units[u["key"]].row) for u in source.detail["units"] if u["key"] in states):
        state, why = states[lead], unit["queue_reason"] or {}
        bases = [a["pins"] for a in unit["actions"] if a["kind"] == "publish_change" and not a["enabled"]]
        if state["mark"] == "stop" and bases and (unit["badge"], unit["tone"]) in _UNPUBLISHABLE:
            held.setdefault(("base", str(bases[0]["repo"]).lower(), str(bases[0].get("base_branch"))), []).append(lead)
        elif state["mark"] == "wait" and why.get("kind") in ("upstream_unit", "stack_parent"):
            held.setdefault((why["kind"], *sorted({leads[key] for key in why["on"]}), *([why["parent"]["url"]] if why.get("parent") else [])), []).append(lead)
    out = []
    for cause, keys in held.items():
        if len(keys) < 2:
            continue
        spoken.update(keys)
        first = states[keys[0]]
        since = min((s for k in keys if (s := states[k]["since_ms"]) is not None), default=None)
        out.append((f"shared:{':'.join(cause)}", _state(first["mark"], first["phrase"], f"Holds {len(keys)} Units.", since, keys)))
    return out, spoken


def _tail(source: Source, states: Mapping[str, State]) -> Optional[State]:
    """What an open Workstream whose every known Unit is settled is: between Units, or left open."""
    detail, work = source.detail, source.facts["work"]
    total = len(states)
    since = max((u["change"]["merged_ms"] for u in detail["units"] if (u["change"] or {}).get("merged_ms") is not None), default=None)
    if any(s["mark"] not in ("done", "closed") for s in states.values()):
        return None
    if work["live"]:
        return _state("unknown", "Can’t tell what it is doing", "One of its Cards is still open.")
    if not total and detail["mode"] == "investigate":
        return _state("open", "Report ready", "It is not marked Done.")
    if work["plan"] == "left" or not total or _not_started(detail, total):
        return _state("stop", "Next Unit never started" if total else "No Unit has started", None, since)
    ended = "merged" if all(s["mark"] == "done" for s in states.values()) else "finished"
    known = f"{'The one known Unit is' if total == 1 else f'All {total} known Units are'} {ended}."
    why = {"complete": "It is not marked Done.", "unreadable": "Its plan could not be read, so it may not be finished."}.get(
        work["plan"], "No plan size, so it may not be finished.")
    return _state("open", "Left open", f"{known} {why}", since)


def _closed(detail: Row) -> State:
    if {u["change"]["state"] for u in detail["units"] if u["change"] is not None} == {"closed"}:
        return _state("closed", "Abandoned", "No pull request was merged.")
    return _state("done", "Report ready" if detail["mode"] == "investigate" else "Done")


def _parked(state: State) -> State:
    """A state of a paused Workstream: what only waits or stopped is held by the pause."""
    return {**state, "mark": "park", "phrase": PAUSED, "reason": f"{state['phrase']}."} if state["mark"] in ("stop", "wait") else state


def _not_started(detail: Row, started: int) -> Optional[int]:
    """Planned Units without a Card, given how many have one; ``None`` when no plan says how many there will be."""
    if detail["dependency_plan"] is not None:
        return sum(1 for n in detail["dependency_plan"]["nodes"] if n["unit_key"] is None)
    return None if detail["planned_units"] is None else max(0, detail["planned_units"] - started)


def _summary(said: Sequence[tuple[State, Sequence[str]]], running: Sequence[str]) -> State:
    """The most urgent state, whose reason also counts the other kinds of trouble and motion beside it and names once what else runs
    beside each (``running``: also beside the Units a row speaks for), but for a Unit already counted as moving."""
    first, beside = min(said, key=lambda s: MARKS.index(s[0]["mark"]))
    words = {"you": "needing you", "stop": "stopped", "move": "moving", "wait": "waiting"}
    others = [f"{n} {word}" for mark, word in words.items() if mark != first["mark"] and (n := sum(1 for s, _ in said if s["mark"] == mark))]
    names = [*beside, *(name for s, more in said if s["mark"] != "move" for name in more), *running]
    return {**first, "reason": _said(first["reason"], f"Also {', '.join(others)}." if others else None, _still(names))}


def states(source: Source, paused: Optional[bool]) -> dict[str, Any]:
    """``{sidebar, units, tally}`` of one Workstream: its own ``sidebar``, the ``state``, ``group`` and ``filters`` of each entry,
    which are its Unit's, and how many situations are under each filter. A Unit counts once however many entries it has, and
    not at all when a row speaks for it: a shared cause, or the question of a reviewer that works for it."""
    detail, closed, leads = source.detail, source.facts["closed"] is True, source.facts["sidebar"]["leads"]
    applying = _applying(source)
    decided = {key: _decide(unit, None, paused is True) for key, unit in applying.items()}
    delivered = {key for key, found in decided.items() if found.delivered}
    needs, asking = _needs(source, delivered)
    decided.update({key: _decide(applying[key], need, paused is True) for key, need in needs.items()})
    units = {key: {**found.state, "reason": _said(found.state["reason"], _still(found.running))} for key, found in decided.items()}
    spoken = set(asking.values())  # the Units a row speaks for
    rows: list[tuple[str, State]] = []
    if closed:
        left = _state("open", "Not finished", "Its Workstream is Done.")
        units = {key: s if s["mark"] in ("done", "closed") else left for key, s in units.items()}
        rows.append(("workstream", _closed(detail)))
    else:
        loose = [i for i in source.items if i["lane"] == "needs_you" and i["unit_key"] not in leads]
        rows += [(i["id"], i["sidebar"]) for i in loose] + _framing_rows(detail, source.facts["sidebar"]["framing"])
        shared, held = _shared_rows(source, applying, {key: found.stands for key, found in decided.items() if found.stands is not None})
        rows, spoken = rows + shared, spoken | held
        if not rows and (tail := _tail(source, units)) is not None:
            rows.append(("workstream", tail))
        if paused:
            rows, count = [(i, _parked(s)) for i, s in rows], detail["running_count"]
            finishing = f"{count} Card{' is' if count == 1 else 's are'} still finishing." if count else None
            rows.insert(0, ("pause", _state("park", PAUSED, finishing)))
        elif paused is None:
            rows.append(("pause", _state("unknown", "Can’t tell if this is paused")))
    asked = {i["id"] for i in source.items}
    served: list[dict[str, Any]] = [{"id": rid, "item_id": rid if rid in asked else None, "state": s, "filters": [m for m in TALLIED if m == s["mark"]]} for rid, s in rows]
    placed: dict[str, dict[str, Any]] = {key: {"state": s, "group": s["mark"] if s["mark"] in ("done", "closed") else "current",
                    "filters": [m for m in TALLIED if m == s["mark"] and key not in spoken]} for key, s in units.items()}
    said = [(decided[asking[rid]].state, decided[asking[rid]].running) if rid in asking else (s, ()) for rid, s in rows]
    said += [(s, ()) if closed else (decided[key].state, decided[key].running) for key, s in units.items() if key not in spoken]
    top = _summary(said, [name for key in sorted(spoken) for name in decided[key].running]) if said else \
        _state("unknown", "Can’t tell what it is doing", "Its records are incomplete.")
    under = [f for r in (*served, *placed.values()) for f in r["filters"]]
    return {"units": {u["key"]: placed[leads[u["key"]]] for u in detail["units"]}, "tally": {m: under.count(m) for m in TALLIED}, "sidebar": {
        "state": top, "header_mark": top["mark"], "merged_count": len(delivered),
        "not_started_count": _not_started(detail, len(units)), "rows": served,
        "group": "done" if closed else "left_open" if top["mark"] == "open" else "active", "filters": [m for m in TALLIED if m in under]}}


def attach(payload: Row, found: Mapping[str, Any]) -> dict[str, Any]:
    """A list summary or a detail with its `states`; never mutates the shared memoized ``payload``."""
    return {**payload, "sidebar": found["sidebar"],
            "units": [{**u, "sidebar": {**u["sidebar"], **found["units"][u["key"]]}} for u in payload["units"]]}


def totals(found: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The list's ``sidebar_totals`` over every matching Workstream, whatever the page: how many are active (not Done) and in
    all, and under each the visible situations per filter."""
    active = [f for f in found if f["sidebar"]["group"] != "done"]
    return {"active": len(active), "all": len(found), "tallies": {
        name: {mark: sum(f["tally"][mark] for f in some) for mark in TALLIED} for name, some in (("active", active), ("all", found))}}
