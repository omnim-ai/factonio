"""`/v2` sidebar states (pure, zero I/O): the one mark, phrase, reason and age of each row the Desktop sidebar draws, a
Workstream's own rows and folds, and the totals of a whole list scope.

Presentation only, never an authorization, and no rule of its own: it words facts other modules decided. An owner need is an
Inbox item (`inbox.workstream_items`), what a round came to is its current box (`sidebar`), CI progress the served checks
under their freshness (`ci_freshness`), the Retry limit `retry_limit`, a queued Unit's wait `dependencies` and `stack_parent`,
Publish availability `publish_rules.UNAVAILABLE_WORDS`, Define and Design `framing`, and whether a Workstream is settled
`work_facts`. `states` runs at the read boundary, after the clock, stack and pause overlays, and the list and the detail both
serve it, so they agree.

A Unit is decided once, by one entry (`sidebar.with_sidebar` ``leads``), and each of its entries says that: the one that holds its
newest Build, or, once the Change that one is on was closed, one whose Change is still open. How it ended is told from all of them
(`_ended`).
Only a forge read that succeeded answers anything: a failed one never ends a doubt, and never starts or keeps a claim of its own.

Needs you outranks stopped, then moving, then waiting. ``stop`` is unfinished work nothing is seen to move, never a timeout.
Missing evidence is said in words, or is ``unknown``; an age nobody recorded is ``None``.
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
_FAILED = {"build": "Build is blocked", "mechanical_verification": "Mechanical checks failed", "ai_verification": "AI checks rejected it",
           "merge_gate": "CI failed"}
_CHECKERS = {"mechanical_verification": "Mechanical", "ai_verification": "AI", "merge_gate": "CI"}
_REVIEW_ENDS = {"reject": "{} rejected it", "crashed": "{} crashed", "malformed": "{} gave no readable result",
                "inconclusive": "{} was inconclusive", "stale": "{} reviewed another commit", "blocked": "{} is blocked"}
_HELD = {("branch", "Conflicts"): "Conflicts with its base", ("reviews", "Changes requested"): "Changes requested on the pull request",
         ("branch", "Behind"): "Behind its base"}
_UNPUBLISHABLE = {(badge, tone): line for badge, tone, line in UNAVAILABLE_WORDS.values()}  # a verified Unit whose Publish is unavailable
_FRAMING = {"define": "Defining", "design": "Designing"}
# What still runs of a Unit whose Change ended, by the phase of its Card (`sidebar.recorded` ``working``); any other is an AI check.
_WORKING = {"build": "Building", "verify-specialist": "Reviewers", "Assessing": "Assessing the failed rounds", "Amending": "Amending the Specification"}
IDLE = "Nothing is running."
NO_RETRY = "No retry has started."
RETRY_CLOSED = "Its retry was closed."
UNREAD = "CI of this commit has not been read yet."
UNLISTED = "Not all of its checks are listed."
AGED = "As last read; it is due to be read again."
UNCONFIRMED = "The merge was sent, then the forge stopped answering."


def _state(mark: str, phrase: str, reason: Optional[str] = None, since_ms: Optional[int] = None, affected: Sequence[str] = ()) -> State:
    """One served state; ``affected``: the keys of the Units one shared cause holds."""
    return {"mark": mark, "phrase": phrase, "reason": reason, "since_ms": since_ms, "affected_units": list(affected)}


def _said(*parts: Optional[str]) -> Optional[str]:
    return " ".join(p for p in parts if p) or None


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
    """The detail of the entry a Unit's newest Build is on, and what else is known of it."""

    row: Row
    stages: Mapping[str, Row]  # its sidebar's, by stage
    verifying: bool  # its Verify passed its checks and is creating its Cards
    reading: bool  # its Change is being read right now
    cut: bool  # the last read listed only some of its CI checks
    landing: Optional[Row]
    reviews: Mapping[str, Optional[str]]  # the status of each reviewer's Card
    titles: Mapping[str, str]
    unmoved: str = NO_RETRY  # what to say of a failure nothing runs beside
    paused: bool = False  # only what runs moves it: its queued Cards are held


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
    """Its reviewers; a pending one whose Card is blocked is ``blocked``: that will not end by itself."""
    return [{**r, "state": "blocked"} if r["state"] == "pending" and unit.reviews.get(r["id"]) == "blocked" else r
            for r in unit.row["sidebar"]["reviewers"]["items"] or ()]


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


def _beside(unit: _Unit) -> Optional[str]:
    """What still runs beside a Unit's trouble. The Merge Gate is ``running`` also while CI has run nothing yet."""
    stage = next((name for name, s in unit.stages.items() if s["status"] == "running"), None)
    if stage is None or stage == "merge_gate" and (_ci(unit) or {}).get("mark") != "move":
        return None
    return f"{_CHECKERS.get(stage, 'Build')} is still running."


def _running(unit: _Unit) -> Optional[State]:
    """The first thing seen to run in the current round, or queued to: not under a pause, which holds every queued Card."""
    stage = next((s for s in unit.stages.values() if s["status"] == "running"), None)
    name, since = (stage["stage"], stage["started_ms"]) if stage is not None else (None, None)
    if name == "build":
        return _state("move", "Building", None, since)
    if name == "mechanical_verification":
        run = unit.row["rounds"][-1]["mechanical"] if unit.row["rounds"] else None
        count = f" · {run['harness_passed']} of {run['harness_total']}" if run is not None and run["harness_total"] else ""
        return _state("move", f"Mechanical checks{count}", None, since)
    if name == "ai_verification":
        panel = unit.row["panel"]
        return _state("move", f"AI panel · {panel['decided_lanes']} of {panel['expected_lanes']}" if panel is not None
                      else "AI checks" + _tally(_checks(unit), lambda c: c["status"] == "done"), None, since)
    reviewers = _reviewers(unit)
    if any(r["state"] in ("pending", "queued") and (not unit.paused or unit.reviews.get(r["id"]) == "running") for r in reviewers):
        since = min((r["anchor_epoch_ms"] for r in reviewers if r["anchor_epoch_ms"] is not None), default=None)
        return _state("move", "Reviewers" + _tally(reviewers, lambda r: r["state"] not in ("pending", "queued", "not_started", "blocked")), None, since)
    queued = not unit.paused and unit.stages["ai_verification"]["status"] == "pending" and any(c["display_status"] == "queued" for c in _checks(unit))
    if unit.stages["build"]["status"] == "pass" and (unit.verifying or queued):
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
    beside = _beside(unit)
    if failed:
        stage, builds = failed[0], [c for r in unit.row["rounds"][-1:] for c in r["cards"] if c["phase"] == "build"]
        crashed = stage == "build" and any(c["crash_stop"] for c in builds)
        alone = "An AI check is blocked" if stage == "ai_verification" and unit.row["stage_hints"].get(stage) == "blocked" else _FAILED[stage]
        phrase = "Build crashed" if crashed else alone if len(failed) == 1 or stage == "build" else \
            f"{' and '.join(_CHECKERS[s] for s in failed)} checks failed"
        # The Merge Gate ends when CI was last read, which is not when it failed.
        since = None if failed == ["merge_gate"] else unit.stages[stage]["ended_ms"]
        aged = _aged(unit) if "merge_gate" in failed else None
        return _state("stop", phrase, _said(_failing(unit, failed[-1]), aged, beside or unit.unmoved), since)
    if unit.stages["ai_verification"]["status"] == "warn" and unit.row["countersign"] is None:
        return _state("stop", "AI checks were inconclusive", beside or unit.unmoved, unit.stages["ai_verification"]["ended_ms"])
    blocking = [r for r in _reviewers(unit) if r["blocks"]]
    if unit.stages["ai_verification"]["status"] not in ("pass", "warn") or not blocking or any(r["state"] in ("pending", "queued") for r in blocking):
        return None
    # A review that ended badly says more than one that never started.
    worst = next((r for r in blocking if r["state"] in _REVIEW_ENDS), blocking[0])
    ended = _REVIEW_ENDS.get(worst["state"])
    phrase = (ended or "{} never reviewed it").format(worst["name"])
    return _state("stop", phrase, _said("Required before the merge.", beside or IDLE))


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
        return _state("stop", "Verify has not resumed" if began else "Verify never started", f"Build passed. {IDLE}", unit.stages["build"]["ended_ms"])
    if any(c["status"] == "ready" for c in cards):
        return _state("wait", "Waits for a worker", None, since)
    if unit.stages["build"]["status"] == "pending" and cards:
        return _state("stop", "Queued, no reason recorded", IDLE, since)
    return None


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


def _verified(unit: _Unit) -> State:
    """A Unit whose checks passed and that has not landed."""
    row = unit.row
    line = _UNPUBLISHABLE.get((row["badge"], row["tone"]))
    # The Merge Gate of an open Change has the badge ``Checking`` too: only a disabled Publish says there is none yet.
    if line is not None and any(a["kind"] == "publish_change" and not a["enabled"] for a in row["actions"]):
        phrase = line.rpartition(" · ")[2]
        missing = row["tone"] == "warn"
        return _state("stop" if missing else "unknown", phrase, "Verified locally. No pull request yet.")
    ci = _ci(unit)
    return ci if ci is not None and ci["mark"] != "unknown" else _at_gate(unit, ci)


def _at_gate(unit: _Unit, ci: Optional[State]) -> State:
    """What the last read of its Merge Gate says holds a verified Unit; ``ci``: what that read leaves unknown of CI."""
    cells, gate, tried, aged = _cells(unit.row), unit.row["merge_gate"], unit.landing, _aged(unit)
    if held := _held(unit.row):
        return _state("stop", held, _said(IDLE if ci is None else ci["reason"], aged if ci is None else None))
    if ci is not None:
        return ci
    if gate is not None and gate["ready_to_land"]:
        if tried is not None and tried["refused_ms"] is not None:
            return _state("stop", "The merge was refused", _said(IDLE, aged), tried["refused_ms"])
        return _state("unknown", "Ready to merge", _said("Nothing says a merge has started.", aged))
    if cells.get("ci") == "Running":
        return _state("unknown", "No CI result yet", _said("CI has run no check of this commit.", aged))
    if cells.get("reviews") == "Pending":
        return _state("wait", "Waits for a review on the pull request", aged)
    return _state("unknown", "Can’t tell what it waits for", "Its checks passed. Nothing says what holds it.")


def _merged(row: Row) -> State:
    """What its owner accepted to merge it: a result of the countersigned round, or a reviewer's."""
    results = next((r["verdicts"].values() for r in reversed(row["rounds"]) if r["verdicts"]), ()) if row["countersign"] else ()
    reviews = [r["state"] for r in row["sidebar"]["reviewers"]["items"] or () if r["accepted"]]
    over = {verdict_tone(v) for v in (*results, *reviews)} - {"pass"}
    what = "a rejection" if "reject" in over else "an inconclusive result" if "warn" in over else "a missing review"
    return _state("done", f"Merged over {what}" if over else "Merged", "You accepted it." if over else None, (row["change"] or {}).get("merged_ms"))


def _ended(key: str, rows: Mapping[str, Row], extra: Row) -> Optional[State]:
    """How the Unit of the entries ``rows``, led by ``key``, ended, or what still runs of it then; ``None`` while its newest Build is
    queued or the Change of its lead has not ended. A merge of any of its Changes outlives a later one that was closed."""
    lead, change = rows[key], rows[extra["changes"][key]]["change"] or {}
    if lead["activity"] == "merged":
        return _merged(lead)
    newest = lead["rounds"][-1]["cards"] if lead["rounds"] else ()
    if change.get("state") not in ("merged", "closed") or any(c["phase"] == "build" and c["status"] in QUEUED for c in newest):
        return None
    merged = next((row for row in rows.values() if row["activity"] == "merged"), None)
    working = extra["working"][key] or [w for k in rows if merged is None for w in extra["working"][k]]
    if working:
        phase, since = working[-1]
        return _state("move", _WORKING.get(phase, "AI checks"), None, since)
    return _merged(merged) if merged is not None else _state("closed", "Closed, not merged")


def _unit_state(unit: _Unit) -> State:
    if landing := _landing(unit):  # newer than what the Merge Gate last said
        unit = unit._replace(stages={**unit.stages, "merge_gate": {**unit.stages["merge_gate"], "status": "pending"}})
        if landing["mark"] == "stop":
            return {**landing, "reason": _said(landing["reason"], _beside(unit))}
    if found := _limit(unit) or _failed(unit) or _running(unit) or landing:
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
    reading: Collection[str] = ()  # the entries whose Change is being read right now (`ci_freshness.reading`)


def _needs(source: Source, ended: Mapping[str, Optional[State]]) -> tuple[dict[str, Row], set[str]]:
    """What each Unit first needs from the owner, by its lead entry: of its entries, else of a reviewer, assessment or amendment
    that works for it while it is not merged. The second are the Units of the latter: that item is a row of the Workstream, which
    counts it."""
    leads, helps = source.facts["sidebar"]["leads"], source.facts["sidebar"]["helps"]
    own, asked = dict[str, Row](), dict[str, Row]()
    for item in (i for i in source.items if i["lane"] == "needs_you"):
        helped = leads.get(helps.get(item["card_id"]))
        if item["unit_key"] in leads:
            own.setdefault(leads[item["unit_key"]], item)
        elif helped is not None and (ended[helped] or {}).get("mark") != "done":
            asked.setdefault(helped, item)
    return {**asked, **own}, asked.keys() - own.keys()


def _unit_states(source: Source, ended: Mapping[str, Optional[State]], needs: Mapping[str, Row], paused: bool = False) -> dict[str, State]:
    """The one state of each Unit, by the key of its lead entry. What it ``needs`` from the owner comes first, then how it ``ended``."""
    detail, extra = source.detail, source.facts["sidebar"]
    leads, rows = extra["leads"], {u["key"]: u for u in detail["units"]}
    titles = {key: row["title"] for key, row in rows.items()}
    verifying, reading, cut = set(extra["verifying"]), set(source.reading), set(extra["cut"])
    out: dict[str, State] = {}
    for key, row in ((k, r) for k, r in rows.items() if leads[k] == k):
        if (need := needs.get(key)) is not None:
            sent = (extra["landing"].get(need["unit_key"]) or {}).get("sent_ms") if need["kind"] == "land_change" else None
            lost = sent is not None and not _answered(rows[need["unit_key"]], sent)
            out[key] = {**need["sidebar"], **({"reason": UNCONFIRMED} if lost else {})}
        elif (over := ended[key]) is not None:
            out[key] = over
        else:
            alone = extra["alone"].get(key)
            row = row if alone is None else {**row, "sidebar": alone}
            unit = _Unit(row, {s["stage"]: s for s in row["sidebar"]["stages"]}, key in verifying, key in reading, key in cut,
                         extra["landing"].get(key), extra["reviews"][key], titles, NO_RETRY if alone is None else RETRY_CLOSED)
            out[key] = _unit_state(unit)
            if paused and (going := _unit_state(unit._replace(paused=True)))["mark"] != "move":
                out[key] = _parked(out[key], "move")
            elif paused:
                out[key] = going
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
            state = _state("stop", f"{label} {'is blocked' if step['status'] == 'fail' else 'gave no usable result'}", IDLE, step["ended_ms"])
        elif step["status"] == "pending":
            state = _state("wait", f"{label} waits for a worker")
        else:
            continue
        out.append((f"framing:{phase}", state))
    return out


def _shared_rows(source: Source, states: Mapping[str, State]) -> tuple[list[tuple[str, State]], set[str]]:
    """One row per cause that holds several Units (one missing base branch, one Unit or Change they all wait for), and the
    Units such a row speaks for: each keeps its own state but is counted there once. A Change is named by its URL: two
    Repositories can each have a #5."""
    held, leads = dict[tuple[str, ...], list[str]](), source.facts["sidebar"]["leads"]
    spoken: set[str] = set()
    for unit in (u for u in source.detail["units"] if u["key"] in states):
        state, why = states[unit["key"]], unit["queue_reason"] or {}
        bases = [a["pins"] for a in unit["actions"] if a["kind"] == "publish_change" and not a["enabled"]]
        if state["mark"] == "stop" and bases and (unit["badge"], unit["tone"]) in _UNPUBLISHABLE:
            held.setdefault(("base", str(bases[0]["repo"]).lower(), str(bases[0].get("base_branch"))), []).append(unit["key"])
        elif state["mark"] == "wait" and why.get("kind") in ("upstream_unit", "stack_parent"):
            held.setdefault((why["kind"], *sorted({leads[key] for key in why["on"]}), *([why["parent"]["url"]] if why.get("parent") else [])), []).append(unit["key"])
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
        return _state("stop", "Next Unit never started" if total else "No Unit has started", IDLE, since)
    ended = "merged" if all(s["mark"] == "done" for s in states.values()) else "finished"
    known = f"{'The one known Unit is' if total == 1 else f'All {total} known Units are'} {ended}."
    why = {"complete": "It is not marked Done.", "unreadable": "Its plan could not be read, so it may not be finished."}.get(
        work["plan"], "No plan size, so it may not be finished.")
    return _state("open", "Left open", f"{known} {why}", since)


def _closed(detail: Row) -> State:
    if {u["change"]["state"] for u in detail["units"] if u["change"] is not None} == {"closed"}:
        return _state("closed", "Abandoned", "No pull request was merged.")
    return _state("done", "Report ready" if detail["mode"] == "investigate" else "Done")


def _parked(state: State, *also: str) -> State:
    """A state of a paused Workstream: what only waits or stopped is held by the pause, and so are the marks ``also``."""
    held = state["mark"] in ("stop", "wait", *also)
    return {**state, "mark": "park", "phrase": "Paused by you", "reason": f"{state['phrase']}."} if held else state


def _not_started(detail: Row, started: int) -> Optional[int]:
    """Planned Units without a Card, given how many have one; ``None`` when no plan says how many there will be."""
    if detail["dependency_plan"] is not None:
        return sum(1 for n in detail["dependency_plan"]["nodes"] if n["unit_key"] is None)
    return None if detail["planned_units"] is None else max(0, detail["planned_units"] - started)


def _summary(states: Sequence[State]) -> State:
    """The most urgent state, whose reason also counts the other kinds of trouble and motion beside it."""
    first = min(states, key=lambda s: MARKS.index(s["mark"]))
    words = {"you": "needing you", "stop": "stopped", "move": "moving", "wait": "waiting"}
    others = [f"{n} {word}" for mark, word in words.items() if mark != first["mark"] and (n := sum(1 for s in states if s["mark"] == mark))]
    return {**first, "reason": _said(first["reason"], f"Also {', '.join(others)}." if others else None)}


def states(source: Source, paused: Optional[bool]) -> dict[str, Any]:
    """``{sidebar, units, tally}`` of one Workstream: its own ``sidebar``, the ``state``, ``group`` and ``filters`` of each entry,
    which are its Unit's, and how many situations are under each filter. A Unit counts once however many entries it has, and
    not at all when a row speaks for it: a shared cause, or the question of a reviewer that works for it."""
    detail, closed, leads = source.detail, source.facts["closed"] is True, source.facts["sidebar"]["leads"]
    entries: dict[str, dict[str, Row]] = {}  # of each Unit, by its lead
    for u in detail["units"]:
        entries.setdefault(leads[u["key"]], {})[u["key"]] = u
    ended = {key: _ended(key, mine, source.facts["sidebar"]) for key, mine in entries.items()}
    needs, spoken = _needs(source, ended)
    units = _unit_states(source, ended, needs)
    rows: list[tuple[str, State]] = []
    if closed:
        left = _state("open", "Not finished", "Its Workstream is Done.")
        units = {key: s if s["mark"] in ("done", "closed") else left for key, s in units.items()}
        rows.append(("workstream", _closed(detail)))
    else:
        loose = [i for i in source.items if i["lane"] == "needs_you" and i["unit_key"] not in leads]
        rows += [(i["id"], i["sidebar"]) for i in loose] + _framing_rows(detail)
        shared, held = _shared_rows(source, units)
        rows, spoken = rows + shared, spoken | held
        if not rows and (tail := _tail(source, units)) is not None:
            rows.append(("workstream", tail))
        if paused:
            units, rows = _unit_states(source, ended, needs, paused=True), [(i, _parked(s)) for i, s in rows]
            count = detail["running_count"]
            finishing = f"{count} Card{' is' if count == 1 else 's are'} still finishing." if count else None
            rows.insert(0, ("pause", _state("park", "Paused by you", finishing)))
        elif paused is None:
            rows.append(("pause", _state("unknown", "Can’t tell if this is paused")))
    asked = {i["id"] for i in source.items}
    served: list[dict[str, Any]] = [{"id": rid, "item_id": rid if rid in asked else None, "state": s, "filters": [m for m in TALLIED if m == s["mark"]]} for rid, s in rows]
    placed: dict[str, dict[str, Any]] = {key: {"state": s, "group": s["mark"] if s["mark"] in ("done", "closed") else "current",
                    "filters": [m for m in TALLIED if m == s["mark"] and key not in spoken]} for key, s in units.items()}
    top = _summary([s for _, s in rows] + [s for key, s in units.items() if key not in spoken]) if rows or units else \
        _state("unknown", "Can’t tell what it is doing", "Its records are incomplete.")
    under = [f for r in (*served, *placed.values()) for f in r["filters"]]
    return {"units": {u["key"]: placed[leads[u["key"]]] for u in detail["units"]}, "tally": {m: under.count(m) for m in TALLIED}, "sidebar": {
        "state": top, "header_mark": top["mark"], "merged_count": sum(1 for s in ended.values() if s is not None and s["mark"] == "done"),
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
