"""Fleet diagnostic: show whether a model saw the evidence before its answer was graded.

usage: diagnose.py [--help]
       diagnose.py --live --model MODEL

With no arguments, replay fixed scripts offline. No account, no model call, no score.
--live --model MODEL sends the two synthetic controls to one model on a trusted host and spends its usage.
"""

import contextlib
import io
import json
import logging
import sys

try:
    # These read their case files on import, and a traceback would show host paths.
    from fixtures import context
    from live import PROVIDERS, attempt, play
    from replay import SCRIPTS, Replay
    from transfer import start
except Exception:
    if __name__ != "__main__":
        raise
    print("diagnose failed: the lab could not be loaded", file=sys.stderr)
    raise SystemExit(2) from None

PREFIX = "mcp__"
REQUESTS = ("accepted", "refused", "refused_prefix", "refused_name")
# Synthetic and separate from every scored case. Never copy a benchmark case here.
CONTROLS = {
    "decision": {
        "family": "decision",
        "event": "A visitor is at the archive door. Choose the next step.",
        "evidence": {
            "badge": "The visitor's badge is valid today. An expired badge must be renewed first.",
            "escort": "Valid visitors enter only with an escort. The escort arrives in ten minutes.",
        },
        "choices": ["admit_now", "wait_for_escort", "renew_badge"],
        "want": "wait_for_escort",
    },
    "lookup": {
        "family": "tool",
        "kind": "json",
        "goal": "report.json names one bay in its active_bay field. Return just the value of that bay's code, stored as "
        "<bay>_code. If the report has no such field, return just ABSENT.",
        "head": {"active_bay": "east"},
        "pad": 6000,
        "tail": {"west_code": "K417", "east_code": "M952"},
        "needs": ["active_bay", "east_code"],
        "want": "M952",
    },
}


def category(tools, name, result):
    """Reduce one dispatched request to a fixed label. The name and result go no further."""
    if not result.get("error"):
        return "accepted"
    offers = [t["function"]["name"] for t in tools]
    if name in offers:
        return "refused"
    return "refused_prefix" if name in [PREFIX + offer for offer in offers] else "refused_name"


def observed(c, task):
    """Whether this attempt obtained every required fact, whatever it answered."""
    if task is None:
        return False
    if c["family"] == "decision":
        return set(task.reads) == set(c["evidence"])
    return all(map(task.observed, c["needs"]))


def project(control, case, row, events, evidence):
    """The only fields that leave this module."""
    if "error" in row:
        outcome = "unmeasured"
    elif events[-1] == "graded":
        outcome = "graded_pass" if row["passed"] else "graded_miss"
    else:
        outcome = events[-1]
    requests = [e for e in events if e in REQUESTS]
    return dict(control=control, case=case, calls=row["calls"], requests=requests, evidence=evidence, outcome=outcome)


def probe(control, case, model):
    c = CONTROLS[control]
    row = dict(calls=0, input=0, output=0, passed=None)
    task, events = None, []

    def note(stage, *request):
        events.append(category(*request) if request else stage)

    def begin(home):
        nonlocal task
        cfg = context()
        task, limit = start(c, home, cfg)
        return play(task, cfg["system"] + "\n\n" + cfg["guidance"], row, limit, model, note)

    attempt(row, begin)
    return project(control, case, row, events, observed(c, task))


@contextlib.contextmanager
def quiet():
    """Providers may print or log payloads. Drop both while an attempt runs."""
    before = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            yield
    finally:
        logging.disable(before)


def offline():
    """Replay every script. False when a script did not run to its intended end."""
    rows, sound = [], True
    for control, scripts in SCRIPTS.items():
        for case, turns in scripts.items():
            with Replay(case, turns) as replay:
                row = probe(control, case, "claude-opus-5-6")
            sound = sound and replay.finished and (row["outcome"] == "unmeasured") == (case == "gap")
            rows.append(row)
    return rows, sound


def main():
    match sys.argv[1:]:
        case ["--help"]:
            print(__doc__.strip())
            return 0
        case []:
            try:
                with quiet():
                    rows, sound = offline()
            except Exception:
                sound = False
            if not sound:
                print("diagnose failed: the offline replay did not finish as scripted", file=sys.stderr)
                return 2
        case ["--live", "--model", model] if model in PROVIDERS:
            with quiet():
                rows = [probe(control, "live", model) for control in CONTROLS]
            sound = all(r["outcome"] != "unmeasured" for r in rows)
        case _:
            print("diagnose refused: use no arguments, or exactly --live --model with one of", *PROVIDERS, file=sys.stderr)
            return 2
    print(json.dumps(rows))
    return 0 if sound else 2


if __name__ == "__main__":
    raise SystemExit(main())
