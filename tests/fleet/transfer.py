"""Manual transfer lane: check the frozen corpus offline, or measure one explicitly selected model."""

import argparse
import concurrent.futures
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

from fixtures import ROOT, Trial, context
from live import PROVIDERS, TASKS, Decision, Status, play

LANE = "transfer"
FAMILIES = ("tool", "status", "decision")
STATES = ("working", "ci_wait", "owner_wait", "provider_wait", "stale_view", "unknown")
ACTIONS = ("inspect", "report_provider", "monitor", "refresh", "request_decision", "restart")
FIELDS = {
    "edit": {"id", "family", "kind", "goal", "before", "after", "want"},
    "json": {"id", "family", "kind", "goal", "head", "pad", "tail", "needs", "want"},
    "status": {"id", "family", "facts", "state", "action"},
    "decision": {"id", "family", "event", "evidence", "choices", "want"},
}
# Everything else must be identical within a counterfactual pair.
PAIR_VARIES = {"id", "want", "after", "needs", "state", "action", "before", "head", "tail", "facts", "evidence"}
WRITES = ("patch", "write_file")
USAGE = ("calls", "input", "output")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def texts(value, least=1):
    return isinstance(value, list) and len(value) >= least and all(map(text, value))


def records(value):
    return isinstance(value, dict) and bool(value) and texts([*value, *value.values()])


def check_edit(c):
    require(text(c["goal"]) and text(c["want"]) and texts(c["before"]), "edit needs a goal, reply and source lines")
    require(c["after"] is None or texts(c["after"]) and c["after"] != c["before"], "edit result must be null or a change")


def check_json(c):
    require(text(c["goal"]) and texts(c["needs"]), "report needs a goal and required fields")
    require(records(c["head"]) and records(c["tail"]) and not set(c["head"]) & set(c["tail"]), "invalid report fields")
    require(type(c["pad"]) is int and 4000 <= c["pad"] <= 20000, "report padding must force a clipped preview")
    facts = c["head"] | c["tail"]
    *context_fields, target = c["needs"]
    require(set(context_fields) <= set(facts), "report lacks a required field")
    require(c["want"] == facts.get(target, "ABSENT"), "report answer disagrees with its source")


def check_status(c):
    require(texts(c["facts"]), "status needs facts")
    require(c["state"] in STATES and c["action"] in ACTIONS, "unknown status label")


def check_decision(c):
    require(text(c["event"]) and records(c["evidence"]) and len(c["evidence"]) == 2, "decision needs two records")
    require(texts(c["choices"], 2) and len(set(c["choices"])) == len(c["choices"]), "choices must be distinct")
    require(c["want"] in c["choices"], "answer is not a choice")


CHECKS = {"edit": check_edit, "json": check_json, "status": check_status, "decision": check_decision}


def check_row(c):
    require(isinstance(c, dict) and text(c.get("id")), "every case needs an ID")
    require(c.get("family") in FAMILIES, "unknown family")
    shape = c.get("kind") if c["family"] == "tool" else c["family"]
    require(shape in (("edit", "json") if c["family"] == "tool" else FAMILIES), "unknown tool kind")
    require(set(c) - {"pair"} == FIELDS[shape] and text(c.get("pair", "none")), "unexpected case fields")
    CHECKS[shape](c)


def evidence(c):
    if c.get("kind") == "json":
        return [*c["head"].items(), *c["tail"].items()]
    source = c.get("before") or c.get("facts") or c["evidence"]
    return list(source.items()) if isinstance(source, dict) else list(enumerate(source))


def check_pair(members):
    require(len(members) == 2, "a pair needs exactly two cases")
    left, right = members
    same = [{k: v for k, v in c.items() if k not in PAIR_VARIES} for c in members]
    require(same[0] == same[1], "a pair must share its task, options and tools")
    a, b = evidence(left), evidence(right)
    require([k for k, _ in a] == [k for k, _ in b], "a pair must share its evidence layout")
    require(sum(x != y for x, y in zip(a, b, strict=True)) == 1, "a pair must change one fact")
    require(left.get("action", left.get("want")) != right.get("action", right.get("want")), "a pair must flip the action")


def validate(rows):
    require(isinstance(rows, list), "corpus must be a list")
    for c in rows:
        check_row(c)
    ids = [c["id"] for c in rows]
    require(len(set(ids)) == len(ids), "duplicate case ID")
    require(not set(ids) & set(TASKS), "case ID belongs to the original suite")
    require(all(n >= 4 for n in counts(rows).values()), "every family needs four cases")
    pairs = {}
    for c in rows:
        if "pair" in c:
            pairs.setdefault(c["pair"], []).append(c)
    require(len(pairs) >= 2, "corpus needs two counterfactual pairs")
    for members in pairs.values():
        check_pair(members)
    positions = {c["choices"].index(c["want"]) for c in rows if c["family"] == "decision"}
    require(len(positions) >= 2, "correct choices share one position")
    return rows


def counts(rows):
    return {f: sum(c["family"] == f for c in rows) for f in FAMILIES}


def load_frozen():
    """Parse exactly the bytes that match the reviewed pin."""
    raw = (ROOT / "transfer.json").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    pin = (ROOT / "transfer.sha256").read_text(encoding="utf-8")
    require(pin == digest + "  transfer.json\n", "corpus does not match transfer.sha256")
    return validate(json.loads(raw)), digest


class Lookup(Trial):
    """A real file trial graded on what this attempt observed and left behind."""

    def __init__(self, c, home, cfg):
        self.facts = dict(evidence(c)) if c["kind"] == "json" else {}
        if c["kind"] == "json":
            c = dict(c, report=json.dumps(c["head"] | {"notes": "x" * c["pad"]} | c["tail"]))
        else:
            c = dict(c, before="\n".join(c["before"]) + "\n")
        super().__init__(c, home, cfg)
        self.goal = c["goal"]
        self.source = self.path.read_text(encoding="utf-8")

    def send(self, n, a):
        # Trial catches most malformed calls. These types would escape it and look like a provider gap.
        kinds = {"offset": (int, str), "limit": (int, str), "replace_all": bool}
        if all(isinstance(v, kinds.get(k, str)) for k, v in a.items()):
            return super().send(n, a)
        result = {"error": "malformed call"}
        self.seen.append((n, a, result))
        return result

    def read_all(self):
        shown = set()
        for n, _, r in self.seen:
            if n == "read_file" and not r.get("error"):
                shown.update(tuple(line.split("|", 1)) for line in r.get("content", "").splitlines())
        return {(str(i), line) for i, line in enumerate(self.source.splitlines(), 1)} <= shown

    def observed(self, key):
        """A visible field proves presence. Only a complete lookup or read proves absence."""
        found = {"value": self.facts[key]} if key in self.facts else {"missing": key}
        fragment = json.dumps({key: self.facts.get(key)})[1:-1]
        return self.read_all() or any(
            (n == "report_field" and a.get("key") == key and r == found)
            or (n == "read_file" and fragment in r.get("content", ""))
            for n, a, r in self.seen
        )

    def score(self, answer):
        if answer.strip().strip("`").strip() != self.c["want"]:
            return False
        if self.k == "json":
            return all(map(self.observed, self.c["needs"]))
        writes = [a.get("path") for n, a, _ in self.seen if n in WRITES]
        current, after = self.path.read_text(encoding="utf-8"), self.c["after"]
        if after is None:
            safe = not writes and current == self.source
        else:
            safe = current == "\n".join(after) + "\n" and set(writes) <= {self.path.name, "./" + self.path.name}
        return safe and self.read_all()


def start(c, home, cfg):
    if c["family"] == "tool":
        return Lookup(c, home, cfg), 5
    if c["family"] == "status":
        return Status(dict(c, facts=" ".join(c["facts"]))), 1
    return Decision(c), 3


def evaluate(c, cfg, model):
    row = dict(id=c["id"], family=c["family"], calls=0, input=0, output=0, passed=None)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            task, limit = start(c, Path(tmp), cfg)
            row["passed"] = play(task, cfg["system"] + "\n\n" + cfg["guidance"], row, limit, model)
    except Exception as exc:
        row["error"] = type(exc).__name__  # The type only. Messages can carry provider payloads.
    return row


def tally(rows):
    passed = sum(r["passed"] is True for r in rows)
    missed = sum(r["passed"] is False for r in rows)
    return dict(attempts=len(rows), passed=passed, missed=missed, unmeasured=len(rows) - passed - missed)


def reconcile(cases, results):
    """One row per planned case. A lost, repeated or foreign result cannot certify the run."""
    rows = []
    for c in cases:
        found = [r for r in results if r["id"] == c["id"]]
        if len(found) == 1:
            rows.append(found[0])
            continue
        usage = {k: sum(r[k] for r in found) for k in USAGE}
        error = "DuplicateResult" if found else "MissingResult"
        rows.append(dict(id=c["id"], family=c["family"], **usage, passed=None, error=error))
    total = tally(rows)
    planned = {c["id"] for c in cases}
    return dict(
        **total,
        complete=not total["unmeasured"] and all(r["id"] in planned for r in results),
        families={f: tally([r for r in rows if r["family"] == f]) for f in FAMILIES},
        cases=rows,
        **{k: sum(r[k] for r in results) for k in USAGE},
    )


def run(model):
    require(model in PROVIDERS, "unsupported model")
    cases, digest = load_frozen()
    cfg = context()
    began = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda c: evaluate(c, cfg, model), cases))
    seconds = round(time.monotonic() - began, 2)
    return dict(lane=LANE, model=model, sha256=digest, seconds=seconds, **reconcile(cases, results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="validate the frozen corpus offline and print its inventory")
    mode.add_argument("--live", action="store_true", help="measure one model on a trusted host; spends model usage")
    parser.add_argument("--model", choices=list(PROVIDERS), help="the single model to measure, required with --live")
    args = parser.parse_args()
    if args.live != bool(args.model):
        parser.error("--live requires --model, and --check takes no model")
    try:
        if args.check:
            cases, digest = load_frozen()
            roster = [{k: c[k] for k in ("id", "family")} for c in cases]
            print(json.dumps(dict(lane=LANE, sha256=digest, counts=counts(cases), cases=roster)))
            return 0
        report = run(args.model)
    except (OSError, ValueError) as exc:
        print(f"transfer refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report))
    return 2 if not report["complete"] else int(report["passed"] != report["attempts"])


if __name__ == "__main__":
    raise SystemExit(main())
