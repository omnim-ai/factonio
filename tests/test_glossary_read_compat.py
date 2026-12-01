"""Glossary Alignment PR 1, Unit 1 (`foundation-read-compat`): canonical + legacy read-compatibility and the
pure-core `Unit`, `Retry` and `Workstream` closure primitives (`vocabulary`, `validators`, `store_kanban`,
`config`, `trail`, `eval_skills`, `verification`)."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

from factonio import config, store_kanban, validators, verification, vocabulary

NON_STRINGS: tuple[Any, ...] = (None, True, False, 0, 1, 3.5, b"build", ["build"], {"phase": "build"})


class TestVocabularyAliases(unittest.TestCase):
    def test_legacy_tables_unchanged(self):
        self.assertEqual(vocabulary.PHASES, ("define", "design", "implement", "verify", "watchdog", "summary"))
        self.assertEqual(vocabulary.VERIFY_PHASES, frozenset({"verify-diff", "verify-blackbox"}))
        self.assertNotIn("build", vocabulary.TRAIL_PHASES)

    def test_normalize_phase(self):
        for raw, want in (("build", "implement"), (" BUILD ", "implement"), ("implement", "implement"),
                          ("verify", "verify"), ("define", "define"), ("watchdog", "watchdog")):
            self.assertEqual(vocabulary.normalize_phase(raw), want, raw)
        for bad in ("", "  ", "verify-code", "builds", "implementation", "verify_diff", *NON_STRINGS):
            with self.assertRaises(ValueError, msg=repr(bad)):
                vocabulary.normalize_phase(bad)

    def test_normalize_card_phase_canonical_and_legacy(self):
        cases = {
            "implement": ("build", "BUILD", "implement", "implementation"),
            "verify-diff": ("verify-code", "verify_code", "verify:code", "code-check", "code_check",
                            "verify-diff", "verify_diff", "verify:diff", "diff"),
            "verify-blackbox": ("verify-behavior", "verify_behavior", "verify:behavior", "behavior-check",
                                "behavior_check", "verify-blackbox", "verify_blackbox", "verify:blackbox",
                                "blackbox", "black-box"),
            "verify-formal": ("verify-formal", "verify_formal", "verify:formal", "formal"),
            "define": ("define", "definition"),
            "design": ("design",),
        }
        for want, raws in cases.items():
            for raw in raws:
                self.assertEqual(vocabulary.normalize_card_phase(f" {raw} "), want, raw)
        for bad in ("", "verify", "watchdog", "code", "behavior", "verify-behaviour", *NON_STRINGS):
            with self.assertRaises(ValueError, msg=repr(bad)):
                vocabulary.normalize_card_phase(bad)

    def test_verify_subphase_keys(self):
        code = ("verify_code", "verify-code", "verify_diff", "verify-diff")
        behavior = ("verify_behavior", "verify-behavior", "verify_blackbox", "verify-blackbox")
        for raw in code:
            self.assertEqual(vocabulary.normalize_verify_subphase_keys(raw.upper()), code)
        for raw in behavior:
            self.assertEqual(vocabulary.normalize_verify_subphase_keys(raw), behavior)
        for bad in ("", "verify", "diff", "verify_panel", "verify-formal", *NON_STRINGS):
            with self.assertRaises(ValueError, msg=repr(bad)):
                vocabulary.normalize_verify_subphase_keys(bad)

    def test_trail_phase_normalization_and_filter_values(self):
        self.assertEqual(vocabulary.normalize_trail_phase("build"), "implement")
        for phase in vocabulary.TRAIL_PHASES:
            self.assertEqual(vocabulary.normalize_trail_phase(phase.upper()), phase)
        for bad in ("", "verify-code", "nope", *NON_STRINGS):
            with self.assertRaises(ValueError, msg=repr(bad)):
                vocabulary.normalize_trail_phase(bad)
        pairs = {"build": ("implement", "build"), "implement": ("implement", "build"),
                 "verify-code": ("verify-diff", "verify-code"), "verify-diff": ("verify-diff", "verify-code"),
                 "verify-behavior": ("verify-blackbox", "verify-behavior"),
                 "Verify-Blackbox": ("verify-blackbox", "verify-behavior")}
        for raw, want in pairs.items():
            self.assertEqual(vocabulary.trail_phase_filter_values(raw), want)
        self.assertEqual(vocabulary.trail_phase_filter_values(" merge "), ("merge",))
        self.assertEqual(vocabulary.trail_phase_filter_values("Gate"), ("Gate",))
        with self.assertRaises(ValueError):
            vocabulary.trail_phase_filter_values(None)  # type: ignore[arg-type]

    def test_canonical_glossary_phase(self):
        self.assertEqual(vocabulary.canonical_glossary_phase("implement"), "build")
        self.assertEqual(vocabulary.canonical_glossary_phase("verify-diff"), "verify-code")
        self.assertEqual(vocabulary.canonical_glossary_phase("verify-blackbox"), "verify-behavior")
        for same in ("define", "design", "build", "verify", "other"):
            self.assertEqual(vocabulary.canonical_glossary_phase(same), same)
        with self.assertRaises(ValueError):
            vocabulary.canonical_glossary_phase(1)  # type: ignore[arg-type]


class TestValidateUnitSlug(unittest.TestCase):
    def test_accepts_and_normalizes(self):
        for raw, want in (("a", "a"), ("unit-1", "unit-1"), ("  Foundation-Read-Compat ", "foundation-read-compat"),
                          ("0", "0"), ("a" * 64, "a" * 64), ("a-b-c9", "a-b-c9")):
            self.assertEqual(validators.validate_unit_slug(raw), want)
            self.assertEqual(validators.validate_unit_slug(validators.validate_unit_slug(raw)), want)

    def test_fails_closed(self):
        bad = ("", "   ", "-a", "a-", "a_b", "a b", "a.b", "a/b", "a" * 65, "unit\n", "u\x00n", "u\x1b[31mn",
               "u\u2028n", "u\x7fn", "\x9bx", "holdout", "my-holdout-unit", "hold-out", "h\u200bi", "ünit",
               "a`b", *NON_STRINGS)
        for value in bad:
            with self.assertRaises(ValueError, msg=repr(value)):
                validators.validate_unit_slug(value)

    def test_field_name_in_error(self):
        with self.assertRaisesRegex(ValueError, "^unit_slug "):
            validators.validate_unit_slug(None, field="unit_slug")
        with self.assertRaisesRegex(ValueError, r"\^\[a-z0-9\]"):
            validators.validate_unit_slug("Bad Slug")


def _make_kanban(path: Path, rows: list[dict[str, Any]], runs: Optional[list[dict[str, Any]]] = None) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, tenant TEXT, skills TEXT, "
                 "created_at REAL, result TEXT, body TEXT, assignee TEXT)")
    conn.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, started_at REAL, ended_at REAL, "
                 "outcome TEXT, metadata TEXT)")
    for r in rows:
        conn.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?)",
                     (r["id"], r.get("title", ""), r.get("status", "done"), r.get("tenant", "t1"), r.get("skills"),
                      r.get("created_at", 0), None, r.get("body", ""), r.get("assignee", "factonio")))
    for run in runs or []:
        conn.execute("INSERT INTO task_runs (task_id, outcome) VALUES (?, ?)", (run["task_id"], run.get("outcome")))
    conn.commit()
    conn.close()


class TestQueryTenantCards(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="factonio-tenant-cards-")
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_ok_filters_tenant_and_assignee_in_order(self):
        db = self.dir / "kanban.db"
        _make_kanban(db, [
            {"id": "b", "tenant": "t1", "created_at": 2},
            {"id": "a", "tenant": "t1", "created_at": 1},
            {"id": "c", "tenant": "t2", "created_at": 0},
            {"id": "d", "tenant": "t1", "created_at": 0, "assignee": "other"},
        ], runs=[{"task_id": "a", "outcome": "completed"}, {"task_id": "a"}, {"task_id": "c"}])
        before = sorted(p.name for p in self.dir.iterdir())
        state, tasks, runs = store_kanban.query_tenant_cards(db, tenant="t1")
        self.assertEqual(state, "ok")
        self.assertEqual([t["id"] for t in tasks], ["a", "b"])
        self.assertEqual({k: len(v) for k, v in runs.items()}, {"a": 2})
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), before)
        self.assertEqual(store_kanban.query_tenant_cards(db, tenant="t9"), ("ok", [], {}))

    def test_missing_never_creates_db(self):
        db = self.dir / "nope" / "kanban.db"
        self.assertEqual(store_kanban.query_tenant_cards(db, tenant="t1"), ("missing", [], {}))
        self.assertFalse(db.exists())
        self.assertFalse(db.parent.exists())

    def test_unreadable_shapes_fail_closed(self):
        corrupt = self.dir / "corrupt.db"
        corrupt.write_bytes(b"not a sqlite database" * 64)
        empty = self.dir / "empty.db"
        empty.write_bytes(b"")
        directory = self.dir / "dir.db"
        directory.mkdir()
        dangling = self.dir / "dangling.db"
        os.symlink(self.dir / "gone.db", dangling)
        for path in (corrupt, empty, directory, dangling):
            self.assertEqual(store_kanban.query_tenant_cards(path, tenant="t1"), ("unreadable", [], {}), path.name)
        self.assertFalse((self.dir / "gone.db").exists())
        self.assertEqual(corrupt.read_bytes(), b"not a sqlite database" * 64)

    def test_injected_opener_and_bad_tenant(self):
        def boom(_path: Any) -> Any:
            raise sqlite3.OperationalError("nope")

        self.assertEqual(store_kanban.query_tenant_cards(self.dir / "x.db", tenant="t", open_ro=boom),
                         ("unreadable", [], {}))
        self.assertEqual(store_kanban.query_tenant_cards(self.dir / "x.db", tenant="t", open_ro=lambda _p: None),
                         ("missing", [], {}))
        with self.assertRaises(ValueError):
            store_kanban.query_tenant_cards(self.dir / "x.db", tenant=None)  # type: ignore[arg-type]


class TestRetryLimits(unittest.TestCase):
    def _default(self, raw: Optional[dict[str, Any]]) -> Optional[int]:
        with mock.patch.object(config, "read_plugin_settings_strict", return_value=raw):
            return config.resolve_default_max_retries()

    def test_default_precedence(self):
        self.assertIsNone(self._default(None))
        self.assertEqual(self._default({}), 3)
        self.assertEqual(self._default({"default_max_fix_rounds": 2}), 2)
        self.assertEqual(self._default({"default_max_retries": 5, "default_max_fix_rounds": 2}), 5)
        for bad in (None, True, False, 0, -1, 2.0, "4", [4]):
            self.assertIsNone(self._default({"default_max_retries": bad, "default_max_fix_rounds": 2}), bad)
            self.assertIsNone(self._default({"default_max_fix_rounds": bad}), bad)

    def test_fix_rounds_delegates(self):
        with mock.patch.object(config, "read_plugin_settings_strict", return_value={"default_max_retries": 7}):
            self.assertEqual(config.resolve_default_max_fix_rounds(), 7)

    def test_repo_precedence(self):
        resolve = config.resolve_repo_max_retries
        self.assertEqual(resolve({"max_retries": 4, "max_fix_rounds": 2}, default_max=9), 4)
        self.assertEqual(resolve({"max_fix_rounds": 2}, default_max=9), 2)
        self.assertEqual(resolve({}, default_max=9), 9)
        self.assertEqual(resolve(None, default_max=6), 6)
        self.assertIsNone(resolve({}, default_max=None))
        self.assertIsNone(resolve({}, default_max=True))
        for bad in (None, True, 0, -3, 1.5, "3"):
            self.assertIsNone(resolve({"max_retries": bad, "max_fix_rounds": 2}, default_max=9), bad)
            self.assertIsNone(resolve({"max_fix_rounds": bad}, default_max=9), bad)
        with mock.patch.object(config, "read_plugin_settings_strict", return_value={"default_max_retries": 8}):
            self.assertEqual(resolve({}), 8)
        with mock.patch.object(config, "read_plugin_settings_strict", return_value=None):
            self.assertIsNone(resolve({"slug": "x"}))

    def test_real_config_is_read_only_and_corrupt_fails_closed(self):
        with isolated_hermes_home() as home:
            cfg = home / "config.yaml"
            self.assertEqual(config.resolve_default_max_retries(), 3)
            self.assertFalse(cfg.exists())
            cfg.write_text("plugins: [unclosed\n", encoding="utf-8")
            self.assertIsNone(config.resolve_default_max_retries())
            self.assertIsNone(config.resolve_repo_max_retries({"slug": "x"}))
            self.assertEqual(cfg.read_text(encoding="utf-8"), "plugins: [unclosed\n")


class TestPhaseModelAndStaleCompat(unittest.TestCase):
    def test_build_alias_and_unknown_phase(self):
        with mock.patch.object(config, "_read_aux_slot", return_value=("", "")), \
                mock.patch.object(config, "_profile_default_model", return_value=("p", "m")):
            self.assertEqual(config.resolve_phase_model("build"), config.resolve_phase_model("implement"))
            self.assertEqual(config.resolve_phase_model(" Build ")["phase"], "implement")
            for bad in ("verify-code", "", None, 3):
                with self.assertRaises(ValueError):
                    config.resolve_phase_model(bad)  # type: ignore[arg-type]
            for bad_sub in ("verify_panel", "", "diff", 1):
                with self.assertRaises(ValueError):
                    config.resolve_phase_model("verify", subphase=bad_sub)  # type: ignore[arg-type]

    def test_aux_slot_order(self):
        slots = {"factonio_build": ("pb", "mb"), "factonio_implement": ("pi", "mi"), "factonio_verify": ("", "mv")}
        with mock.patch.object(config, "_read_aux_slot", side_effect=lambda k: slots.get(k, ("", ""))):
            res = config.resolve_phase_model("implement")
            self.assertEqual((res["provider"], res["model"], res["source"]), ("pb", "mb", "auxiliary.factonio_build"))
            res = config.resolve_phase_model("verify")
            self.assertEqual((res["provider"], res["model"], res["source"]), (None, "mv", "auxiliary.factonio_verify"))
        legacy = {"factonio_implement": ("pi", "mi")}
        with mock.patch.object(config, "_read_aux_slot", side_effect=lambda k: legacy.get(k, ("", ""))):
            self.assertEqual(config.resolve_phase_model("build")["source"], "auxiliary.factonio_implement")

    def _repo_model(self, models: dict[str, Any], phase: str, subphase: Optional[str] = None) -> dict[str, Any]:
        repo = {"slug": "acme", "models": models}
        with mock.patch.object(config, "get_repo", return_value=repo), \
                mock.patch.object(config, "_read_aux_slot", return_value=("", "")), \
                mock.patch.object(config, "_profile_default_model", return_value=("", "")):
            return config.resolve_phase_model(phase, repo_slug="acme", subphase=subphase)

    def test_repo_model_key_order(self):
        both = {"build": "m-build", "implement": {"provider": "openai", "model": "m-impl"}}
        self.assertEqual(self._repo_model(both, "implement")["source"], "repo:acme.models.build")
        self.assertEqual(self._repo_model({"implement": both["implement"]}, "build")["model"], "m-impl")
        models = {"verify": "m-v", "verify_diff": "m-diff", "verify_code": {"model": " m-code ", "provider": " "},
                  "verify_blackbox": "m-bb", "verify-behavior": "m-beh"}
        res = self._repo_model(models, "verify", "verify_diff")
        self.assertEqual((res["model"], res["provider"], res["source"]), ("m-code", None, "repo:acme.models.verify_code"))
        self.assertEqual(self._repo_model(models, "verify", "verify_blackbox")["source"],
                         "repo:acme.models.verify-behavior")
        self.assertEqual(self._repo_model({"verify": "m-v", "verify_diff": " "}, "verify", "verify-code")["source"],
                         "repo:acme.models.verify")
        self.assertEqual(self._repo_model({"verify": {"model": ""}}, "verify")["source"], "unset")

    def test_stale_heartbeat_aliases(self):
        resolve = config.resolve_stale_heartbeat_minutes
        for canon, legacy in (("build", "implement"), ("verify-code", "verify-diff"),
                              ("verify-behavior", "verify-blackbox")):
            self.assertEqual(resolve(canon), resolve(legacy))
            self.assertEqual(resolve(canon, phase_overrides={legacy: 7}), 7)
            self.assertEqual(resolve(legacy, phase_overrides={canon: 8}), 8)
            self.assertEqual(resolve(legacy, phase_overrides={canon: 8, legacy: 7}), 8)
            self.assertEqual(resolve(canon, phase_overrides={canon: 0, legacy: 7}), 7)
        self.assertEqual(resolve("build"), 25)
        self.assertEqual(resolve("unknown", phase_overrides={"unknown": 3}), 3)
        self.assertEqual(resolve(None), config.DEFAULT_STALE_HEARTBEAT_MINUTES)


class TestTrailPhaseCompat(unittest.TestCase):
    def test_filter_matches_both_spellings_and_spawn_build_is_non_enacting(self):
        from factonio import trail
        from factonio.trail import audit as trail_audit

        self.assertIn("spawn_build", trail_audit._NON_ENACTING_DECISIONS)
        self.assertIn("spawn_implement", trail_audit._NON_ENACTING_DECISIONS)
        with isolated_hermes_home():
            trail.log_decision("spawn_implement", tenant="t1", phase="implement", why="legacy")
            trail.log_decision("spawn_build", tenant="t1", phase="build", why="canonical")
            trail.log_decision("note", tenant="t1", phase="verify-diff", why="d")
            trail.log_decision("note", tenant="t1", phase="verify-code", why="c")
            trail.log_decision("merge_pr", tenant="t1", phase="merge", why="m")
            for spelling in ("build", "implement", " Build "):
                rows = trail.query_decisions(tenant="t1", phase=spelling)
                self.assertEqual(sorted(r["phase"] for r in rows), ["build", "implement"], spelling)
            for spelling in ("verify-code", "verify-diff"):
                rows = trail.query_decisions(tenant="t1", phase=spelling)
                self.assertEqual(sorted(r["phase"] for r in rows), ["verify-code", "verify-diff"])
            self.assertEqual([r["phase"] for r in trail.query_decisions(tenant="t1", phase="merge")], ["merge"])
            self.assertEqual(trail.query_decisions(tenant="t1", phase="verify-behavior"), [])
            self.assertEqual(trail.summarize_trail(tenant="t1", phase="build")["total"], 2)


class TestEvalSkillsPhaseCompat(unittest.TestCase):
    def test_canonical_names_share_barrier_rules(self):
        from factonio import eval_skills as ev

        for canon, legacy in (("build", "implement"), ("verify-code", "verify-diff"), ("verify_code", "verify-diff"),
                              ("verify:code", "verify-diff"), ("code-check", "verify-diff"),
                              ("code_check", "verify-diff"), ("verify-behavior", "verify-blackbox"),
                              ("verify_behavior", "verify-blackbox"), ("verify:behavior", "verify-blackbox"),
                              ("behavior-check", "verify-blackbox"), ("behavior_check", "verify-blackbox")):
            self.assertEqual(ev.normalize_phase(canon), legacy)
            self.assertEqual(ev.rubric_checks(canon), ev.rubric_checks(legacy))
        self.assertEqual(ev.normalize_phase("orchestrator"), "orchestrator")
        for bad in ("unknown", "", *NON_STRINGS):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ev.normalize_phase(bad)
        leak = [{"tool": "read_file", "args": {"path": "/runs/acme/holdout/s1.md"}}]
        for phase in ("build", "implement", "verify-code", "verify-diff"):
            self.assertTrue(ev.audit_barrier_leaks(leak, phase=phase)["leaked"], phase)
        src = [{"tool": "terminal", "args": {"command": "git diff HEAD~1"}}]
        for phase in ("verify-behavior", "verify-blackbox"):
            res = ev.audit_barrier_leaks(src, phase=phase)
            self.assertEqual([f["rule"] for f in res["findings"]], ["diff_inspection"], phase)
        for phase in ("build", "verify-code"):
            self.assertFalse(ev.audit_barrier_leaks(src, phase=phase)["leaked"], phase)
        self.assertEqual(ev.score_rubric_compliance(leak, phase="build")["phase"],
                         ev.score_rubric_compliance(leak, phase="implement")["phase"])

def _card(cid: str, *, phase: str = "implement", status: str = "done", unit: Optional[str] = None,
          tenant: str = "t1", created: float = 0.0, body_extra: str = "", title: Optional[str] = None) -> dict[str, Any]:
    skills = {"implement": ["factonio:implement"], "build": ["factonio:build"], "define": ["factonio:define"],
              "verify-diff": ["factonio:verify-diff"], "design": ["factonio:design"]}[phase]
    body = (f"- Unit: `{unit}`\n" if unit else "") + body_extra
    return {"id": cid, "title": title or f"[{phase}] {cid}", "status": status, "tenant": tenant,
            "skills": json.dumps(skills), "body": body, "created_at": created}


class TestClassifyAndUnitParsing(unittest.TestCase):
    def test_canonical_skills_and_titles(self):
        classify = verification.classify_phase
        self.assertEqual(classify({"skills": '["factonio:verify-code"]'}), "verify-diff")
        self.assertEqual(classify({"skills": '["factonio:verify-behavior"]'}), "verify-blackbox")
        self.assertEqual(classify({"skills": '["factonio:build"]'}), "implement")
        self.assertEqual(classify({"title": "[verify:code] acme#4"}), "verify-diff")
        self.assertEqual(classify({"title": "Code Check acme#4"}), "verify-diff")
        self.assertEqual(classify({"title": "[verify:behavior] acme#4"}), "verify-blackbox")
        self.assertEqual(classify({"title": "Behavior Check acme#4"}), "verify-blackbox")
        self.assertEqual(classify({"title": "[build] unit"}), "implement")
        self.assertEqual(classify({"title": "[implement] unit"}), "implement")
        self.assertEqual(classify({"title": "rebuild things"}), "other")

    def test_parse_unit_slug(self):
        parse = verification.parse_unit_slug
        self.assertEqual(parse("- Repository: `a/b`\n- Unit: `foundation`\n"), "foundation")
        self.assertEqual(parse("- Unit: `Mixed-Case`\r\n"), "mixed-case")
        self.assertEqual(parse("- Unit: bare-token\n"), "bare-token")
        self.assertEqual(parse("- Unit: `same`\n- Unit: same\n"), "same")
        for body in (None, 3, b"- Unit: `x`", "", "no stamp", "- Unit: two words\n", " - Unit: `indented`",
                     "- Unit: `bad slug`", "- Unit: `holdout-x`", "- Unit: `a`\n- Unit: `b`", "- Unit: ``",
                     "- Unit: `ok`\n- Unit: `-bad`", "- Unit: Bad_Token"):
            self.assertIsNone(parse(body), repr(body))

    def test_panel_lane_and_summary_carry_unit(self):
        tag = {"panel_id": "vp_1", "vendor": "openai", "model": "m"}
        task = {"id": "c1", "title": "[verify:code] x", "status": "done", "body": "- Unit: `u1`\n"}
        lane = verification.panel_lane(task, [], tag)
        self.assertEqual(lane["unit"], "u1")
        self.assertIsNone(verification.panel_lane({**task, "body": ""}, [], tag)["unit"])
        summary = verification.summarize_panel("vp_1", [{**lane, "unit": None}, lane])
        self.assertEqual(summary["unit"], "u1")
        self.assertIsNone(verification.summarize_panel("vp_1", [])["unit"])


class TestCanonicalEvidenceKeys(unittest.TestCase):
    def test_expected_panel_lane_ids_reads_canonical_keys(self):
        rows = [{"decision": "spawn_verify", "evidence": {"panel_id": "vp_1", "panel_lanes": [
            {"verify_code_task_id": "c1", "verify_behavior_task_id": "b1"},
            {"verify_diff_task_id": "c2", "verify_blackbox_task_id": "b2"},
            {"verify_code_task_id": "c3", "verify_diff_task_id": "c3"},
        ]}}]
        with mock.patch.object(verification, "query_decisions_safe", return_value=rows):
            self.assertEqual(verification.expected_panel_lane_ids("vp_1", []), ["c1", "b1", "c2", "b2", "c3"])
            self.assertIsNone(verification.expected_panel_lane_ids("vp_2", []))

    def test_layer_a_row_matches_and_status_with_canonical_keys(self):
        target = {"branch": "f", "base_branch": "main", "head_sha": "a" * 40}
        match = verification._layer_a_row_matches
        self.assertTrue(match(target, branch="f", base_branch="main", sha="a" * 40))
        for key in ("verify_blackbox_task_id", "verify_behavior_task_id", "blackbox_card_id", "behavior_card_id"):
            self.assertFalse(match({**target, key: "x"}, branch="f", base_branch="main", sha="a" * 40), key)
        receipt = {"ran": True, "ok": True, "hooks_ok": True}
        row = {"decision": "spawn_verify", "evidence": {"blackbox_mode": "layer_a_deterministic",
                                                        "verify_code_task_id": "d1", "layer_a_receipt": receipt,
                                                        **target}}
        standard = [{"task_id": "d1", "phase": "verify-diff"}]
        with mock.patch.object(verification, "query_decisions_safe", return_value=[row]):
            self.assertEqual(verification._deterministic_layer_a_status(
                standard, branch="f", base_branch="main", sha="a" * 40, tenant="t", trail_db=None), "pass")
            self.assertEqual(verification._deterministic_layer_a_status(
                [{"task_id": "zz", "phase": "verify-diff"}], branch="f", base_branch="main", sha="a" * 40,
                tenant="t", trail_db=None), "none")
        bad = {**row, "evidence": {**row["evidence"], "behavior_card_id": "b9"}}
        with mock.patch.object(verification, "query_decisions_safe", return_value=[bad]):
            self.assertEqual(verification._deterministic_layer_a_status(
                standard, branch="f", base_branch="main", sha="a" * 40, tenant="t", trail_db=None), "failed")


class TestUnitRetries(unittest.TestCase):
    def test_repeat_build_cards_and_runs_unify(self):
        tasks = [
            _card("a", unit="u1", created=1),
            _card("b", phase="build", unit="u1", created=2, status="running"),
            _card("c", unit="u2", created=3),
            _card("d", created=4),
            _card("e", phase="verify-diff", unit="u1", created=5),
            _card("f", unit="u1", status="cancelled", created=6),
            _card("g", unit="u1", status="cancelled", created=7),
        ]
        runs = {"a": [{}, {}], "b": [], "c": [{}], "d": [{}, {}, {}], "e": [{}, {}], "g": [{}]}
        out = verification.summarize_unit_retries(tasks, runs, max_retries=3)
        u1 = out["by_unit"]["u1"]
        self.assertEqual(u1["card_ids"], ["a", "b", "g"])
        self.assertEqual((u1["card_count"], u1["run_count"], u1["executions"], u1["retries"]), (3, 3, 4, 3))
        self.assertEqual((u1["max_retries"], u1["retries_remaining"], u1["budget_exhausted"]), (3, 0, True))
        u2 = out["by_unit"]["u2"]
        self.assertEqual((u2["executions"], u2["retries"], u2["retries_remaining"], u2["budget_exhausted"]),
                         (1, 0, 3, False))
        self.assertEqual(out["by_card"], {"a": 1, "b": 0, "c": 0, "d": 2, "e": 1, "g": 0})
        self.assertEqual((out["units_total"], out["units_with_retries"], out["total_retries"],
                          out["total_executions"], out["max_retries"]), (2, 1, 3, 5, 3))

    def test_invalid_budget_and_multi_tenant_keys(self):
        tasks = [_card("a", unit="u1", tenant="t1"), _card("b", unit="u1", tenant="t2")]
        for bad in (None, 0, -1, True, 2.0, "3"):
            out = verification.summarize_unit_retries(tasks, {}, max_retries=bad)  # type: ignore[arg-type]
            entry = out["by_unit"][("t1", "u1")]
            self.assertEqual((entry["max_retries"], entry["retries_remaining"], entry["budget_exhausted"]),
                             (None, None, None))
        self.assertEqual(set(out["by_unit"]), {("t1", "u1"), ("t2", "u1")})

    def test_malformed_inputs_fail_closed(self):
        empty = verification.summarize_unit_retries(None, None)
        self.assertEqual((empty["by_unit"], empty["by_card"], empty["units_total"]), ({}, {}, 0))
        out = verification.summarize_unit_retries([None, {"title": "x"}, _card("a", unit="u")], {"a": "oops"})
        self.assertEqual(out["by_unit"]["u"]["executions"], 1)

    def test_check_unit_retry_budget(self):
        check = verification.check_unit_retry_budget
        self.assertEqual(check(None, None), (True, ""))
        self.assertEqual(check({"executions": 0}, None), (True, ""))
        self.assertEqual(check({"executions": 1}, 3), (True, ""))
        self.assertEqual(check({"executions": 3}, 3), (True, ""))
        ok, why = check({"executions": 4}, 3)
        self.assertFalse(ok)
        self.assertIn("3 of 3 retries used", why)
        for bad_limit in (None, 0, True, 2.5):
            ok, why = check({"executions": 1}, bad_limit)  # type: ignore[arg-type]
            self.assertFalse(ok)
            self.assertIn("not a positive integer", why)
        for bad_entry in ({}, {"executions": -1}, {"executions": "2"}, {"executions": True}, ["executions"]):
            ok, why = check(bad_entry, 3)  # type: ignore[arg-type]
            self.assertFalse(ok, bad_entry)
            self.assertIn("malformed", why)


def _pr(repo: Optional[str], number: Any) -> dict[str, Any]:
    return {"repo": repo, "number": number}


class TestWorkstreamClosure(unittest.TestCase):
    def test_delivery_all_units_merged(self):
        cards = [
            {**_card("a", unit="u1"), "pr": _pr("Acme/Svc", 1)},
            {**_card("b", unit="u1", status="archived"), "pr": _pr("acme/svc", 9)},
            {**_card("c"), "pr": _pr("acme/svc", 2)},
            {**_card("d", phase="verify-diff", status="done"), "pr": _pr("acme/svc", 7)},
        ]
        merged = [_pr("acme/svc", 1), _pr(None, 2)]
        res = verification.evaluate_workstream_closure("feature", cards, merged)
        self.assertEqual(res, {"closed": True, "reason": "all_units_merged", "units_total": 2, "merged_units": 2,
                               "active_cards": 0})
        res = verification.evaluate_workstream_closure(None, cards, merged[:1])
        self.assertEqual((res["closed"], res["reason"], res["merged_units"]), (False, None, 1))
        res = verification.evaluate_workstream_closure("feature", [*cards, _card("e", status="blocked")], merged)
        self.assertEqual((res["closed"], res["active_cards"], res["units_total"]), (False, 1, 3))

    def test_delivery_unit_merges_through_any_card_and_repo_mismatch(self):
        cards = [{**_card("a", unit="u1"), "pr": _pr("acme/svc", 3)}, _card("b", unit="u1")]
        self.assertTrue(verification.evaluate_workstream_closure("bug", cards, [_pr("ACME/svc", 3)])["closed"])
        self.assertFalse(verification.evaluate_workstream_closure("bug", cards, [_pr("other/svc", 3)])["closed"])
        self.assertFalse(verification.evaluate_workstream_closure("bug", [_card("x")], [_pr(None, 3)])["closed"])
        thread = [{"id": "t", "phase": "build", "status": "done", "unit": "u", "pr": _pr("a/b", 4)}]
        self.assertTrue(verification.evaluate_workstream_closure("quick", thread, [_pr("a/b", 4)])["closed"])

    def test_delivery_fail_closed_inputs(self):
        self.assertFalse(verification.evaluate_workstream_closure("feature", [], [])["closed"])
        self.assertFalse(verification.evaluate_workstream_closure("feature", None, None)["closed"])
        card = {**_card("a"), "pr": _pr("a/b", 1)}
        for bad in ([_pr("a/b", True)], [_pr("a/b", "1")], [_pr("a/b", 0)], ["a/b#1"], [_pr("a/b", 1.0)]):
            self.assertFalse(verification.evaluate_workstream_closure("feature", [card], bad)["closed"], bad)
        no_status = {**card, "status": None}
        self.assertEqual(verification.evaluate_workstream_closure("feature", [no_status], [_pr("a/b", 1)])
                         ["active_cards"], 1)

    def test_merged_pr_repo_number_only_fallback_requires_none(self):
        card = {**_card("a"), "pr": _pr("acme/service", 7)}
        self.assertTrue(verification.evaluate_workstream_closure("feature", [card], [_pr(None, 7)])["closed"])
        self.assertTrue(verification.evaluate_workstream_closure("feature", [card], [{"number": 7}])["closed"])
        for bad in (False, True, 0, 123, {}, [], "", "   ", "\t\n"):
            with self.subTest(repo=bad):
                res = verification.evaluate_workstream_closure("feature", [card], [{"repo": bad, "number": 7}])
                self.assertEqual((res["closed"], res["reason"], res["merged_units"]), (False, None, 0))

    def test_investigation(self):
        done = _card("a", phase="define")
        res = verification.evaluate_workstream_closure("investigate", [done], [], report_exists=True)
        self.assertEqual(res, {"closed": True, "reason": "investigation_complete", "units_total": 0,
                               "merged_units": 0, "active_cards": 0})
        self.assertFalse(verification.evaluate_workstream_closure("investigate", [done], [])["closed"])
        self.assertFalse(verification.evaluate_workstream_closure("investigate", [done], [], report_exists=1)["closed"])  # type: ignore[arg-type]
        self.assertFalse(verification.evaluate_workstream_closure("investigate", [], [], report_exists=True)["closed"])
        running = _card("b", phase="define", status="running")
        res = verification.evaluate_workstream_closure("investigate", [done, running], [], report_exists=True)
        self.assertEqual((res["closed"], res["active_cards"]), (False, 1))
        archived = _card("c", phase="define", status="archived")
        self.assertFalse(verification.evaluate_workstream_closure("investigate", [archived], [],
                                                                  report_exists=True)["closed"])
        self.assertTrue(verification.evaluate_workstream_closure("investigate", [done, archived], [],
                                                                 report_exists=True)["closed"])


if __name__ == "__main__":
    unittest.main()
