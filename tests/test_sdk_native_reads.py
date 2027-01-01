"""What the registered native `factonio_evaluate_panel` and `factonio_evaluate_arena` declare, answer and leave behind on
real disposable stores: the fixed baseline for the Python SDK reads. ``-k`` takes ``pin_panel`` and ``pin_arena``.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests import host_probe
from tests._env import isolated_hermes_home
from tests._harness_fixtures import _git
from tests._mechanical_verify import start_legacy_gate_stub, stop_legacy_gate_stub
from tests._repo_fixtures import TWO_VENDORS, _complete, _register, _tools, definition

setUpModule, tearDownModule = start_legacy_gate_stub, stop_legacy_gate_stub

HEAD = "a" * 40
DATA = ".hermes/plugin-data/factonio"
DECISIONS, SNAPSHOTS = f"{DATA}/trail.db:decisions", f"{DATA}/trail.db:metric_snapshots"
SUMMARIES, SUMMARIES_LOCK = f"{DATA}/summaries.db:summaries", f"{DATA}/summaries.db.lock"
JOBS, EVENTS = "background jobs", "listener events"

PANEL_SCHEMA = {
    "name": "factonio_evaluate_panel",
    "description": (
        "Aggregate a rigor='high' Verification Panel's lanes (read-only from Kanban) into a fail-closed consensus: any "
        "reject -> reject, any inconclusive -> inconclusive, unfinished lanes -> pending, pass only when every lane "
        "passed, Behavior Check included, with Code Checks across >= 2 vendor families. Returns merge_allowed, "
        "per-Verdict lanes, disagreement_summary and aggregated findings, and records terminal consensus in the "
        "Decision Trail (trail.db)."),
    "parameters": {"type": "object", "properties": {
        "panel_id": {"type": "string", "description": "Panel id (vp_...) from factonio_spawn_verify."},
        "workstream": {"type": "string",
                       "description": "Workstream (latest Verification Panel when panel_id is omitted)."},
        "change_id": {"type": "integer",
                      "description": "Change number (latest Verification Panel when panel_id is omitted)."},
        "branch": {"type": "string", "description": "Local branch target filter (latest local-branch Verification Panel "
                                                    "when panel_id is omitted)."},
        "record": {"type": "boolean", "default": True,
                   "description": "Record a terminal consensus as verify_panel_consensus in trail.db."}}}}
ARENA_SCHEMA = {
    "name": "factonio_evaluate_arena",
    "description": (
        "Read-only arena progress from kanban.db and the candidate directories: per-candidate Card status and artifact "
        "size, judge status, status, ready_for_synthesis, synthesized and canonical_artifact_exists. spawn_judge=true "
        "creates the dependent judge Card when none exists."),
    "parameters": {"type": "object", "properties": {
        "arena_id": {"type": "string", "description": "Arena id (ar_...) from factonio_spawn_arena."},
        "workstream": {"type": "string", "description": "Workstream (latest arena when arena_id is omitted)."},
        "spawn_judge": {"type": "boolean", "default": False, "description": "Create the judge Card if missing."},
        "judge_model": {
            "anyOf": [
                {"type": "string", "description": "'provider/model' or 'model'."},
                {"type": "object", "required": ["model"], "properties": {
                    "provider": {"type": "string"}, "model": {"type": "string"}, "label": {"type": "string"},
                    "reasoning_effort": {
                        "type": "string",
                        "enum": ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"],
                        "description": "Thinking effort for this member's Card (unset = worker profile default)."}}}],
            "description": "spawn_judge: judge model override."},
        "strict_cross_vendor": {
            "type": "boolean", "default": False,
            "description": "spawn_judge: fail closed unless the judge is from a vendor family no candidate uses."}}}}

# In every expected value `<name>` stands for an id or path the fixture created (`_Case.bound`).
CHANGE_11 = {"repo": "acme/svc", "number": 11, "head_sha": HEAD}
CHANGE_12 = {"repo": "acme/svc", "number": 12, "head_sha": HEAD}
BRANCH = {"repo": "acme/svc", "branch": "feat", "base_branch": "main", "head_sha": HEAD}
FINDING = {"severity": "blocking", "issue": "No auth check"}
DISAGREEMENT = (
    "Panel lanes disagree -- pass: verify-code/anthropic (<split-a>), verify-behavior/unknown (<split-b>); reject: "
    "verify-code/openai (<split-o>). Dissenting evidence: [verify-code/openai (<split-o>)] finding: No auth check; "
    "[verify-code/openai (<split-o>)] limit: load not run.")
UNRECORDED = {"recorded": False, "decision_id": None, "metrics_snapshot_id": None}


def _lanes(panel: str, seq: int, verdicts: tuple[Any, Any, Any], **shared: Any) -> list[dict[str, Any]]:
    """The three lanes of one spawned panel; a rejecting one reports `FINDING` and one limit."""
    lanes = []
    shared["created_at"] = float(shared["created_at"])
    for offset, (key, phase, vendor, model) in enumerate((
            ("a", "code", "anthropic", "claude-opus-4-6"), ("o", "code", "openai", "gpt-5"),
            ("b", "behavior", None, None))):
        verdict = verdicts[offset]
        lanes.append({
            "task_id": f"<{panel}-{key}>", "title": f"{phase.title()} Check",
            "phase": f"verify-{phase}", "status": "done" if verdict else "pending", "verdict": verdict, "vendor": vendor,
            "model": model, "findings": [FINDING] if verdict == "reject" else [],
            "disclosed_limits": ["load not run"] if verdict == "reject" else [], "seq": seq + 2, "unit": None,
            "bucket": verdict, "complete": bool(verdict), "label": f"verify-{phase}/{vendor or 'unknown'} (<{panel}-{key}>)",
            **shared})
    return lanes


COMMON = {"ok": True, "workstream": "ws-p", "local_target": None, "unit": None, "lane_count": 3, "completed_count": 3,
          "vendors": ["anthropic", "openai"], "distinct_vendor_count": 2, "expected_lane_count": 3,
          "missing_lane_ids": [], "other_panel_ids": [], **UNRECORDED}
PASSED = {
    **COMMON, "panel_id": "<passed>", "pr": CHANGE_11, "created_at": 100.0, "seq": 3, "consensus": "pass",
    "merge_allowed": True, "reason": "all 3 lanes passed across 2 vendor families",
    "verdicts": {"pass": ["verify-code/anthropic (<passed-a>)", "verify-code/openai (<passed-o>)",
                          "verify-behavior/unknown (<passed-b>)"], "reject": [], "inconclusive": [], "pending": []},
    "has_disagreement": False, "disagreement_summary": None, "findings": [], "disclosed_limits": [],
    "lanes": _lanes("passed", 1, ("pass", "pass", "pass"), workstream="ws-p", pr=CHANGE_11, local_target=None,
                    created_at=100)}
SPLIT = {
    **COMMON, "panel_id": "<split>", "pr": CHANGE_12, "created_at": 200.0, "seq": 6, "consensus": "reject",
    "merge_allowed": False, "reason": "1 lane(s) rejected",
    "verdicts": {"pass": ["verify-code/anthropic (<split-a>)", "verify-behavior/unknown (<split-b>)"],
                 "reject": ["verify-code/openai (<split-o>)"], "inconclusive": [], "pending": []},
    "has_disagreement": True, "disagreement_summary": DISAGREEMENT,
    "findings": [{"lane": "verify-code/openai (<split-o>)", "vendor": "openai", "phase": "verify-code",
                  "item": FINDING}],
    "disclosed_limits": [{"lane": "verify-code/openai (<split-o>)", "vendor": "openai", "phase": "verify-code",
                          "item": "load not run"}],
    "lanes": _lanes("split", 4, ("pass", "reject", "pass"), workstream="ws-p", pr=CHANGE_12, local_target=None,
                    created_at=200)}
PENDING = {
    **COMMON, "panel_id": "<pending>", "workstream": "ws-l", "pr": None, "local_target": BRANCH, "created_at": 300.0,
    "seq": 9, "consensus": "pending", "merge_allowed": False, "reason": "3 lane(s) still pending", "completed_count": 0,
    "verdicts": {"pass": [], "reject": [], "inconclusive": [], "pending": [
        "verify-code/anthropic (<pending-a>)", "verify-code/openai (<pending-o>)",
        "verify-behavior/unknown (<pending-b>)"]},
    "has_disagreement": False, "disagreement_summary": None, "findings": [], "disclosed_limits": [],
    "lanes": _lanes("pending", 7, (None, None, None), workstream="ws-l", pr=None, local_target=BRANCH, created_at=300)}


def _candidate(arena: str, slot: str, model: str, status: str, size: int) -> dict[str, Any]:
    return {"slot": slot, "vendor": slot[3:], "model": model, "task_id": f"<{arena}-{slot}>", "status": status,
            "artifact": {"path": f"<runs>/ws-a/arena/<{arena}>/candidates/{slot}/definition.json", "exists": size > 0,
                         "size_bytes": size},
            "artifact_ready": size > 0, "holdout_files": 0}


ARENA = {"ok": True, "workstream": "ws-a", "repo": "acme/svc", "target": "define", "synthesized": False,
         "canonical_artifact_exists": False,
         "canonical_artifact": {"path": "<runs>/ws-a/definition.json", "exists": False, "size_bytes": 0},
         "spawned_judge": False}
CANDIDATE = json.dumps(definition("retry")).encode()
JUDGING = {
    **ARENA, "arena_id": "<judged>", "status": "judging", "ready_for_synthesis": True, "advisories": [],
    "candidates": [_candidate("judged", "c1-anthropic", "anthropic/claude-opus-4-6", "done", len(CANDIDATE)),
                   _candidate("judged", "c2-openai", "openai/gpt-5", "done", len(CANDIDATE))],
    "judge": {"task_id": "<judge>", "status": "ready", "vendor": "google", "model": "google/gemini-2.5-pro",
              "cross_vendor": True},
    "manifest_path": "<runs>/ws-a/arena/<judged>/manifest.json"}
MISSING_DEFINITION = {
    **JUDGING, "status": "needs_attention", "ready_for_synthesis": False,
    "candidates": [JUDGING["candidates"][0], _candidate("judged", "c2-openai", "openai/gpt-5", "done", 0)],
    "advisories": ["Candidate c2-openai is done but its artifact "
                   "<runs>/ws-a/arena/<judged>/candidates/c2-openai/definition.json is missing or empty."]}
UNJUDGED = {
    **ARENA, "arena_id": "<open>", "status": "needs_attention", "ready_for_synthesis": False, "judge": None,
    "candidates": [_candidate("open", "c1-anthropic", "anthropic/claude-opus-4-6", "failed", 0),
                   _candidate("open", "c2-openai", "openai/gpt-5", "ready", 0)],
    "manifest_path": "<runs>/ws-a/arena/<open>/manifest.json",
    "advisories": ["Candidate c1-anthropic card <open-c1-anthropic> ended failed; re-run or replace it before synthesis."]}
_PRIVATE = ("ok", "canonical_artifact", "spawned_judge", "manifest_path")


def _event(reply: dict[str, Any], created_at: int) -> dict[str, Any]:
    """What a listener hears of ``reply``: no path, no file count, plus the Arena's title, Repository and time."""
    public = {key: value for key, value in reply.items() if key not in _PRIVATE}
    candidates = [{key: value for key, value in c.items() if key not in ("artifact", "holdout_files")}
                  for c in reply["candidates"]]
    return {**public, "candidates": candidates, "title": "Retry policy", "created_at": created_at,
            "repo_slug": "acme-svc"}


class _Case(unittest.TestCase):
    """A disposable home with summaries configured, one tool's registered handler, and everything a call changes."""

    TOOL = ""

    def setUp(self) -> None:
        self.home = self.enterContext(isolated_hermes_home(stores=True))
        self.names = {"runs": str(self.home / "plugin-data" / "factonio" / "runs")}
        self.events: list[Any] = []
        self.repo = _register(self.home, git_repo=True, specs=("ws-p", "ws-l"))
        self.build()
        # Last, so building the fixture queues no summary. The drainer would call a model: only its starts are counted.
        self.drainer = self.enterContext(mock.patch("factonio.summaries.worker.kick_drainer"))
        (self.home / "config.yaml").write_text(
            "auxiliary:\n  factonio_summary:\n    provider: openrouter\n    model: cheap-1\n", encoding="utf-8")
        from factonio.config.config import resolve_explicit_summary_model

        self.assertEqual((resolve_explicit_summary_model("acme-svc") or {}).get("model"), "cheap-1")
        self.tool = _tools()[self.TOOL]

    def build(self) -> None:
        raise NotImplementedError

    def sql(self, statement: str, *values: Any) -> None:
        with contextlib.closing(sqlite3.connect(self.home / "kanban.db")) as conn, conn:
            conn.execute(statement, values)

    def bound(self, expected: Any) -> Any:
        return host_probe.renamed(expected, self.names.items())

    def stored(self) -> dict[str, list[Any]]:
        """Every row of every table and every other file's digest under the home, but SQLite's transient sidecars."""
        found: dict[str, list[Any]] = {}
        for name, path in host_probe.files(self.home.parent, ("-wal", "-shm")):
            found.update(self._tables(name, path) if path.suffix == ".db" else {name: [host_probe.digest(path)]})
        return found

    @staticmethod
    def _tables(name: str, path: Path) -> dict[str, list[Any]]:
        return {f"{name}:{table}": [dict(row) for row in rows] for table, rows in host_probe.tables(path, sqlite3.Row).items()}

    def call(self, args: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """The decoded reply and what the call added anywhere; it may alter or remove nothing, nor start a process."""
        before = self.stored()
        self.drainer.reset_mock()
        self.events.clear()
        with mock.patch("subprocess.Popen", side_effect=AssertionError("an evaluation started a process")) as process:
            text = self.tool["handler"](args, session_id="sess_a")
        process.assert_not_called()
        after = self.stored()
        self.assertEqual({key: after.get(key, [])[:len(rows)] for key, rows in before.items()}, before)
        added: dict[str, Any] = {key: rows[len(before.get(key, [])):] for key, rows in after.items()
                                 if rows != before.get(key)}
        if self.drainer.call_count:
            added[JOBS] = self.drainer.call_count
        if self.events:
            added[EVENTS] = list(self.events)
        self.assertIsInstance(text, str)
        return json.loads(text), added

    def same(self, actual: Any, expected: Any) -> None:
        """Equal in value and in JSON type (``1``, ``1.0`` and ``true`` differ)."""
        expected = self.bound(expected)
        self.assertEqual(actual, expected)
        self.assertEqual(json.dumps(actual, sort_keys=True), json.dumps(expected, sort_keys=True))

    def refused(self, cases: list[tuple[dict[str, Any], dict[str, Any]]]) -> None:
        for args, expected in cases:
            with self.subTest(args=args):
                reply, added = self.call(self.bound(args))
                self.same(reply, {"ok": False, **expected})
                self.assertEqual(added, {})


class TestPanel(_Case):
    TOOL = "factonio_evaluate_panel"

    def build(self) -> None:
        _git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self._panel("passed", 100, "ws-p", 11)
        self._panel("split", 200, "ws-p", 12)
        self._panel("pending", 300, "ws-l", None, branch="feat", base_branch="main", head_sha=HEAD)
        from tests._repo_fixtures import seed_check
        for lane in ("passed-a", "passed-o", "passed-b", "split-a", "split-b"):
            seed_check("ws-p", self.names[lane], "pass")
            _complete(self.names[lane], "pass")
        seed_check("ws-p", self.names["split-o"], "reject", findings=[FINDING], disclosed_limits=["load not run"])
        _complete(self.names["split-o"], "reject", findings=[FINDING], disclosed_limits=["load not run"])

    def _panel(self, name: str, created_at: int, workstream: str, change: Any, **target: Any) -> None:
        from factonio.orchestrator import spawn_verification_pair

        from datetime import datetime, timezone
        from factonio.foundation.vocabulary import iso
        at = iso(datetime.fromtimestamp(created_at, timezone.utc))
        with mock.patch("factonio.ledger.store.now_iso", return_value=at):
            spawned = spawn_verification_pair("acme/svc", workstream, change, rigor="high", panel_models=TWO_VENDORS, **target)
        self.names[name] = spawned["panel"]["panel_id"]
        for key, card in zip("aob", spawned["spawned_cards"], strict=True):
            self.names[f"{name}-{key}"] = card
            self.sql("UPDATE tasks SET created_at = ? WHERE id = ?", created_at, card)

    def test_pin_panel_registered_contract(self) -> None:
        self.assertEqual(self.tool["toolset"], "factonio")
        self.same(self.tool["schema"], PANEL_SCHEMA)

    def test_pin_panel_selection_without_record_answers_whole_and_changes_nothing(self) -> None:
        with_older = {**SPLIT, "other_panel_ids": ["<passed>"]}
        cases: list[tuple[dict[str, Any], dict[str, Any]]] = [
            ({"panel_id": "<split>"}, SPLIT), ({"panel_id": " <split> "}, SPLIT),
            ({"panel_id": "<split>", "workstream": "ws-p", "change_id": 12}, SPLIT),
            ({"workstream": "ws-p"}, with_older), ({"workstream": "ws-p", "change_id": 12}, SPLIT),
            ({"change_id": 11}, PASSED), ({"change_id": "11"}, PASSED), ({"panel_id": "", "change_id": 11}, PASSED),
            ({"branch": "feat"}, PENDING), ({"branch": " feat ", "workstream": "ws-l"}, PENDING)]
        for args, expected in cases:
            for record in (False, None, 0):  # native reads any falsy value as false
                with self.subTest(args=args, record=record):
                    reply, added = self.call(self.bound({**args, "record": record}))
                    self.same(reply, expected)
                    self.assertEqual(added, {})

    def test_pin_panel_split_records_once_by_default_and_never_on_explicit_false(self) -> None:
        silent = self.call(self.bound({"panel_id": "<split>", "record": False}))
        self.same(silent[0], SPLIT)
        self.assertEqual(silent[1], {})
        reply, added = self.call(self.bound({"panel_id": "<split>"}))
        self.assertEqual(set(added), {DECISIONS, SNAPSHOTS, SUMMARIES, SUMMARIES_LOCK, JOBS})
        (decision,), (snapshot,), (summary,) = added[DECISIONS], added[SNAPSHOTS], added[SUMMARIES]
        self.same(reply, {**SPLIT, "recorded": True, "decision_id": decision["id"],
                          "metrics_snapshot_id": snapshot["id"]})
        self._recorded(decision, snapshot)
        self._queued(summary)
        self.assertEqual(added[JOBS], 1)
        for args in ({}, {"record": True}, {"record": "false"}):  # native reads any truthy value as true
            with self.subTest(again=args):
                reply, added = self.call(self.bound({"panel_id": "<split>", **args}))
                self.same(reply, {**SPLIT, "decision_id": decision["id"]})
                self.assertEqual(added, {JOBS: 1})
        self.assertEqual(self.call(self.bound({"panel_id": "<split>", "record": False})), silent)

    def _recorded(self, decision: dict[str, Any], snapshot: dict[str, Any]) -> None:
        lanes = [{key: lane[key] for key in ("task_id", "phase", "vendor", "model", "status", "verdict")}
                 for lane in SPLIT["lanes"]]
        fingerprint = sorted(self.bound([["<split-a>", "pass"], ["<split-o>", "reject"], ["<split-b>", "pass"]]))
        self.same({**decision, "evidence_json": json.loads(decision["evidence_json"])}, {
            "id": decision["id"], "ts": decision["ts"], "workstream": "ws-p", "repo_slug": "acme-svc", "phase": "verify",
            "card_id": "", "actor": "orchestrator", "decision": "verify_panel_consensus", "why": DISAGREEMENT,
            "result": "reject", "supersedes_id": None, "evidence_json": {
                "panel_id": "<split>", "pr_number": 12, "vendors": ["anthropic", "openai"], "lanes": lanes,
                "lane_fingerprint": fingerprint, "merge_allowed": False, "has_disagreement": True,
                "disagreement_summary": DISAGREEMENT}})
        payload = json.loads(snapshot["payload_json"])
        self.assertEqual([snapshot[key] for key in ("source", "range_key", "repo_slug", "workstream")],
                         ["panel_consensus", "all", "acme-svc", "ws-p"])
        self.same(payload["extra"], {"panel_id": "<split>", "consensus": "reject", "pr_number": 12, "branch": None,
                                     "has_disagreement": True, "decision_id": decision["id"]})
        self.same(payload["metrics"]["verification_panels"],
                  {"total": 3, "pass": 1, "reject": 1, "inconclusive": 0, "pending": 1, "disagreements": 1})

    def _queued(self, summary: dict[str, Any]) -> None:
        self.same([summary[key] for key in ("kind", "entity_key", "repo_slug", "status", "output_json", "attempts")],
                  ["panel_disagreement", "<split>", "acme/svc", "pending", None, 0])
        self.same(json.loads(summary["input_json"]), {"kind": "panel_disagreement", "fields": {
            "consensus": "reject", "reason": "1 lane(s) rejected", "disagreement": DISAGREEMENT,
            "vendors": ["anthropic", "openai"], "pr_number": 12, "branch": None}})

    def test_pin_panel_default_record_follows_the_consensus(self) -> None:
        reply, added = self.call({"change_id": 11})  # agreed: recorded, with nothing to summarize
        self.assertEqual(set(added), {DECISIONS, SNAPSHOTS})
        self.same(reply, {**PASSED, "recorded": True, "decision_id": added[DECISIONS][0]["id"],
                          "metrics_snapshot_id": added[SNAPSHOTS][0]["id"]})
        reply, added = self.call({"branch": "feat"})  # unfinished: nothing to record
        self.same(reply, PENDING)
        self.assertEqual(added, {})

    def test_pin_panel_errors_answer_whole_and_change_nothing(self) -> None:
        nothing = "Pass panel_id, or workstream, pr_number and/or branch, to select a verification panel."
        both = "Pass either pr_number or branch to select a verification panel, not both."

        def absent(target: str, panel_id: Any = None) -> dict[str, Any]:
            return {"error": f"No verification panel found for {target}.", "panel_id": panel_id}

        self.refused([
            ({}, {"error": nothing}), ({"record": False}, {"error": nothing}),
            ({"panel_id": " ", "workstream": ""}, {"error": nothing}),
            ({"panel_id": "vp_0000000000"}, absent("vp_0000000000", "vp_0000000000")),
            ({"workstream": "ws-x"}, absent("workstream=ws-x")), ({"workstream": " ws-p"}, absent("workstream= ws-p")),
            ({"change_id": 13}, absent("pr=13")), ({"branch": "main"}, absent("branch=main")),
            ({"workstream": "ws-l", "change_id": 12}, absent("workstream=ws-l, pr=12")),
            ({"workstream": "ws-p", "branch": "feat"}, absent("workstream=ws-p, branch=feat")),
            *(({"panel_id": "<split>", **other}, absent("<split>", "<split>"))
              for other in ({"workstream": "ws-l"}, {"change_id": 11}, {"branch": "feat"})),
            ({"branch": "feat", "change_id": 12}, {"error": both}),
            ({"panel_id": "<split>", "branch": "feat", "change_id": 12}, {"error": both}),
            ({"branch": " "}, {"error": "branch must be a non-empty branch name; got ' '"}),
            ({"branch": 7}, {"error": "branch must be a non-empty branch name; got 7"}),
            ({"change_id": True}, {"error": "change_id must be an integer, not a boolean"}),
            ({"change_id": 12.0}, {"error": "change_id must be an integer"}),
            ({"change_id": 0}, {"error": "change_id must be >= 1"}),
            ({"pr_number": 12}, {"error": "pr_number is no longer accepted: pass change_id."})])


class TestArena(_Case):
    TOOL = "factonio_evaluate_arena"

    def build(self) -> None:
        self._arena("judged", 100, auto_judge=True)
        self._arena("open", 200, auto_judge=False)
        for slot in ("c1-anthropic", "c2-openai"):
            (self._dir("judged") / "candidates" / slot / "definition.json").write_bytes(CANDIDATE)
            _complete(self.names[f"judged-{slot}"], None)
        self.sql("UPDATE tasks SET status = 'failed' WHERE id = ?", self.names["open-c1-anthropic"])
        from factonio.arena.arena import add_evaluate_listener
        from factonio.foundation.host_bindings import ARENA_EVALUATE_LISTENERS
        from factonio.runtime.summary_hooks import on_arena_evaluated

        self.addCleanup(ARENA_EVALUATE_LISTENERS.__setitem__, slice(None), list(ARENA_EVALUATE_LISTENERS))
        ARENA_EVALUATE_LISTENERS.clear()
        add_evaluate_listener(self._listen)
        add_evaluate_listener(on_arena_evaluated)  # the listener the plugin itself registers

    def _listen(self, event: dict[str, Any]) -> None:
        self.events.append(json.loads(json.dumps(event)))

    def _dir(self, name: str) -> Path:
        return Path(self.names["runs"]) / "ws-a" / "arena" / self.names[name]

    def _arena(self, name: str, created_at: int, *, auto_judge: bool) -> None:
        from factonio.arena.arena import spawn_arena

        spawned = spawn_arena("acme/svc", "ws-a", "Design the webhook retry policy.", title="Retry policy",
                              candidate_models=TWO_VENDORS, judge_model="google/gemini-2.5-pro", auto_judge=auto_judge)
        self.names[name] = spawned["arena_id"]
        self.names.update({f"{name}-{c['slot']}": c["task_id"] for c in spawned["candidates"]})
        if auto_judge:
            self.names["judge"] = spawned["judge_task_id"]
        path = self._dir(name) / "manifest.json"
        manifest = {**json.loads(path.read_text(encoding="utf-8")), "created_at_ns": created_at * 10**9}
        path.write_text(json.dumps(manifest), encoding="utf-8")

    def test_pin_arena_registered_contract(self) -> None:
        self.assertEqual(self.tool["toolset"], "factonio")
        self.same(self.tool["schema"], ARENA_SCHEMA)

    def test_pin_arena_ordinary_inspection_notifies_and_creates_no_judge(self) -> None:
        reply, added = self.call({"workstream": "ws-a"})
        self.same(reply, UNJUDGED)
        self.assertEqual(set(added), {EVENTS, SUMMARIES, SUMMARIES_LOCK, JOBS})  # no Card, manifest or Trail change
        self.same(added[EVENTS], [_event(UNJUDGED, 200)])
        summary, = added[SUMMARIES]
        self.same([summary[key] for key in ("kind", "entity_key", "repo_slug", "status", "output_json", "attempts")],
                  ["card_attention", "<open-c1-anthropic>", "acme-svc", "pending", None, 0])
        self.same(json.loads(summary["input_json"]), {"kind": "card_attention", "fields": {
            "event": "arena_needs_attention", "title": "Retry policy", "phase": "define", "role": "arena candidate",
            "status": "failed", "arena_status": "needs_attention", "advisories": UNJUDGED["advisories"]}})
        self.assertEqual(added[JOBS], 1)

    def test_pin_arena_selection_answers_whole_and_notifies_on_every_read(self) -> None:
        self.call({"workstream": "ws-a"})  # queues the one summary the reads below would repeat
        cases: list[dict[str, Any]] = [
            {"workstream": "ws-a"}, {"arena_id": "<open>"}, {"arena_id": "<open>", "workstream": "ws-a"},
            {"arena_id": "", "workstream": "ws-a"}, {"workstream": "ws-a", "spawn_judge": False},
            {"workstream": "ws-a", "spawn_judge": None},
            {"arena_id": "<open>", "judge_model": "google/gemini-2.5-pro", "strict_cross_vendor": True}]
        for args in cases:
            with self.subTest(args=args):
                reply, added = self.call(self.bound(args))
                self.same(reply, UNJUDGED)
                self.same(added, {EVENTS: [_event(UNJUDGED, 200)], JOBS: 1})
        reply, added = self.call(self.bound({"arena_id": "<judged>"}))
        self.same(reply, JUDGING)
        self.same(added, {EVENTS: [_event(JUDGING, 100)]})

    def test_pin_arena_only_names_the_done_candidate_without_a_definition(self) -> None:
        args = self.bound({"arena_id": "<judged>"})
        folder = self._dir("judged") / "candidates" / "c2-openai"
        (folder / "definition.json").unlink()
        reply, _ = self.call(args)
        self.same(reply, MISSING_DEFINITION)
        (folder / "definition.json").write_bytes(CANDIDATE)
        self.same(self.call(args)[0], JUDGING)

    def test_pin_arena_errors_answer_whole_and_notify_nobody(self) -> None:
        broken = self._dir("open").with_name("ar_00000000ff") / "manifest.json"
        broken.parent.mkdir()
        broken.write_text("{", encoding="utf-8")
        slug = {"error": "workstream must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ (no '..')."}
        nothing = {"error": "Pass arena_id and/or workstream to select an arena.", "arena_id": None}
        self.refused([
            ({}, nothing), ({"arena_id": "", "workstream": None}, nothing), ({"spawn_judge": False}, nothing),
            ({"arena_id": "ar_0000000000"}, {"error": "No arena found for ar_0000000000.", "arena_id": "ar_0000000000"}),
            ({"arena_id": "<open>", "workstream": "ws-p"}, {"error": "No arena found for <open>.", "arena_id": "<open>"}),
            ({"workstream": "ws-x"}, {"error": "No arena found for workstream=ws-x.", "arena_id": None}),
            ({"arena_id": "ar_00000000ff"}, {
                "error": "Arena manifest unreadable: <runs>/ws-a/arena/ar_00000000ff/manifest.json",
                "arena_id": "ar_00000000ff"}),
            ({"arena_id": "../x"}, {"error": "Invalid arena_id '../x' (expected ar_<hex>)."}),
            ({"arena_id": " <open>"}, {"error": "Invalid arena_id ' <open>' (expected ar_<hex>)."}),
            ({"arena_id": 7}, {"error": "Invalid arena_id 7 (expected ar_<hex>)."}),
            ({"workstream": " ws-a"}, slug), ({"workstream": 7}, slug)])


if __name__ == "__main__":
    unittest.main()
