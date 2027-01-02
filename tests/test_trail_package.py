"""The `trail/` package: facade parity, call-time seam resolution, layering, and `python3 -S` imports."""

from __future__ import annotations

import ast
import json
import os
import sqlite3
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

SUBMODULES = ("common", "change_diff", "live_progress", "reserved_rows", "history", "decisions", "audit", "recall", "render", "pause")


class TestLedgerScreens(unittest.TestCase):
    def test_notes_replay_and_correct_without_governing(self):
        from tests._promise_world import world
        from factonio import ledger
        from factonio.trail.recall import recall_decisions
        from factonio.projections.ledger import load_item

        with world() as w:
            job = w.start(title="Real title")
            detail = "/v2/workstreams/" + job.id
            before = w.api("GET", detail)[1]
            self.assertEqual(before["title"], "Real title")
            fields = dict(phase="build", why="Remember zebras", confirmed=True, workstream=job.id)
            posted = []
            for path, body in (("/v2/trail/decisions", dict(kind="note", idempotency_key="note-v2")),
                               ("/trail/decisions", dict(decision="note", idempotency_key="note-v1"))):
                first, replay = [w.api("POST", path, {**fields, **body}) for _ in range(2)]
                self.assertEqual((first[0], replay[0]), (201, 200))
                self.assertEqual(first[1]["decision"]["id"], replay[1]["decision"]["id"])
                self.assertEqual(w.api("POST", path, {**fields, **body, "why": "changed"})[0], 409)
                posted.append(first[1]["decision"]["id"])
            for _ in range(2):
                tool = w.tool("factonio_log_decision", decision="reason", workstream=job.id,
                              why="see holdout/private-case.md", idempotency_key="agent-note")
                self.assertTrue(tool["ok"])
            notes = [e for e in ledger.read(job.id) if e.type == "note.recorded"]
            self.assertEqual([e.id for e in notes], [*posted, tool["decision"]["id"]])
            self.assertNotIn("private-case", str(notes))
            self.assertNotIn("private-case", str(w.history(job.id)))
            self.assertNotIn("private-case", str(recall_decisions()))
            status, _ = w.api("POST", "/v2/trail/decisions", dict(fields, kind="correction", supersedes_id=posted[0], why="Striped"))
            self.assertEqual(status, 201)
            self.assertTrue(load_item(posted[0], {})["is_superseded"])
            self.assertIn("Striped", str(recall_decisions(query="zebras")))
            after = w.api("GET", detail)[1]
            self.assertNotEqual(before["version"], after["version"])
            self.assertEqual((after["human_decision_count"], after["paused"]), (0, False))
            self.assertFalse(any(e.type == "decision.made" for e in ledger.read(job.id)))
            from factonio.orchestrator.pause_actions import pause_workstream
            self.assertTrue(pause_workstream(job.id, actor="owner")["ok"])
            held = w.api("GET", detail)[1]
            self.assertEqual((held["human_decision_count"], held["paused"]), (1, True))
            self.assertIn("pause", str(recall_decisions()))

    def test_one_line_per_event_across_pages_and_filters(self):
        from tests._promise_world import world
        from factonio import ledger
        with world() as w:
            job = w.start(title="Blue shutters")
            w.start(title="Another")
            path = "/v2/trail?limit=2&workstream=" + job.id
            ids = {e.id for e in ledger.read(job.id)}
            seen = []
            page = w.api("GET", path)[1]
            self.assertEqual(page["total_count"], len(ids))
            self.assertEqual(sum(page["facets"]["by_category"].values()), len(ids))
            while True:
                seen.extend(item["id"] for item in page["items"])
                self.assertLessEqual(len(seen), len(ids))
                if not page["has_more"]:
                    break
                page = w.api("GET", path + "&before=" + page["next_cursor"])[1]
            self.assertCountEqual(seen, ids)
            from factonio import trail
            self.assertCountEqual([row["id"] for row in trail.query_decisions(q="shutters")], ids)
            self.assertEqual(w.api("GET", "/v2/workstreams/" + job.id)[1]["title"], "Blue shutters")
            self.assertEqual(w.api("GET", "/trail/" + seen[0])[1]["decision"]["id"], seen[0])

    def test_audit_links_and_closed_card_without_report(self):
        from factonio import ledger
        from factonio.trail.audit import audit_trail_evidence
        with isolated_hermes_home(fresh=True), mock.patch("factonio.trail.audit._ended", return_value={"ended"}):
            ledger.append("sample", lambda _: [
                ledger.New("action.requested", "system", {"kind": "tell_session"}),
                ledger.New("decision.made", "owner", dict(kind="worker_question", option="a", digest="none", note="")),
                *[ledger.New("attempt.started", "system", dict(unit=card, number=1, charge=0, card_id=card))
                  for card in ("ended", "running")]])
            result = audit_trail_evidence(workstream="sample")
            self.assertEqual(result["counts"], dict(unsettled_action=1, orphan_answer=1, missing_report=1, damaged_record=0,
                                                    missing_evidence=0, weak_evidence=0, unclosed_escalation=0, gate_loosening=0))
            self.assertTrue(audit_trail_evidence(card_id="running")["clean"])

    def test_what_the_owner_decides_without_being_asked_is_no_orphan(self):
        """The trial of 1 January 2027 flagged `harness approve`, which every owner runs after the switch."""
        from factonio import ledger
        from factonio.orchestrator import command_questions, decisions
        from factonio.trail.audit import ANSWERS, audit_trail_evidence
        from tests._promise_world import world
        from tests.test_promises import _harness
        with world() as w:
            _harness(w, "true")
            self.assertEqual(w.owner_types("harness", "approve", w.name)["exit"], 0)
            made = [e for rows in ledger.histories("decision.made").values() for e in rows if not e.cause]
            self.assertEqual([e.data["kind"] for e in made], ["commands"])
            self.assertEqual(audit_trail_evidence()["counts"]["orphan_answer"], 0)
        unasked = {*command_questions.KINDS, "publish", "land"}
        self.assertEqual(ANSWERS | unasked, set(decisions._KINDS), "put a new kind of decision into one of the two groups")
        self.assertFalse(ANSWERS & unasked)

    def test_unconfirmed_start_does_not_stop_a_new_workstream(self):
        from tests._promise_world import world
        from factonio import ledger
        from factonio.ledger.plans import governing_plan
        with world() as w:
            started = w.start(title="First")
            request, attempt, action = ledger.read(started.id)[:3]
            ledger.append("pending", lambda _: [ledger.New(request.type, request.actor, request.data),
                          ledger.New(attempt.type, attempt.actor, attempt.data, cause=ledger.PREVIOUS),
                          ledger.New(action.type, action.actor, action.data, cause=ledger.PREVIOUS)])
            self.assertIsNone(governing_plan(ledger.read("pending")).request)
            other = w.start(title="Other")
            self.assertEqual(w.api("GET", "/v2/workstreams/" + other.id)[1]["title"], "Other")
            self.assertTrue(w.owner("pause", other.id)["paused"])
            self.assertIsNone(governing_plan(ledger.read("pending")).request)

    def test_bad_record_does_not_hide_another_stream(self):
        import contextlib
        from factonio import ledger
        from factonio.trail.audit import audit_trail_evidence
        from factonio.projections.ledger import load_ledger, parse_query
        with isolated_hermes_home(fresh=True):
            for name in ("one", "two"):
                ledger.append(name, lambda _: [ledger.New("note.recorded", "owner", {"text": "ok"})])
            with contextlib.closing(sqlite3.connect(ledger.ledger_path())) as db, db:
                triggers = db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger'").fetchall()
                for name, _ in triggers:
                    db.execute(f'DROP TRIGGER "{name}"')
                db.execute("UPDATE events SET data = '{broken' WHERE stream='one'")
                for _, sql in triggers:
                    db.execute(sql)
            self.assertEqual(audit_trail_evidence(workstream="one")["counts"]["damaged_record"], 1)
            self.assertTrue(audit_trail_evidence(workstream="two")["clean"])
            self.assertEqual(load_ledger(parse_query({"workstream": "two"}), {})["items"][0]["why"], "ok")


# History and display exports retained from the monolith, plus private names callers use.
LEGACY_PUBLIC = (
    "AUDIT_FINDING_KINDS", "DEFAULT_LIMIT", "GATE_LOOSENING_TOKENS",
    "HOLDOUT_REDACTED", "MAX_LIMIT", "MAX_QUERY_CHARS", "RECALL_CATEGORIES", "RECALL_DEFAULT_LIMIT",
    "RECALL_MAX_LIMIT", "TRAIL_PHASES", "TRAIL_SIGNALS",
    "audit_trail_evidence", "contains_holdout_reference", "fold_text",
    "fold_text_plain", "get_decision", "log_decision", "logger",
    "norm_token_text", "query_decisions", "recall_decisions",
    "record_transition", "render_recall_markdown",
    "render_recall_text", "render_trail_audit_markdown", "render_trail_audit_text", "render_trail_markdown",
    "render_trail_text", "scrub_loosening_hints", "scrub_public",
    "summarize_trail", "trail_payload", "workstream_modes_from_trail",
    "PLUGIN_ID", "WORKSTREAM_MODES", "get_root_hermes_home_path", "normalize_repo",
)
# Public names added after the package split.
ADDED_PUBLIC = ("merged_prs_from_trail", "workstream_repos_from_trail", "check_summaries",
                "LiveCheckTracker", "merge_live_gates", "read_live_check_progress",
                "RESERVED_SYSTEM_DECISIONS", "validate_user_decision",
                "governing_decisions_from_trail", "query_decisions_by_name", "DecisionNotFoundError",
                "IdempotencyConflictError", "log_decision_idempotent", "MAX_GATE_CHECKS",
                "PENDING_TTL_S", "TERMINAL_TTL_S", "capture_gate_snapshot", "is_gate_snapshot_due",
                "public_gate_snapshot", "read_gate_snapshot", "read_gate_snapshots_for_targets", "write_gate_snapshot",
                "published_changes_from_trail", "log_decision_once", "gate_snapshots_dir",
                "gate_snapshot_tokens", "workstream_closure_marks",
                "new_decision_id")
LEGACY_PRIVATE = (
    "_GATE_LOOSENING_TOKENS",
    "_norm_token_text", "_HOLDOUT_REDACTED", "_recall_fold", "_recall_fold_plain",
)


class TestFacadeParity(unittest.TestCase):
    def test_every_legacy_name_is_exported(self):
        from factonio import trail

        missing = [n for n in LEGACY_PUBLIC + ADDED_PUBLIC + LEGACY_PRIVATE if not hasattr(trail, n)]
        self.assertEqual(missing, [])
        self.assertEqual(sorted(trail.__all__), sorted(LEGACY_PUBLIC + ADDED_PUBLIC))

    def test_config_and_validators_names_import_from_facade(self):
        from factonio.config import config
        from factonio.foundation import validators
        from factonio.trail import PLUGIN_ID, WORKSTREAM_MODES, get_root_hermes_home_path, normalize_repo

        self.assertIs(normalize_repo, validators.normalize_repo)
        self.assertIs(get_root_hermes_home_path, config.get_root_hermes_home_path)
        self.assertIs(PLUGIN_ID, config.PLUGIN_ID)
        self.assertIs(WORKSTREAM_MODES, config.WORKSTREAM_MODES)
        self.assertEqual(normalize_repo("Omnim-AI/Factonio"), ("Omnim-AI/Factonio", "omnim-ai-factonio"))

    def test_facade_names_are_the_submodule_objects(self):
        from factonio import trail
        from factonio.trail import audit, common, decisions, recall, render

        self.assertIs(trail.DEFAULT_LIMIT, decisions.DEFAULT_LIMIT)
        self.assertIs(trail.MAX_LIMIT, decisions.MAX_LIMIT)
        self.assertIs(trail.query_decisions, decisions.query_decisions)
        self.assertIs(trail.log_decision, decisions.log_decision)
        self.assertIs(trail.audit_trail_evidence, audit.audit_trail_evidence)
        self.assertIs(trail.recall_decisions, recall.recall_decisions)
        self.assertIs(trail.render_trail_text, render.render_trail_text)
        self.assertIs(common.facade(), trail)


class TestTrailWritable(unittest.TestCase):
    def test_probe_writes_nothing_and_refuses_a_read_only_store(self):
        from factonio import trail

        with isolated_hermes_home():
            trail.log_decision("note", why="seed")
            from factonio import ledger
            from factonio.ledger import store
            db = ledger.ledger_path()
            before = db.read_bytes()
            self.assertEqual(ledger.append("factory", lambda _: []), [])
            self.assertEqual(len(trail.query_decisions(limit=10)), 1)
            db.chmod(0o400)
            try:
                with self.assertRaises(ledger.LedgerUnavailable):
                    ledger.append("factory", lambda _: [])
            finally:
                db.chmod(0o600)
            with mock.patch.object(store, "_connect", side_effect=OSError("disk gone")), self.assertRaises(ledger.LedgerUnavailable):
                ledger.append("factory", lambda _: [])
            self.assertEqual(db.read_bytes(), before)


class TestStoreErrorsAreStateUnknown(unittest.TestCase):
    def test_a_store_failure_is_state_unknown_and_a_request_error_is_not(self):
        from factonio import trail
        from factonio.foundation.vocabulary import StateUnknown
        from factonio.ledger import LedgerUnavailable, ledger_path

        with isolated_hermes_home():
            trail.log_decision("note", why="seed", idempotency_key="k-1")
            with self.assertRaises(trail.IdempotencyConflictError):
                trail.log_decision("note", why="other", idempotency_key="k-1")
            db = ledger_path()
            damages = ["corrupt"] + ([] if os.geteuid() == 0 else ["read-only"])  # root ignores file modes
            for damage in damages:
                with self.subTest(damage=damage):
                    raw = db.read_bytes()
                    if damage == "corrupt":
                        db.write_bytes(b"not a database" * 100)
                    else:
                        db.chmod(0o444)
                    try:
                        with self.assertRaises(LedgerUnavailable) as caught:
                            trail.log_decision("note", workstream="ws-a", why="x")
                        self.assertIsNone(trail.record_transition("note", why="best effort"))
                    finally:
                        db.chmod(0o600)
                        db.write_bytes(raw)
                    exc = caught.exception
                    self.assertIsInstance(exc, StateUnknown)
                    self.assertIsInstance(exc, LedgerUnavailable)
                    self.assertNotIsInstance(exc, ValueError)  # routes map ValueError to 422, a Trail failure to 503
                    self.assertEqual((exc.blocked_by, exc.workstream), ("state_unknown", "ws-a"))
                    problem = "corrupt" if damage == "corrupt" else "permissions"
                    self.assertIn(problem, str(exc))


class TestLedgerSeams(unittest.TestCase):
    def test_patched_ledger_path_reaches_every_reader_and_writer(self):
        from factonio import ledger, trail

        with isolated_hermes_home(fresh=True) as home:
            db = home / "other" / "ledger.db"
            with mock.patch("factonio.ledger.store.ledger_path", return_value=db):
                row = trail.log_decision("pick", workstream="w", why="testing", evidence={"pr_number": 1})
                self.assertEqual(trail.query_decisions(), [row])
                self.assertEqual(trail.summarize_trail()["total"], 1)
                self.assertEqual(trail.get_decision(row["id"]), row)
                audit = trail.audit_trail_evidence()
                self.assertEqual((audit["clean"], audit["active_inspected"]), (True, 1))
                self.assertEqual(trail.recall_decisions(query="testing")["count"], 1)
            self.assertTrue(db.is_file())
            self.assertFalse(ledger.ledger_path().exists())

    def test_the_recorded_rounds_fail_closed_on_a_non_regular_ledger(self):
        from factonio import ledger, trail

        with isolated_hermes_home() as home:
            rounds = trail.query_decisions_in_append_order
            self.assertEqual(rounds(("round.opened",), workstream=None), [])
            (home / "dir.db").mkdir()
            (home / "dangling.db").symlink_to(home / "missing-target.db")
            for name in ("dir.db", "dangling.db"):
                with self.subTest(name=name), mock.patch("factonio.ledger.store.ledger_path", return_value=home / name):
                    with self.assertRaises(ledger.LedgerUnavailable):
                        rounds(("round.opened",), workstream=None)


def _imports(path: Path) -> set[str]:
    """Resolved relative-import targets of one `trail/*.py` file (`..x` -> `x`, `.x` -> `trail.x`)."""
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.level:
            base = "trail" if node.level == 1 else ""
            mod = ".".join(p for p in (base, node.module or "") if p)
            if node.module is None:
                out.update(f"{base}.{a.name}" if base else a.name for a in node.names)
            else:
                out.add(mod)
    return out


class TestPackageLayering(unittest.TestCase):
    def test_submodules_import_only_layer0_config_and_lower_trail_modules(self):
        above_config = {"config.config", "foundation.hook_accounting", "foundation.vocabulary", "foundation.validators"}
        common_only = {"foundation.store_kanban", "foundation.vocabulary"}
        order = ["trail.common", "trail.change_diff", "trail.live_progress", "trail.reserved_rows", "trail.history",
                 "trail.reader_text", "trail.readers", "trail.audit", "trail.decisions", "trail.recall", "trail.render", "trail.pause"]
        for name in (*SUBMODULES, "readers", "reader_text"):
            deps = _imports(PLUGIN_ROOT / "src/factonio/trail" / f"{name}.py")
            internal = {d for d in deps if d.startswith("trail")}
            allowed_external = common_only if name == "common" else above_config
            if name in ("decisions", "audit", "reserved_rows", "history", "recall"):
                allowed_external = allowed_external | {"ledger"}
            if name in ("decisions", "render", "readers", "reader_text"):
                allowed_external = allowed_external | {"foundation.private_text"}
            if name == "readers":
                allowed_external = allowed_external | {"foundation.run_files"}
            if name == "decisions":
                allowed_external = allowed_external | {"ledger.reviews", "ledger.plans", "config.config.settings"}
            if name == "audit":
                allowed_external = allowed_external | {"foundation.store_kanban"}
            if name == "history":
                allowed_external = allowed_external | {"ledger.landings", "ledger.publications"}
            if name == "pause":  # board identity and archive receipts, never Trail rows
                allowed_external = allowed_external | {"ledger", "ledger.closures", "ledger.plans", "foundation.store_kanban"}
            self.assertEqual(deps - internal - allowed_external, set(), name)
            self.assertNotIn("trail", deps, f"{name} must not import the facade package")
            mine = order.index(f"trail.{name}")
            self.assertTrue(all(order.index(d) < mine for d in internal), (name, internal))

    def test_monolith_is_gone(self):
        self.assertFalse((PLUGIN_ROOT / "trail.py").exists())
        for name in SUBMODULES:
            self.assertTrue((PLUGIN_ROOT / "src/factonio/trail" / f"{name}.py").is_file(), name)


class TestStandaloneNoSite(unittest.TestCase):
    def test_trail_imports_but_refuses_unchecked_writes_under_python_dash_S(self):
        code = textwrap.dedent(
            """
            import importlib, json, sys, types
            from pathlib import Path
            root, db = sys.argv[1], Path(sys.argv[2])
            pkg = types.ModuleType("_factonio_eval_standalone")
            pkg.__path__ = [root]
            sys.modules["_factonio_eval_standalone"] = pkg
            trail = importlib.import_module("_factonio_eval_standalone.trail")
            importlib.import_module("_factonio_eval_standalone.evals.eval_skills")
            from _factonio_eval_standalone.trail import get_root_hermes_home_path, normalize_repo
            from _factonio_eval_standalone.ledger import store
            store.ledger_path = lambda: db
            try:
                trail.log_decision("standalone")
            except ValueError as exc:
                refusal = str(exc)
            else:
                raise AssertionError("the standalone process has no filter")
            print(json.dumps({
                "refusal": refusal,
                "rows": len(trail.query_decisions()),
                "facade": trail.common.facade() is trail,
                "repo": normalize_repo("Omnim-AI/Factonio"),
                "root_home": get_root_hermes_home_path is sys.modules["_factonio_eval_standalone.config.config"].get_root_hermes_home_path,
                "site": "site" in sys.modules,
                "hermes": sorted(m for m in sys.modules if m.startswith(("hermes", "yaml"))),
            }))
            """
        )
        with isolated_hermes_home():
            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            from factonio.ledger import ledger_path
            proc = subprocess.run(
                [sys.executable, "-S", "-c", code, str(PLUGIN_ROOT / "src" / "factonio"), str(ledger_path())],
                capture_output=True, text=True, timeout=60, env=env,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertIn("Hermes could not check for secrets", out["refusal"])
        self.assertEqual(out["rows"], 0)
        self.assertTrue(out["facade"])
        self.assertEqual(out["repo"], ["Omnim-AI/Factonio", "omnim-ai-factonio"])
        self.assertTrue(out["root_home"])
        self.assertFalse(out["site"])
        self.assertEqual(out["hermes"], [])


class TestAttribution(unittest.TestCase):
    PATTERNS = ("show-me-your-work", "ketchup", "/correct", "worktree-audit.sh", "side-effect liveness")

    def test_readme_credits_wave2_patterns_and_documents_trail(self):
        readme = (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8")
        ack = readme.split("## Acknowledgments", 1)[1].split("\n## ", 1)[0]
        self.assertIn("@poteto", ack)
        self.assertIn("pstack", ack)
        for pattern in self.PATTERNS:
            self.assertIn(pattern, ack)
        self.assertIn("](docs/cli-and-tools.md)", readme)
        docs = readme + (PLUGIN_ROOT / "docs" / "cli-and-tools.md").read_text(encoding="utf-8")
        self.assertIn("hermes factonio trail", docs)
        self.assertIn("factonio_log_decision", docs)
        self.assertIn("/api/plugins/factonio/trail", docs)

    def test_notices_keep_full_mit_text_and_list_wave2_patterns(self):
        notices = (PLUGIN_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for pattern in self.PATTERNS:
            self.assertIn(pattern, notices)
        for clause in (
            "Copyright (c) 2026 Lauren Tan",
            "Permission is hereby granted, free of charge, to any person obtaining a copy",
            "The above copyright notice and this permission notice shall be included in all",
            'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR',
        ):
            self.assertIn(clause, notices)


if __name__ == "__main__":
    unittest.main()
