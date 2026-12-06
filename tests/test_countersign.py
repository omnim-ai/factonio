"""Owner countersign of a rejected / inconclusive verification round (`trail.countersign`)."""

from __future__ import annotations

import json
import sys
import unittest
from typing import Any

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_trail import _no_worker_env, _tools, _trail_api

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))


_HEAD = "a" * 40
_CS_EVIDENCE = {"repo": "acme/sample", "forge": "github", "change_id": 7, "head_sha": _HEAD, "base_branch": "main",
                "verify_card_ids": ["t_vb", "t_va"], "panel_id": None,
                "verdicts": {"t_va": "reject", "t_vb": "inconclusive"}, "panel_consensus": None, "live_state": "open"}


class TestCountersignCore(unittest.TestCase):
    """`trail.countersign`: strict evidence builder, pure coverage predicate, read-only finder, reserved name."""

    def _countersign(self, *, actor: str = "cli", supersedes_id: Any = None, result: str = "countersigned",
                     **evidence: Any) -> dict[str, Any]:
        from factonio import trail
        from factonio.trail import countersign as cs

        ev = cs.build_countersign_evidence(**{**_CS_EVIDENCE, **evidence})
        return trail.log_decision(cs.COUNTERSIGN_DECISION, workstream="ws-1", repo_slug="acme-sample",
                                  phase="merge", card_id=ev["verify_card_ids"][0] if ev["verify_card_ids"] else "",
                                  actor=actor, why="owner accepts the risk", evidence=ev, result=result,
                                  supersedes_id=supersedes_id)

    def test_build_evidence_is_strict_and_canonical(self):
        from factonio import trail
        from factonio.trail import countersign as cs

        ev = cs.build_countersign_evidence(**{**_CS_EVIDENCE, "head_sha": "A" * 40})
        self.assertEqual(ev, {"schema_version": 1, "repo": "acme/sample", "forge": "github", "change_id": 7,
                              "head_sha": _HEAD, "base_branch": "main", "verify_card_ids": ["t_va", "t_vb"],
                              "panel_id": None, "verdicts": {"t_va": "reject", "t_vb": "inconclusive"},
                              "panel_consensus": None, "live_state": "open"})
        panel = cs.build_countersign_evidence(**{**_CS_EVIDENCE, "verify_card_ids": [], "verdicts": {},
                                                    "panel_id": "vp_abc", "panel_consensus": "reject",
                                                    "live_state": None, "base_branch": None})
        self.assertEqual((panel["verify_card_ids"], panel["panel_id"], panel["panel_consensus"]), ([], "vp_abc", "reject"))
        local = cs.build_countersign_evidence(**{**_CS_EVIDENCE, "forge": "local", "change_id": "feat/x"})
        self.assertEqual(local["change_id"], "feat/x")
        self.assertEqual(cs.COUNTERSIGN_ACTORS, ("cli", "human"))
        self.assertIn(cs.COUNTERSIGN_DECISION, trail.RESERVED_SYSTEM_DECISIONS)
        bad = [
            {"repo": "sample"}, {"repo": "/srv/acme/sample"}, {"repo": "acme/holdout"}, {"repo": None},
            {"forge": "bitbucket"}, {"forge": None},
            {"change_id": 0}, {"change_id": True}, {"change_id": "feat/x"}, {"change_id": 7.0},
            {"forge": "local", "change_id": "HEAD"}, {"forge": "local", "change_id": 7},
            {"head_sha": "a" * 12}, {"head_sha": f" {_HEAD}"}, {"head_sha": None}, {"head_sha": float("nan")},
            {"base_branch": "-x"}, {"base_branch": " main"}, {"base_branch": ""},
            {"verify_card_ids": "t_va"}, {"verify_card_ids": ["t_va", "t_va"], "verdicts": {"t_va": "reject"}},
            {"verify_card_ids": ["t va"], "verdicts": {"t va": "reject"}},
            {"verify_card_ids": ["holdout_x"], "verdicts": {"holdout_x": "reject"}},
            {"verify_card_ids": ["t\x00"], "verdicts": {"t\x00": "reject"}},
            {"verify_card_ids": [7], "verdicts": {7: "reject"}},
            {"verify_card_ids": [f"t_{i}" for i in range(21)], "verdicts": {f"t_{i}": "reject" for i in range(21)}},
            {"verify_card_ids": [], "verdicts": {}},
            {"verdicts": {"t_va": "reject"}}, {"verdicts": {"t_va": "reject", "t_vb": "pass"}}, {"verdicts": None},
            {"panel_consensus": "reject"}, {"panel_id": "vp_abc"}, {"panel_id": "vp_abc", "panel_consensus": "pass"},
            {"panel_id": "", "panel_consensus": "reject"}, {"panel_id": "/srv/x", "panel_consensus": "reject"},
            {"live_state": "closed"}, {"live_state": ""},
        ]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(ValueError):
                cs.build_countersign_evidence(**{**_CS_EVIDENCE, **change})
        for why in ("x" * 4000, " ok "):
            self.assertEqual(cs.validate_countersign_why(why), why)
        for why in ("", "   ", None, 5, "a\x00b", "x" * 4001):
            with self.subTest(why=why), self.assertRaises(ValueError):
                cs.validate_countersign_why(why)

    def test_covers_only_an_active_owner_row_pinned_to_the_exact_failing_set(self):
        from factonio.trail import countersign as cs

        ev = cs.build_countersign_evidence(**_CS_EVIDENCE)
        row = {"decision": "countersign_rejection", "result": "countersigned", "is_superseded": False, "actor": "cli",
               "evidence": ev}
        target = {"repo": "Acme/Sample", "change_id": 7, "head_sha": "A" * 40, "failing_card_ids": ["t_va", "t_vb"],
                  "panel_id": None}
        self.assertTrue(cs.countersign_covers(row, **target))
        self.assertTrue(cs.countersign_covers({**row, "actor": "human"}, **target))
        self.assertTrue(cs.countersign_covers(row, **{**target, "failing_card_ids": ("t_va",)}))
        for change in ({"decision": "countersign"}, {"result": "revoked"}, {"is_superseded": True},
                       {"is_superseded": None}, {"actor": "worker"}, {"actor": "orchestrator"}, {"evidence": None},
                       {"evidence": {**ev, "schema_version": 2}}, {"evidence": {**ev, "verify_card_ids": "t_va t_vb"}},
                       {"evidence": {**ev, "head_sha": "a" * 12}}):
            with self.subTest(row=change):
                self.assertFalse(cs.countersign_covers({**row, **change}, **target))
        for change in ({"repo": "acme/other"}, {"repo": "acme-sample"}, {"repo": None}, {"change_id": 8},
                       {"change_id": "7"}, {"change_id": True}, {"head_sha": "b" * 40}, {"head_sha": "a" * 12},
                       {"failing_card_ids": ["t_va", "t_vc"]}, {"failing_card_ids": []}, {"failing_card_ids": "t_va"},
                       {"failing_card_ids": [None]}, {"panel_id": "vp_abc"}, {"panel_id": ""}):
            with self.subTest(target=change):
                self.assertFalse(cs.countersign_covers(row, **{**target, **change}))
        panel_ev = cs.build_countersign_evidence(**{**_CS_EVIDENCE, "panel_id": "vp_abc", "panel_consensus": "reject"})
        panel_row = {**row, "evidence": panel_ev}
        self.assertTrue(cs.countersign_covers(panel_row, **{**target, "failing_card_ids": [], "panel_id": "vp_abc"}))
        self.assertFalse(cs.countersign_covers(panel_row, **{**target, "failing_card_ids": [], "panel_id": "vp_new"}))
        self.assertFalse(cs.countersign_covers(row, **{**target, "failing_card_ids": [], "panel_id": "vp_abc"}))
        local = {**row, "evidence": cs.build_countersign_evidence(**{**_CS_EVIDENCE, "forge": "local",
                                                                         "change_id": "feat/x"})}
        self.assertTrue(cs.countersign_covers(local, **{**target, "change_id": "feat/x"}))
        self.assertFalse(cs.countersign_covers(local, **{**target, "change_id": "feat/y"}))

    def test_covers_identically_before_and_after_public_governing_projection(self):
        from factonio import trail
        from factonio.metrics.workstream_summary import public_governing_row
        from factonio.trail import countersign as cs

        target = {"repo": "acme/sample", "change_id": 7, "head_sha": _HEAD, "failing_card_ids": ["t_va", "t_vb"],
                  "panel_id": None}
        with isolated_hermes_home():
            stored = self._countersign()
            found = cs.find_countersigns("acme/sample", 7)
            governing = trail.governing_decisions_from_trail(["ws-1"])["ws-1"]
            assert found is not None and governing is not None
            raw = next(r for r in governing if r["id"] == stored["id"])
            self.assertEqual([r["id"] for r in found], [stored["id"]])
            public = public_governing_row(raw)
            self.assertNotIn("schema_version", public["evidence"])
            for row in (found[0], raw, public):
                with self.subTest(row=row is public):
                    self.assertTrue(cs.countersign_covers(row, **target))
                    self.assertFalse(cs.countersign_covers(row, **{**target, "head_sha": "b" * 40}))
            for version in (2, 0, None, True, "1", 1.0):
                with self.subTest(schema_version=version):
                    for row in (raw, public):
                        bad = {**row, "evidence": {**row["evidence"], "schema_version": version}}
                        self.assertFalse(cs.countersign_covers(bad, **target))

    def test_find_is_read_only_target_filtered_and_fails_closed(self):
        from factonio import trail
        from factonio.trail import countersign as cs

        with isolated_hermes_home() as home:
            db = trail.trail_db_path()
            self.assertEqual(cs.find_countersigns("acme/sample", 7), [])
            self.assertFalse(db.exists(), "a missing trail.db is never created")
            for repo, change in (("sample", 7), ("acme/sample", 0), ("acme/sample", True), ("acme/sample", "HEAD")):
                with self.subTest(repo=repo, change=change), self.assertRaises(ValueError):
                    cs.find_countersigns(repo, change)
            first = self._countersign()
            revoked = self._countersign(supersedes_id=first["id"], result="revoked", actor="human")
            again = self._countersign(head_sha="b" * 40)
            self._countersign(change_id=8)
            self._countersign(repo="acme/other")
            trail.log_decision("countersign", why="free-form note", evidence=dict(_CS_EVIDENCE))
            found = cs.find_countersigns("ACME/Sample", 7)
            assert found is not None
            self.assertEqual([r["id"] for r in found], [again["id"], revoked["id"], first["id"]])
            self.assertEqual([r["is_superseded"] for r in found], [False, False, True])
            covering = [r["id"] for r in found if cs.countersign_covers(
                r, repo="acme/sample", change_id=7, head_sha="b" * 40, failing_card_ids=["t_va"], panel_id=None)]
            self.assertEqual(covering, [again["id"]])
            self.assertEqual(cs.find_countersigns("acme/sample", "7"), [])
            findings = trail.audit_trail_evidence()["findings"]
            self.assertEqual([f["kind"] for f in findings if f.get("decision_id") in {again["id"], first["id"]}], [])
            before = db.read_bytes()
            cs.find_countersigns("acme/sample", 7)
            self.assertEqual(db.read_bytes(), before)
            for shape in ("dir", "corrupt"):
                path = home / f"{shape}.db"
                path.mkdir() if shape == "dir" else path.write_bytes(b"not a database" * 100)
                self.assertIsNone(cs.find_countersigns("acme/sample", 7, db_path=path), shape)

    def test_public_surfaces_never_log_or_supersede_a_countersign(self):
        from factonio import trail

        with isolated_hermes_home(), _no_worker_env():
            row = self._countersign()
            for decision, sup in (("note", row["id"]), ("countersign_rejection", None), (" Countersign_Rejection", None)):
                with self.subTest(decision=decision), self.assertRaisesRegex(ValueError, "reserved"):
                    trail.log_decision(decision, why="forged", supersedes_id=sup, reject_reserved=True)
            out = json.loads(_tools()["factonio_log_decision"]["handler"](
                {"decision": "note", "why": "hide it", "supersedes_id": row["id"]}))
            self.assertFalse(out["ok"], out)
            res = _trail_api("factonio_test_countersign_reserved").post(
                "/api/plugins/factonio/trail/decisions",
                json={"decision": "note", "phase": "merge", "why": "hide it", "confirmed": True,
                      "supersedes_id": row["id"]})
            self.assertEqual((res.status_code, "reserved" in res.text), (422, True), res.text)
            self.assertFalse(trail.get_decision(row["id"])["is_superseded"])
            self.assertEqual(len(trail.query_decisions()), 1)
            self.assertFalse(any("countersign" in name for name in _tools()), "no agent tool writes a countersign")



if __name__ == "__main__":
    unittest.main()
