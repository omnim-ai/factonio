"""What the store of a recorded Retry decision shows after each check of the production drain, as one JSON report.

``python3 -B -m tests.retry_continuation_probe --case restart|lost-reply|overlap|pause|rerun|moved|drift|incomplete|idle`` builds one Unit at
its Retry limit in disposable stores and a local Git checkout (`tests._retry_world`), starts from an already committed
decision and observes only what the reopened stores and refs hold. No live service, owner action or worker-guard change;
exit 0 is a completed observation, a legitimate refusal included; a racing process that fails or never ends is an error. ``--expect-build`` instead asserts (exit 1) that the
observations hold exactly one ready Build that continues the reviewed delivery. Never discovered as a test.

``input.expected`` is what the fixture recorded (the owner's direction and, apart from it, the rationale; the assessment; the
open findings; the promise digest of its `spec.md`) and each new Card's ``content`` is what its reopened body holds of the
same facts, so the two can be compared. All of it is synthetic. Each observation's ``delivery`` puts the reviewed identity, the
one the admission last observed and the one Git holds now side by side.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
from functools import partial
from typing import Any, Callable, Optional
from unittest import mock

from tests import _retry_world as world
from tests._env import isolated_hermes_home
from tests._retry_world import BRANCH, REPO, WS, RetryWorld, drain_in_new_process, observations, race, retry_world, rows, trail
from tests.test_retry_continuation import enroll_many, idle_work
from factonio.foundation.retry_decision import INSTRUCTED_CHOICES  # the imports above put src/ on the path
from factonio.verification.retry_assessment import decision_effect, promise_digest
from factonio.verification.retry_wake_notice import FIRST_ACTION

CASES = ("restart", "lost-reply", "overlap", "pause", "rerun", "moved", "drift", "incomplete", "idle")
CHOICES = ("complete_fix", "different_approach", "spec_conflict", "verification_problem")
_HEADER = re.compile(r"^- ([A-Z][A-Za-z -]+): (.*)$", re.MULTILINE)
_SHOWN = ("Workstream", "Unit", "Retry decision", "Amendment", "Amendment for decision", "Retry continuation", "Seed branch",
          "Target base branch", "Default branch")


def _content(body: str) -> dict[str, Any]:
    """The decision-bound facts of a Card's body, read from the text alone."""
    parts = dict(re.findall(r"^## ([^\n]+)\n(.*?)(?=^## |\Z)", body, re.DOTALL | re.MULTILINE))
    header, ledger = body.split("\n## ", 1)[0], parts.get("Findings Ledger", "")
    owner = parts.get("Owner Direction") or parts.get("Owner Decision") or ""
    evidence = re.findall(r"^#### `([^`]+)`\n(.*?)(?=^#### |\Z)", ledger, re.DOTALL | re.MULTILINE)
    return {
        "binding_direction": "\n".join(line[2:] for line in owner.splitlines() if line.startswith(">")) or None,
        "owner_section": owner.strip() or None, "rationale_anywhere": world.WHY in body,
        "fix_inventory": parts.get("Fix Inventory", "").strip() or None,
        "mandatory_findings": re.findall(r"`([^`]+)`", "".join(re.findall(r"^- Mandatory findings:(.*)$", header, re.MULTILINE))),
        "correction_report_owed": "Correction Report" in parts,
        "finding_evidence": {fid: text.strip().splitlines() for fid, text in evidence},
        "promise_digest": next(iter(re.findall(r"^- Promise digest: `([0-9a-f]{64})`$", header, re.MULTILINE)), None)}


def _expected(w: RetryWorld, reviewed: bool) -> dict[str, Any]:
    """The same facts as the fixture recorded them, before anything started."""
    from factonio.config.config import spec_file_path

    spec = spec_file_path(WS)
    text = spec.read_text(encoding="utf-8") if spec.exists() else None
    return {"owner_rationale": world.WHY, "binding_direction": world.ORDER if reviewed else None,
            "assessment": w.outcome(), "open_findings": w.findings, "specification": text,
            "promise_digest": None if text is None or w.choice != "different_approach" or w.mode == "quick" else promise_digest(text)}


def _card(w: RetryWorld, card_id: str) -> dict[str, Any]:
    row = rows("SELECT title, body, status, session_id FROM tasks WHERE id = ?", card_id)[0]
    header = dict(_HEADER.findall(row["body"].split("\n## ", 1)[0]))
    brief = re.search(r"\n## (?:Unit|Brief)\n(.*?)(?=\n## )", row["body"], re.DOTALL)
    return {"card_id": card_id, "phase": re.findall(r"\[(\w+)\]", row["title"])[0], "status": row["status"],
            "header": {k: header[k] for k in _SHOWN if k in header}, "implicit_unit": "Unit" not in header,
            "sections": re.findall(r"^## (.+)$", row["body"], re.MULTILINE), "brief": brief.group(1).strip() if brief else None,
            "content": _content(row["body"]),
            "runs": rows("SELECT id, status, started_at, ended_at FROM task_runs WHERE task_id = ?", card_id),
            "routed_to_driver": row["session_id"] == world.SESSION,
            "subscriptions": [r["platform"] for r in rows("SELECT platform FROM kanban_notify_subs WHERE task_id = ?", card_id)]}


class Observer:
    """The reopened stores and refs against what they held before the decision was committed."""

    def __init__(self, w: RetryWorld) -> None:
        self.w, self.cards, self.tips, self.seen = w, w.cards(), w.branches(), list[dict[str, Any]]()
        self.charged, self.requests = w.charged(), list[dict[str, Any]]()

    def look(self, event: str) -> None:
        new = sorted(self.w.cards() - self.cards)
        found = [_card(self.w, c) for c in new if c != "t_hold"]
        outcomes = [{"recorded_at": o["ts"], "why": o["why"], "result": o["result"], **o["evidence"]}
                    for o in observations(self.w.decision_id)]
        self.seen.append({
            "event": event, "state": outcomes[-1]["disposition"] if outcomes else "recorded only", "outcomes": outcomes,
            "schedule": self.w.schedule(), "new_cards": found, "new_builds": sum(c["phase"] == "build" for c in found),
            "retries_charged": self.w.charged() - self.charged,
            "new_branches": {k: v for k, v in self.w.branches().items() if k not in self.tips},
            "reviewed_branch": self.w.branches().get(BRANCH), "delivery": self.delivery(), "requests_by_hand": [*self.requests]})

    def delivery(self) -> dict[str, Any]:
        row = trail("SELECT pins_json, admitted_json FROM retry_continuations WHERE decision_id = ?", self.w.decision_id)[0]
        pins, tips = json.loads(row["pins_json"]), self.w.branches()
        return {"reviewed": {"target": pins.get("target"), "round": pins.get("round")},
                "last_observed": None if row["admitted_json"] is None else json.loads(row["admitted_json"]),
                "now": {"branch": BRANCH, "head_sha": tips.get(BRANCH), "base_branch": self.w.base if self.w.base in tips else None}}

    def ask(self, event: str, request: Callable[[], Any]) -> None:
        """One request by hand, and what it was told."""
        try:
            self.requests.append({"request": event, "outcome": "accepted", "card_id": request()["task_id"]})
        except ValueError as exc:
            self.requests.append({"request": event, "outcome": "refused", "reason": str(exc)})
        self.look(event)

    def drain(self, event: str, *, crash_after: str = "", due: bool = True) -> None:
        if due:
            self.w.make_due()
        drain_in_new_process(crash_after)
        self.look(event)


LOST = {"build": "a process created the Card and died before it could record it",
        "amendment": "a process created the Card and died before it could record it",
        "handoff": "a process recorded the handoff, which needs no Card, and died before anyone heard of it"}


def _drift(w: RetryWorld) -> None:
    """One check of the production drain whose reviewed branch gets a commit right after the last matching observation, while the
    Card is still uncommitted."""
    from factonio.orchestrator import retry_continuation, retry_pins

    real = retry_pins.record_admission

    def observed(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        w.advance("a = 9\n")
    with mock.patch.object(retry_pins, "record_admission", observed):
        retry_continuation.drain(None)


def observe(case: str, *, unit: Optional[str], mode: str, choice: str, driver: str) -> dict[str, Any]:
    with retry_world(unit=unit, mode=mode, choice=choice, driver=driver) as w:
        watch, reviewed = Observer(w), choice in INSTRUCTED_CHOICES  # the reason of those is apart from the instructions
        expected = _expected(w, reviewed)
        with w.unreadable_spec() if case == "incomplete" else contextlib.nullcontext():
            w.commit(reviewed=reviewed and case != "incomplete")  # terms are never reviewed on what cannot be read
        watch.look("the decision is committed; its response, notice and driver are lost")
        if case == "pause":
            pause_id = w.pause()
            watch.drain("checked in a new process while the Workstream is paused")
            watch.drain("checked again while paused")
            w.resume(pause_id)
        elif case == "rerun":
            w.rerun()
        elif case == "moved":
            w.advance("a = 9\n")
        elif case == "lost-reply":
            action = FIRST_ACTION[decision_effect(mode, choice)]
            watch.drain(LOST[action], crash_after=action)
        elif case == "overlap":
            race(drain_in_new_process, drain_in_new_process, by_hand=[partial(w.by_hand, idempotency_key="manual-key")])
            watch.look("one manual request and two processes raced")
        elif case == "drift":
            _drift(w)
            watch.look("the branch moved after the last observation and before the Card was committed")
        elif case == "incomplete":
            watch.ask("requested by hand once the Specification could be read again", partial(w.by_hand, idempotency_key="manual-key"))
        watch.drain("checked in a new process")
        if case == "incomplete":
            watch.ask("requested by hand again", partial(w.by_hand, idempotency_key="manual-key"))
        watch.drain("checked again in another process")
        pins = json.loads(trail("SELECT pins_json FROM retry_continuations")[0]["pins_json"])
        return {"case": case, "input": {
            "repository": REPO, "workstream": WS, "unit": unit, "mode": mode, "choice": choice, "driver": driver,
            "decision_id": w.decision_id, "assessment": pins["assessment"], "assessed_build": pins["build"],
            "reviewed_target": pins["target"], "proof_gaps": pins["gaps"], "expected": expected}, "observations": watch.seen}


def observe_idle() -> dict[str, Any]:
    out = []
    with isolated_hermes_home(stores=True):
        for size in (3, 600):
            enroll_many(size, settled=True)
            out.append({"settled_decisions": len(trail("SELECT decision_id FROM retry_continuations")),
                        "work_of_one_tick": idle_work()})
    return {"case": "idle", "input": {}, "observations": out}


def one_reviewed_build(report: dict[str, Any]) -> bool:
    """Do the last observations hold exactly one ready Build, stamped with the decision, on the reviewed commit?"""
    head = report["input"]["reviewed_target"]["head_sha"]
    last = report["observations"][-1]
    return len(last["new_cards"]) == last["new_builds"] == last["retries_charged"] == 1 \
        and list(last["new_branches"].values()) == [head] and last["state"] == "queued" \
        and last["new_cards"][0]["status"] == "ready" \
        and last["new_cards"][0]["header"].get("Retry decision") == f"`{report['input']['decision_id']}`" \
        and last["new_cards"][0]["header"]["Retry continuation"].endswith(f"`{BRANCH}@{head}`")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, required=True)
    parser.add_argument("--unit", choices=("named", "implicit"), default="named")
    parser.add_argument("--mode", choices=("feature", "quick"), default="feature")
    parser.add_argument("--choice", choices=CHOICES, default="complete_fix")
    parser.add_argument("--driver", choices=("none", "local", "tui", "ambiguous"), default="local")
    parser.add_argument("--expect-build", action="store_true")
    args = parser.parse_args(argv)
    if args.case == "idle":
        if args.expect_build:
            parser.error("--expect-build needs a case with a decision")
        report = observe_idle()
    else:
        report = observe(args.case, unit="u1" if args.unit == "named" else None, mode=args.mode, choice=args.choice,
                         driver=args.driver)
    print(json.dumps(report, indent=2))
    if args.expect_build and not one_reviewed_build(report):
        print("no single Build continues the reviewed delivery", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
