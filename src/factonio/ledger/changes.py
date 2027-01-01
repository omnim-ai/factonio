"""Join attempts to the receipts of their changes, including receipts in another stream."""

from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping

from . import Event, LedgerUnavailable, attempts
from .builds import Attempt, UnitBuilds, builds
from .landings import Delivery as Delivery, landing_rows
from .plans import governing_plan, plan_in_force, unit_promise
from .publications import publication_rows

Row = dict[str, Any]
SEEN = "change_seen"  # what the forge said about a Change when somebody asked whether the work is done
CHANGE_EVENTS = ("request.accepted", "attempt.started", "attempt.reported", "action.requested", "decision.asked", "decision.made")


def reported_changes(streams: Iterable[list[Event]]) -> list[Attempt]:
    """All claims count for safety, even a report subsequently corrected by the worker."""
    found = []
    for events in streams:
        delivered = {a.start.id: a for group in builds(events).values() for a in group.attempts}
        for e in events:
            if e.type != "attempt.reported":
                continue
            attempt = delivered.get(e.cause or "")
            number, branch = e.data.get("change_id"), e.data["branch"]
            if (not attempt or e.actor != "worker" or attempt.start.data["unit"] != e.data["unit"]
                    or not isinstance(attempt.start.data.get("repo"), str) or not attempt.start.data["repo"]
                    or number is not None and (type(number) is not int or number <= 0)
                    or branch is not None and (not isinstance(branch, str) or not branch.strip())
                    or not e.data.get("duplicate_of") and (not e.data["head"] or not (number or branch))):
                raise LedgerUnavailable("A Build did not record an identifiable change and head.")
            if number or branch:
                found.append(Attempt(attempt.start, attempt.delivery, e))
    return sorted(found, key=lambda a: a.start.seq)


def _of_card(attempt: Attempt, branch: Any) -> bool:
    """Hermes names a worktree's branch after the Card. The part before it is the project, which need not be the Repository's slug."""
    return isinstance(branch, str) and branch.rpartition("/")[2].startswith(f"{attempt.card_id}-")


def _made_on(attempt: Attempt, branch: str) -> bool:
    """A worker that opened a pull request reports no branch, and one that was cut off reports nothing. Its worktree is known."""
    d = attempt.start.data
    return _of_card(attempt, branch) or branch in (d.get("worktree_branch"), d.get("head_branch"), d.get("seed_branch"))


def _in_scope(attempt: Attempt, scope: set[str]) -> bool:
    d = attempt.start.data
    return not scope or not scope.isdisjoint({d["repo"].lower(), d["slug"].lower()})


def _recorded_for(streams: Iterable[list[Event]], scope: set[str], change: int | str) -> tuple[set[str], set[str]]:
    """Who published or landed ``change``, and the branches it went by."""
    owners: set[str] = set()
    branches = {change} if isinstance(change, str) else set()
    for row in [*publication_rows(streams, complete=True), *landing_rows(streams, complete=True)]:
        ev = row["evidence"]
        if scope and scope.isdisjoint({str(row["repo_slug"]).lower(), str(ev.get("repo")).lower()}):
            continue
        if not row["evidence_readable"]:
            # No narrower target is safe: check this publisher for every Change in the repo.
            if not row["workstream"]:
                raise LedgerUnavailable("Cannot read the change's ownership record.")
            owners.add(row["workstream"])
            continue
        branch = ev.get("branch") or ev.get("head_branch")
        if ev.get("change_id") == change or branch == change:
            owners.add(row["workstream"])
            if branch:
                branches.add(branch)
    return owners, branches


def builders(histories: Mapping[str, list[Event]], scope: set[str], change: int | str) -> dict[tuple[str, str | None], None]:
    """The Units whose work is in ``change``, oldest first: their newest finished Build says so and the plan in force still has them.
    A Build that found its work covered elsewhere put nothing in."""
    _, branches = _recorded_for(histories.values(), scope, change)
    newest = {(a.start.stream, a.start.data["unit"]): a.report.data for a in reported_changes(histories.values())
              if a.report and not a.report.data.get("duplicate_of") and _in_scope(a, scope)}
    plans = {stream: plan_in_force(histories[stream]).unit_ids for stream, _ in newest}
    return {(stream, unit): None for (stream, unit), said in newest.items()
            if (said.get("change_id") == change or said["branch"] in branches) and (unit is None or not plans[stream] or unit in plans[stream])}


def claimants(histories: Mapping[str, list[Event]], scope: set[str], change: int | str) -> set[str]:
    """Check every owner, including a branch-only report linked through a numbered receipt."""
    streams = histories.values()
    owners, branches = _recorded_for(streams, scope, change)
    reported = [a for a in reported_changes(streams) if a.report and (a.report.data.get("change_id") == change or a.report.data["branch"] in branches)]
    made = [a for events in streams for group in builds(events).values() for a in group.attempts if any(_made_on(a, b) for b in branches)]
    owners.update(a.start.stream for a in [*reported, *made] if _in_scope(a, scope))
    return set(filter(None, owners))


def _names_card(row: Row, attempt: Attempt) -> bool:
    if row["workstream"] not in (None, "", attempt.start.stream):
        return False
    if row["card_id"]:
        return row["card_id"] == attempt.card_id
    # A CLI landing can name the delivered Card only in its managed source ref.
    ev = row["evidence"]
    return (row["workstream"] == attempt.start.stream and ev.get("is_cross_repository") is False
            and str(ev.get("head_repository")).lower() == attempt.start.data["repo"].lower()
            and _of_card(attempt, ev.get("head_branch")))


def _numbers(attempt: Attempt, publications: list[Row]) -> set[int]:
    start = attempt.start.data
    names = {start["repo"].lower(), start["slug"].lower()}
    report = attempt.report.data if attempt.report else None
    numbers = set()
    if report and report["head"]:
        if report.get("change_id") is not None:
            if type(report["change_id"]) is not int:
                raise LedgerUnavailable("Cannot identify the Build's change number.")
            numbers.add(report["change_id"])
        else:
            numbers.update(p["evidence"].get("change_id") for p in publications
                           if type(p["evidence"].get("change_id")) is int
                           and p["workstream"] in (None, "", attempt.start.stream)
                           and str(p["evidence"].get("repo")).lower() in names
                           and p["evidence"].get("branch") == report["branch"]
                           and p["evidence"].get("head_sha") == report["head"])
    return numbers


def _receipt(attempt: Attempt, landings: list[Row], publications: list[Row]) -> Row | None:
    start = attempt.start.data
    names = {start["repo"].lower(), start["slug"].lower()}
    report = attempt.report.data if attempt.report else None
    numbers = _numbers(attempt, publications)
    for row in landings:
        ev = row["evidence"]
        repo = ev.get("repo", row["repo_slug"])
        if str(repo).lower() not in names and not (repo is None and row["workstream"] == attempt.start.stream):
            continue
        change = ev.get("change_id")
        if report is None:
            matches = _names_card(row, attempt)
        elif isinstance(change, str):
            matches = (not report.get("change_id") and change == report["branch"] and bool(report["head"])
                       and ev.get("head_sha") == report["head"])
        else:
            matches = type(change) is int and change > 0 and change in numbers
        if matches:
            return row
    return None


def _landed(group: UnitBuilds, landings: list[Row], publications: list[Row], still_promised: Callable[[str | None], bool]) -> Row | None:
    """The landing that delivers a Unit. A newer Build that is not known to be covered by it leaves the Unit open."""
    newest = 0
    for attempt in reversed(group.attempts):
        report = attempt.report
        if report and not report.data["head"]:
            continue  # an earlier change already did it
        if not still_promised(attempt.start.data["version"]):
            return None
        row = _receipt(attempt, landings, publications)
        if row or report:
            return row if row and row["seq"] > newest else None
        newest = max(newest, attempt.start.seq)
    return None


def landed_units(events: list[Event], landings: list[Row], publications: list[Row]) -> Delivery:
    """The landing of each started Unit, or None. For a Unit of the plan in force it counts as long as that plan promises it the same.
    Other work has landed or not, and never stands in for one of them."""
    plan = governing_plan(events)
    waiting = (bool(plan.request and not plan.direct and not plan.adoption)
               or any(not end for _, end in attempts(events, "build_card")))
    submitted = {e.data["version"]: e for e in events if e.type == "plan.submitted"}

    def landed(unit: str | None, group: UnitBuilds) -> Row | None:
        promise = unit_promise(plan.submission, unit)
        return _landed(group, landings, publications,
                       lambda version: unit not in plan.unit_ids or unit_promise(submitted.get(version or ""), unit) == promise)

    return Delivery({unit: landed(unit, group) for unit, group in builds(events).items()}, plan.unit_ids, waiting)


def standing_closes(events: list[Event], rows: Iterable[Row]) -> list[Row]:
    """The closes among ``rows`` that still hold for this Workstream. Somebody can reopen a pull request on the forge: a later look
    at it, or a later review of it, says so."""
    return [row for row in rows if row["evidence"].get("change_closed") is True and not reopened(
        events, {str(name).lower() for name in (row["evidence"].get("repo"), row["repo_slug"])}, row["evidence"].get("change_id"), row["seq"])]


def reopened(events: list[Event], repos: set[str], change: Any, since: int) -> bool:
    open_again = False
    for e in events:
        if e.seq <= since:
            continue
        if e.type == "round.opened" and e.data["repo"].lower() in repos and e.data["pr_number"] == change:
            open_again = True
        elif e.type == "observation.recorded" and e.data["kind"] == SEEN and (e.data["repo"] in repos and e.data["change_id"] == change):
            open_again = e.data["state"] == "open"
    return open_again


def _handed_over(events: list[Event], landed: list[Row], closed: list[Row], published: list[Row]) -> dict[str, Row]:
    """Each Change a Build handed over, by key. A landing is final. A close holds until somebody is seen to have reopened it, and
    without either the last look at the forge says how it is."""
    closed = standing_closes(events, closed)
    seen = {(e.data.get("repo"), e.data.get("change_id")): e for e in events if e.type == "observation.recorded" and e.data["kind"] == SEEN}
    changes: dict[str, Row] = {}
    for attempt in reported_changes([events]):
        assert attempt.report
        data = attempt.report.data
        if data.get("duplicate_of") and not data["head"]:
            continue
        repo = attempt.start.data["repo"].lower()
        change = data.get("change_id") or data["branch"]
        key = f"pr:{repo}#{change}" if isinstance(change, int) else f"local:{change}"
        state = ("merged" if _receipt(attempt, landed, published) else
                 "closed" if (receipt := _receipt(attempt, closed, published)) and receipt["seq"] > attempt.report.seq else None)
        names = {key: change}
        if not isinstance(change, int):
            names.update({f"pr:{repo}#{number}": number for number in sorted(_numbers(attempt, published))})
        for name, number in names.items():
            look = seen.get((repo, number))
            looked = look.data.get("state", "open") if look and look.seq > attempt.report.seq and not reopened(
                events, {repo}, number, look.seq) else "open"
            changes[name] = dict(key=name, change_id=number, state=state or looked, receipt=state == "merged")
    return changes


def deliveries(histories: Mapping[str, list[Event]], names: Iterable[str]) -> dict[str, Delivery]:
    landed = landing_rows(histories.values(), complete=True)
    published = publication_rows(histories.values(), complete=True)
    from .closures import closure_rows
    closed = [r for r in closure_rows(histories.values()) if r["evidence"].get("change_closed") is True]
    result: dict[str, Delivery] = {}
    for name in names:
        events = histories.get(name, [])
        delivery = landed_units(events, landed, published)
        pending = (f"unit:{request.data.get('unit') or 'Build awaiting confirmation'}"
                   for request, end in attempts(events, "build_card") if not end)
        changes: dict[str, Row] = {key: dict(key=key, change_id=None, state="unknown") for key in pending}
        changes.update(_handed_over(events, landed, closed, published))
        duplicates = []
        for unit, group in builds(events).items():
            last = group.attempts[-1]
            for attempt in group.attempts:
                duplicate = attempt.report and attempt.report.data.get("duplicate_of")
                if not duplicate and (attempt != last or attempt.report or _receipt(attempt, landed, published)):
                    continue
                key = f"card:{attempt.card_id}"
                row = dict(key=key, change_id=None, state="unknown")
                if not attempt.report:
                    row["unreported"] = attempt.card_id  # whether its worker still exists is the board's to say
                if duplicate and unit is None and not attempt.start.data["mandatory"]:
                    duplicates.append(row)
                else:
                    changes[key] = row
        ordered = sorted(changes.values(), key=lambda row: not row["key"].startswith("pr:"))
        result[name] = Delivery(delivery.units, delivery.required, delivery.waiting, tuple(ordered), tuple(duplicates))
    return result
