"""What the store of a recorded Retry decision shows after each check of the production drain, as one JSON report.

``python3 -B -m tests.retry_continuation_probe --case restart|lost-reply|overlap|pause|rerun|moved|idle`` builds one Unit at
its Retry limit in disposable stores and a local Git checkout (`tests._retry_world`), starts from an already committed
decision and observes only what the reopened stores and refs hold. No live service, owner action or worker-guard change;
exit 0 is a completed observation, a legitimate refusal included. ``--expect-build`` instead asserts (exit 1) that the
observations hold exactly one ready Build that continues the reviewed delivery. Never discovered as a test.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
from functools import partial
from typing import Any, Optional

from tests import _retry_world as world
from tests._env import isolated_hermes_home
from tests._retry_world import BRANCH, REPO, WS, RetryWorld, drain_in_new_process, observations, retry_world, rows, trail
from tests.test_retry_continuation import enroll_many, idle_work, together

CASES = ("restart", "lost-reply", "overlap", "pause", "rerun", "moved", "idle")
CHOICES = ("complete_fix", "different_approach", "spec_conflict", "verification_problem")
_HEADER = re.compile(r"^- ([A-Z][A-Za-z -]+): (.*)$", re.MULTILINE)
_SHOWN = ("Workstream", "Unit", "Retry decision", "Amendment", "Amendment for decision", "Retry continuation", "Seed branch",
          "Target base branch", "Default branch")


def _card(w: RetryWorld, card_id: str) -> dict[str, Any]:
    row = rows("SELECT title, body, status, session_id FROM tasks WHERE id = ?", card_id)[0]
    header = dict(_HEADER.findall(row["body"].split("\n## ", 1)[0]))
    brief = re.search(r"\n## (?:Unit|Brief)\n(.*?)(?=\n## )", row["body"], re.DOTALL)
    return {"card_id": card_id, "phase": re.findall(r"\[(\w+)\]", row["title"])[0], "status": row["status"],
            "header": {k: header[k] for k in _SHOWN if k in header}, "implicit_unit": "Unit" not in header,
            "sections": re.findall(r"^## (.+)$", row["body"], re.MULTILINE), "brief": brief.group(1).strip() if brief else None,
            "runs": rows("SELECT id, status, started_at, ended_at FROM task_runs WHERE task_id = ?", card_id),
            "routed_to_driver": row["session_id"] == world.SESSION,
            "subscriptions": [r["platform"] for r in rows("SELECT platform FROM kanban_notify_subs WHERE task_id = ?", card_id)]}


class Observer:
    """The reopened stores and refs against what they held before the decision was committed."""

    def __init__(self, w: RetryWorld) -> None:
        self.w, self.cards, self.tips, self.seen = w, w.cards(), w.branches(), list[dict[str, Any]]()
        self.charged = w.charged()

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
            "reviewed_branch": self.w.branches().get(BRANCH)})

    def drain(self, event: str, *, crash_after: str = "", due: bool = True) -> None:
        if due:
            self.w.make_due()
        drain_in_new_process(crash_after)
        self.look(event)


def _overlap(w: RetryWorld, choice: str) -> None:
    from factonio.orchestrator import spawn_build_card
    from factonio.orchestrator.retry_limit import spawn_amendment

    start = threading.Barrier(3)
    manual = partial(spawn_build_card, REPO, WS, "By hand", "Fix", unit=w.unit, idempotency_key="manual-key") \
        if choice == "complete_fix" or w.mode == "quick" else partial(
            spawn_amendment, REPO, WS, w.unit, "approach" if choice == "different_approach" else choice, "By hand")
    threads = [threading.Thread(target=together, args=(start, s)) for s in (manual, drain_in_new_process, drain_in_new_process)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)


def observe(case: str, *, unit: Optional[str], mode: str, choice: str, driver: str) -> dict[str, Any]:
    with retry_world(unit=unit, mode=mode, choice=choice, driver=driver) as w:
        watch = Observer(w)
        w.commit()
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
            watch.drain("a process created the Card and died before it could record it", crash_after="card")
        elif case == "overlap":
            _overlap(w, choice)
            watch.look("one manual request and two processes raced")
        watch.drain("checked in a new process")
        watch.drain("checked again in another process")
        pins = json.loads(trail("SELECT pins_json FROM retry_continuations")[0]["pins_json"])
        return {"case": case, "input": {
            "repository": REPO, "workstream": WS, "unit": unit, "mode": mode, "choice": choice, "driver": driver,
            "decision_id": w.decision_id, "assessment": pins["assessment"], "assessed_build": pins["build"],
            "reviewed_target": pins["target"], "proof_gaps": pins["gaps"]}, "observations": watch.seen}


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
