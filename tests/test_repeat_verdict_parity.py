"""The public Build tool must recognize a rejected repair regardless of Verdict encoding."""

from __future__ import annotations

import json
import re
import unittest

from tests._env import isolated_hermes_home
from tests._repeat_fixtures import BLOCKER, CONTROLS, FIXED, LINKED, repeat_facts
from tests.test_findings_ledger import REPO, WS, _bodies, _register, _seed, card, run
from tests.test_orchestrator_unit_guards import _tools


class TestRepeatVerdictParity(unittest.TestCase):
    def test_build_after_reported_repair(self):
        request = {"repo": REPO, "workstream": WS, "unit": "u1", "title": "Retry", "body": "Repair"}
        source, latest = "t_v1", "t_v2"
        for case, outcomes, expected in (
            ("explicit rejects", (), "wait"),
            ("source outcome", (source,), "wait"),
            ("latest outcome", (latest,), "wait"),
            ("both outcomes", (source, latest), "wait"),
            ("behavior", (source, latest), "wait"),
            ("source explicit pass", (source,), "build"),
            ("latest explicit inconclusive", (latest,), "build"),
            ("older explicit pass", (latest,), "build"),
            ("no rejection", (latest,), "build"),
            ("cancelled source", (source,), "build"),
            ("unfinished", (latest,), "unfinished"),
            ("superseded", (latest,), "build"),
            ("panel superseded in code only", (latest,), "build"),
            ("split panel", (latest,), "wait"),
        ):
            with self.subTest(case=case), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                edits = {"superseded": CONTROLS["a newer pass governs"], "split panel": LINKED["a split panel"],
                         "panel superseded in code only": CONTROLS["a newer pass governs"]}
                lane = "behavior" if case == "behavior" else "code"
                cards, meta = repeat_facts(*edits.get(case, ()), lane=lane)
                if case == "panel superseded in code only":
                    # Behavior still uses the original panel; its sibling Code rejection no longer governs Code.
                    panel = "- Verification panel: `vp_abc` (rigor=`high`, vendor=`v`, model=`m`)\n"
                    for cid, kind in ((latest, "code"), ("t_behavior", "behavior")):
                        cards[cid] = {**card(cid, kind, 3, header=panel), "parents": ("t_b2",)}
                    meta["t_behavior"] = {"verdict": "pass", "head_sha": meta[latest]["head_sha"], "findings": []}
                runs = {cid: [run(**data)] for cid, data in meta.items()}
                explicit = {"source explicit pass": "pass", "latest explicit inconclusive": "inconclusive"}
                for cid in outcomes:
                    data = {**meta[cid], "verdict": explicit.get(case)}
                    outcome = "completed" if case == "no rejection" else "changes_requested"
                    runs[cid] = [{**run(**data), "outcome": outcome}]
                if case == "older explicit pass":
                    runs[latest].insert(0, run(**{**meta[latest], "verdict": "pass"}))
                if case == "unfinished":
                    cards[latest]["status"] = "running"
                if case == "cancelled source":
                    cards[source]["status"] = "cancelled"
                _seed(list(cards.values()), runs)
                spawn = _tools()["factonio_spawn_build"]["handler"]
                result = json.loads(spawn(request.copy()))
                if expected == "build":
                    self.assertIs(result["ok"], True, result)
                    self.assertEqual(set(_bodies()) - set(cards), {result["task_id"]})
                elif expected == "unfinished":
                    self.assertIs(result["ok"], False, result)
                    self.assertIn("still unfinished: t_v2", result["error"])
                    self.assertEqual(set(_bodies()), set(cards))
                else:
                    self.assertIs(result["ok"], False, "expected a repeated-blocker pause, got a Build")
                    self.assertIn("same blocking findings open (t_v1#1)", result["error"])
                    wait = result["retry_limit"]
                    self.assertEqual((wait["awaiting"], wait["retries_used"], wait["max_retries"]), ("assessment", 1, 3))
                    again = json.loads(spawn(request.copy()))
                    self.assertIs(again["ok"], False, again)
                    self.assertEqual(again["retry_limit"], wait)
                    bodies = _bodies()
                    self.assertEqual(set(bodies) - set(cards), {wait["assessment_task_id"]})
                    self.assertIn("- Repeated blockers: `t_v1#1`", bodies[wait["assessment_task_id"]])

    def test_a_new_blocker_beside_the_old_one_never_decides_whether_the_old_one_repeated(self):
        """One rejection reports a new blocker at another location. Only the old one's status, by ID, decides."""
        old, new = "t_v1#1", "t_v2#1"
        still_open = [{"id": old, "status": "open", "evidence": "re-ran"}]
        for case, issue, prior, stamp, ids in (
            ("described alike, old one open", BLOCKER["issue"], still_open, "Repeated blockers", {old}),
            ("reworded, old one open", "totals drop the last row", still_open, "Repeated blockers", {old}),
            ("described alike, old one fixed", BLOCKER["issue"], FIXED, "Mandatory findings", {new}),
        ):
            with self.subTest(case=case), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                cards, meta = repeat_facts()
                meta["t_v2"].update(findings=[{**BLOCKER, "location": "b.py:9", "issue": issue}], prior_findings=prior)
                _seed(list(cards.values()), {cid: [run(**data)] for cid, data in meta.items()})
                result = json.loads(_tools()["factonio_spawn_build"]["handler"](
                    {"repo": REPO, "workstream": WS, "unit": "u1", "title": "Retry", "body": "Repair"}))
                self.assertIs(result["ok"], prior is FIXED, result)
                if prior is FIXED:
                    card_id = result["task_id"]
                else:
                    wait = result["retry_limit"]
                    self.assertEqual((wait["awaiting"], wait["retries_used"], wait["max_retries"]), ("assessment", 1, 3))
                    card_id = wait["assessment_task_id"]
                bodies = _bodies()
                self.assertEqual(set(bodies) - set(cards), {card_id})
                stamps = [line for line in bodies[card_id].splitlines() if line.startswith(f"- {stamp}: ")]
                self.assertEqual([set(re.findall(r"`([^`]+)`", line)) for line in stamps], [ids])
