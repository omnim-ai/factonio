"""One Workstream's reviews and their specialist attempts, in admission order. No board, clock or Trail reads."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from ..foundation.validators import is_full_sha
from ..foundation.vocabulary import VERIFY_PHASES, parse_iso
from ..ledger import PREVIOUS, Event, LedgerUnavailable, New, outstanding
from .panel import classify_phase_from_card
from ..ledger.builds import UnitBuilds, builds
from ..ledger.plans import PlanRecord, governing_plan, plan_in_force, same_promise
from .panel import panel_roster, summarize_panel, valid_mechanical_checks_receipt


@dataclass(frozen=True)
class Check:
    card: str
    lane: str
    entry: int | None
    vendor: str | None
    model: str | None
    report: Event | None
    late: bool

    @property
    def verdict(self) -> str | None:
        return self.report.data["verdict"] if self.report else None

    def vote(self, opened: Event) -> dict[str, Any]:
        data = self.report.data if self.report else {}
        facts = opened.data
        target = dict(repo=facts["repo"], head_sha=facts["head"])
        number = facts["pr_number"]
        return dict(task_id=self.card, phase=f"verify-{self.lane}", workstream=opened.stream, unit=facts["unit"],
                    pr=dict(target, number=number) if number else None,
                    local_target=None if number else dict(target, branch=facts["branch"], base_branch=facts["base"]),
                    title=f"{self.lane.title()} Check", created_at=parse_iso(opened.at).timestamp(), seq=opened.seq,
                    status="done" if self.report else "pending", verdict=self.verdict, vendor=self.vendor, model=self.model,
                    findings=data.get("findings", []), disclosed_limits=data.get("disclosed_limits", []))


@dataclass(frozen=True)
class Round:
    opened: Event
    checks: tuple[Check, ...]
    current: bool
    newest: bool
    panel: dict[str, Any] | None
    roster: dict[str, Any]
    specialists: tuple[Check, ...]

    @property
    def controlling(self) -> tuple[Check, ...]:
        ids = {r["card_id"] for r in self.roster["reviewers"]}
        return tuple(c for c in self.specialists if c.card in ids)

    @property
    def row(self) -> dict[str, Any]:
        """The review identity shared with specialist and publication records."""
        event = self.opened
        return dict(id=event.data["round_id"], decision=event.type, workstream=event.stream, evidence=event.data,
                    card_id=event.data["parent"], repo_slug=event.data["slug"], actor=event.actor,
                    ts=event.at, is_superseded=not self.newest, seq=event.seq)

    @property
    def complete(self) -> bool:
        return all(c.report for c in self.checks)

    @property
    def checks_passed(self) -> bool:
        """The recorded result, independent of whether this round still governs."""
        return self.panel["merge_allowed"] is True if self.panel else all(c.verdict == "pass" for c in self.checks)

    @property
    def passed(self) -> bool:
        return self.current and self.newest and self.checks_passed


def _same_terms(plan: PlanRecord, versions: dict[str, Event], data: dict[str, Any]) -> bool:
    """Whether the plan in force still promises the reviewed Unit what it promised when the review started."""
    version, unit = data["version"], data["unit"]
    if version is None:
        return plan.direct and plan.origin is not None and plan.origin.id == data["request"]
    old, now = versions.get(version), plan.submission if plan.adoption else None
    if not old or not now:
        return False
    if unit is None:
        if any(len(s.data["units"]) != 1 for s in (old, now)):
            return False
        unit = old.data["units"][0]["id"]
    return any(u["id"] == unit for u in now.data["units"]) and same_promise(old, now, unit)


def _roster(data: dict[str, Any]) -> list[tuple[str, str, int | None, str | None, str | None]]:
    panel = data.get("panel_id")
    if panel:
        if data["rigor"] != "high" or panel_roster(data).problem:
            raise LedgerUnavailable("The review panel is incomplete.")
    elif data["rigor"] != "standard" or data.get("panel_lanes"):
        raise LedgerUnavailable("The review does not identify its panel.")
    result = _members(data)
    lanes = [r[1] for r in result]
    if panel:
        if set(data["vendors"]) != {r[3] for r in result if r[1] == "code" and r[3]}:
            raise LedgerUnavailable("The panel does not match the required vendors.")
    elif data["blackbox_mode"] == "mechanical_only":
        if (lanes != ["code"] or data.get("blackbox_card_id") is not None or data.get("behavior_card_id") is not None
                or not valid_mechanical_checks_receipt(data.get("mechanical_checks_receipt"))):
            raise LedgerUnavailable("The Mechanical Checks do not replace the Behavior Check.")
    elif lanes != ["code", "behavior"]:
        raise LedgerUnavailable("The review is missing a check.")
    return result


def _members(data: dict[str, Any]) -> list[tuple[str, str, int | None, str | None, str | None]]:
    panel = data.get("panel_id")
    result = []
    for i, member in enumerate(data["panel_lanes"] if panel else [data]):
        for lane in ("code", "behavior"):
            if card := member[f"verify_{lane}_task_id"]:
                model = member[f"{lane}_model"]
                vendor = member["vendor"] if panel else data["lane_vendors"][lane]
                result.append((card, lane, i if panel else None, vendor, model.get("model")))
    return result


def _delivered(events: Sequence[Event], whole: bool) -> tuple[dict[str | None, list[Event]], dict[str, Event]]:
    actions = {e.cause: e for e in events if e.type == "action.requested" and e.data["kind"] == "review_cards"}
    ends = {e.cause: e.data["outcome"] for e in events if e.type == "action.settled"}
    reports: dict[str, Event] = {}
    grouped: dict[str | None, list[Event]] = {}
    for e in events:
        if e.type == "check.reported":
            card = e.data["card_id"]
            if card in reports or e.actor != "worker":
                raise LedgerUnavailable("Contradictory review handoffs.")
            reports[card] = e
        elif e.type == "round.opened":
            action = actions.get(e.id)
            delivery = ends.get(action.id) if action else None
            if delivery == "refused" or delivery is None and not whole:
                continue
            if delivery != "done" or e.actor not in ("orchestrator", "system"):
                raise LedgerUnavailable("Cannot confirm delivery of the review Cards.")
            if e.data.get("blackbox_mode") == "mechanical_only" and (not action or not mechanical_matches(e, action)):
                raise LedgerUnavailable("The Mechanical Checks do not match the delivered review.")
            unit, change = e.data["unit"], e.data["pr_number"]
            if unit is not None and (not isinstance(unit, str) or not unit.strip()):
                raise LedgerUnavailable("Cannot confirm the Unit of the review.")
            if change is not None and (type(change) is not int or change <= 0):
                raise LedgerUnavailable("Cannot confirm the Change of the review.")
            grouped.setdefault(unit, []).append(e)
    return grouped, reports


def replacements(events: Sequence[Event], *, whole: bool = True) -> list[dict[str, Any]]:
    """Only a delivered replacement takes over its lane and spends its Unit's Retry."""
    ends = {e.cause: e.data["outcome"] for e in events if e.type == "action.settled"}
    rows = []
    for e in events:
        if e.type != "action.requested" or e.data["kind"] != "specialist_card":
            continue
        if ends.get(e.id) == "refused" or e.id not in ends and not whole:
            continue
        if ends.get(e.id) != "done":
            raise LedgerUnavailable("Wait for the dispatcher to confirm the specialist attempt.")
        rows.append(dict(id=e.id, seq=e.seq, cause=e.cause, workstream=e.stream, ts=e.at, actor=e.data["origin"],
                         why=e.data["why"], card_id=e.data["cards"][0], evidence=e.data["attempt"],
                         result="admitted", is_superseded=False))
    return rows


def _specialists(data: dict[str, Any]) -> dict[str, Any]:
    from ..config.config.specialists import parse_roster
    roster = parse_roster(data.get("specialists"))
    if roster is None:
        raise LedgerUnavailable("The specialist roster is incomplete.")
    return roster


def specialist_errors(lane: str, head: str, meta: dict[str, Any]) -> list[str]:
    findings = meta.get("findings")
    verdict = meta.get("verdict")
    fields = dict(verdict=verdict in ("pass", "reject", "inconclusive"),
                  reviewer_id=meta.get("reviewer_id") == lane.removeprefix("specialist:"),
                  head_sha=str(meta.get("head_sha")).lower() == head.lower(),
                  reason=isinstance(meta.get("reason"), str) and bool(meta["reason"].strip()),
                  findings=isinstance(findings, list) and all(isinstance(s, str) and s.strip() for s in findings)
                  and (verdict != "reject" or bool(findings)))
    return [k for k, valid in fields.items() if not valid]


def reviews(events: Sequence[Event], *, whole: bool = True) -> dict[str | None, tuple[Round, ...]]:
    """The last delivered round of each Unit governs, even if unfinished. A delivery in doubt stops all use.
    Not ``whole``: a round or an attempt whose start is not confirmed yet is left out, for a read that decides nothing about this
    Workstream."""
    from .rounds import effective_roster
    grouped, reports = _delivered(events, whole)
    reruns: dict[Any, list[dict[str, Any]]] = {}
    for replacement in replacements(events, whole=whole):
        reruns.setdefault(replacement["cause"], []).append(replacement)
    plan = plan_in_force(events)
    versions = {e.data["version"]: e for e in events if e.type == "plan.submitted"}
    starts = {unit: group.attempts for unit, group in builds(events).items()}
    result: dict[str | None, tuple[Round, ...]] = {}
    seen: set[str] = set()
    for unit, rounds in grouped.items():
        history = []
        for opened in rounds:
            data = opened.data
            members = _roster(data)
            row = dict(id=data["round_id"], workstream=opened.stream, card_id=data["parent"], evidence=data,
                       actor=opened.actor, ts=opened.at)
            mine = reruns.pop(opened.id, [])
            roster = effective_roster(row, _specialists(data), mine, repo=data["repo"])
            if roster["attempts_error"] or any(r["attempts_error"] for r in roster["reviewers"]):
                raise LedgerUnavailable("Cannot confirm the specialist attempts.")
            ordered = {r["card_id"]: r["seq"] for r in mine}
            lanes = [m[1] for m in members]
            for reviewer in roster["reviewers"]:
                lane = f"specialist:{reviewer['id']}"
                lanes.append(lane)
                model = reviewer["model"]
                members.extend((a["card_id"], lane, None, model.get("provider"), model.get("model"))
                               for a in reviewer["attempts"] if a["card_id"])
            if (data["lanes"] != lanes or not is_full_sha(data["head"]) or not is_full_sha(data["head_sha"])
                    or data["head_sha"].lower() != data["head"].lower()):
                raise LedgerUnavailable("The review's lanes or commit cannot be confirmed.")
            checks: list[Check] = []
            specialists: list[Check] = []
            for card, lane, entry, vendor, model_id in members:
                report = reports.pop(card, None)
                specialist = lane.startswith("specialist:")
                if card in seen or report and (report.cause != opened.id or report.seq <= ordered.get(card, opened.seq) or
                        any(report.data[k] != v for k, v in dict(lane=lane, entry=entry, vendor=vendor, model=model_id).items())
                        or report.data["verdict"] not in ("pass", "reject", "inconclusive")
                        or specialist and specialist_errors(lane, data["head"], report.data)):
                    raise LedgerUnavailable("The review and its handoff disagree.")
                seen.add(card)
                late = bool(report and any(opened.seq < a.start.seq < report.seq for a in starts.get(unit, ())))
                (specialists if specialist else checks).append(Check(card, lane, entry, vendor, model_id, report, late))
            panel = summarize_panel(data["panel_id"], [c.vote(opened) for c in checks], roster=panel_roster(data)) if data.get("panel_id") else None
            history.append(Round(opened, tuple(checks), _same_terms(plan, versions, data), opened is rounds[-1], panel,
                                 roster, tuple(specialists)))
        result[unit] = tuple(history)
    if reports or reruns:
        raise LedgerUnavailable("A review handoff or replacement has no matching round.")
    return result


def assigned_check(events: Sequence[Event], card: str) -> tuple[Round, Check] | None:
    """The same assignment for handoff, completion notices and telemetry."""
    return next(((r, c) for history in reviews(events).values() for r in history
                 for c in (*r.checks, *r.specialists) if c.card == card), None)


def check_inputs(history: dict[str | None, tuple[Round, ...]], groups: dict[str | None, UnitBuilds],
                 tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join checks by admission id, not by mutable links or the time a worker finished."""
    checks: dict[str, dict[str, Any]] = {}
    for unit, rounds in history.items():
        attempts = {a.start.id: (n, a.card_id) for n, a in enumerate(groups.get(unit, UnitBuilds()).attempts, 1)}
        for review in rounds:
            opened = review.opened
            data = opened.data
            number, parent = attempts.get(data["attempt"], (0, None))
            roles = {r["card_id"]: r["role"] for r in review.roster["reviewers"]}
            # A failed start has a roster entry but no Card. Only the controlling attempt can answer it.
            passed_cards = {c.card for c in review.specialists if c.verdict == "pass"}
            passed = review.passed and all(r["card_id"] in passed_cards for r in review.roster["reviewers"] if r["role"] == "required")
            for c in (*review.checks, *review.controlling):
                role = roles.get(c.card)
                checks[c.card] = dict(id=c.card, workstream=opened.stream, unit=unit, repo=data["repo"], lane=c.lane, role=role,
                    title=f"{c.lane.title()} Check", body="", phase="verify-specialist" if role else f"verify-{c.lane}",
                    created_at=parse_iso(opened.at).timestamp(), seq=opened.seq, attempt_number=number,
                    build_card_id=parent, check_report=c.report, verdict=c.verdict, late=c.late,
                    newest=review.newest, passed=passed, head_sha=data["head"], base_branch=data["base"],
                    branch=data.get("branch"), pr_number=data["pr_number"], panel_id=None if role else data.get("panel_id"),
                    prior=data["prior"].get(c.lane), status="done" if c.report else "running" if review.newest else "cancelled")
    assigned = {c.card for rounds in history.values() for r in rounds for c in r.specialists}
    other = [t for t in tasks if t["id"] not in checks and t["id"] not in assigned
             and classify_phase_from_card(t) not in (*VERIFY_PHASES, "verify-specialist")]
    return sorted([*other, *checks.values()], key=lambda t: (t.get("created_at") or 0, t.get("seq") or 0))


def admit(events: list[Event], data: dict[str, Any], *, board: str, cards: list[str], automatic: bool) -> list[New]:
    if any(e.data["kind"] == "review_cards" for e in outstanding(events)):
        raise LedgerUnavailable("Wait for the dispatcher to confirm the previous review.")
    plan = governing_plan(events)
    version = plan.submission.data["version"] if plan.submission and plan.adoption else None
    if not plan.origin or not (version or plan.direct) or version != data["version"]:
        raise ValueError("The plan changed before review. Run Verify again.")
    unit = data["unit"]
    attempts = builds(events).get(unit, UnitBuilds()).attempts
    parent = data["parent"]
    attempt = next((a for a in reversed(attempts) if a.card_id == parent or not parent and a.report
                    and a.report.data["head"] == data["head"]), None)
    if parent and not attempt:
        raise ValueError("The named Build does not belong to this Unit.")
    if not is_full_sha(data["head"]) or not data.get("review_key"):
        raise ValueError("A review requires the exact commit.")
    roster = _roster(data)
    reviewers = _specialists(data)["reviewers"]
    assigned = [r[0] for r in roster] + [r["card_id"] for r in reviewers if r["card_id"]]
    if len(set(cards)) != len(cards) or sorted(assigned) != sorted(cards):
        raise ValueError("The review Cards do not match the roster.")
    facts = dict(data, request=plan.origin.id, attempt=attempt.start.id if attempt else None,
                 lanes=[r[1] for r in roster] + [f"specialist:{r['id']}" for r in reviewers])
    delivery = dict(kind="review_cards", board=board, cards=cards, unit=unit)
    if data["blackbox_mode"] == "mechanical_only":
        delivery["target"] = mechanical_target(plan.origin.stream, data)
    return [New("round.opened", "system" if automatic else "orchestrator", facts),
            New("action.requested", "system", delivery, cause=PREVIOUS)]


def matches_target(opened: Event, report: dict[str, Any]) -> bool:
    """Only compare the target fields actually carried by the report. Booleans are not Change numbers."""
    data = opened.data
    target = {k: data.get(k) for k in ("repo", "pr_number", "branch", "unit", "target_mode", "round_id", "base")}
    target.update(change_id=data.get("pr_number"), workstream=opened.stream, base_branch=data.get("base"), repo_slug=data.get("slug"))
    for key, expected in target.items():
        value = report.get(key, expected)
        if type(value) is not type(expected) or value != expected:
            return False
    for key in ("head", "head_sha"):
        if key in report and (not is_full_sha(report[key]) or report[key].lower() != data["head"].lower()):
            return False
    return True


def mechanical_target(stream: str, data: dict[str, Any]) -> dict[str, Any]:
    """The target delivered for the Code Check when no Behavior Card is dispatched."""
    return dict(workstream=stream, repo=data["repo"], target_mode=data["target_mode"], pr_number=data["pr_number"],
                head=data["head"], branch=data["branch"], base_branch=data["base_branch"], base=data["base"])


def mechanical_matches(opened: Event, action: Event) -> bool:
    data = opened.data
    try:
        _roster(data)
        card = data["verify_code_task_id"]
        number = data["pr_number"]
        return (data["blackbox_mode"] == "mechanical_only" and matches_target(opened, data["mechanical_checks_receipt"])
                and card in action.data["cards"] and action.data["unit"] == data["unit"]
                and (number is None or type(number) is int and number > 0)
                and action.data["target"] == mechanical_target(opened.stream, data)
                and type(action.data["target"]["pr_number"]) is type(number)
                and data.get("workstream", opened.stream) == opened.stream
                and is_full_sha(data["head_sha"]) and data["head_sha"].lower() == data["head"].lower())
    except (KeyError, TypeError, ValueError, AttributeError, LedgerUnavailable):
        return False


def handoff(round_: Round, check: Check, facts: dict[str, Any], *, closed: bool, original_mark: str | None = None) -> list[New]:
    if check.lane.startswith("specialist:"):
        if errors := specialist_errors(check.lane, round_.opened.data["head"], facts):
            raise ValueError("Missing or invalid specialist fields: " + ", ".join(errors))
    data = dict(facts, card_id=check.card, lane=check.lane, entry=check.entry, vendor=check.vendor, model=check.model)
    from ..ledger.events import same_handoff
    if check.report and same_handoff(check.report.data, data, original_mark):
        return []
    if closed or check.report:
        raise ValueError("This check already ended. Its verdict cannot be changed. Check the recorded verdict before requesting another review.")
    if original_mark:
        data["handoff_mark"] = original_mark
    return [New("check.reported", "worker", data, cause=round_.opened.id)]
