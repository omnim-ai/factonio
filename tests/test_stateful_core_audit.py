"""Advisory stateful-core `formal_spec` gap detection (`harness audit` `stateful_core` schema v1): the pure
eligibility / signal / report core on in-memory inputs, then the read-only shell end to end on real git repos."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _formal, _git, _harnessed_repo, _write, approve_test_repo, harness_cli

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import loosening as hl
from factonio.harness import stateful_core as sc

PY_FSM = (
    "import enum\n"
    "\n"
    "class JobState(enum.Enum):\n"
    "    IDLE = 1\n"
    "    RUNNING = 2\n"
    "    SECRET_SOURCE_MARKER = 3\n"
    "\n"
    "TRANSITIONS = {JobState.IDLE: JobState.RUNNING}\n"
    "\n"
    "def transition(state, event):\n"
    "    return TRANSITIONS[state]\n"
)
PY_SIGNALS = [{"signal": "path_token", "line": None}, {"signal": "state_type", "line": 3},
              {"signal": "transition_table", "line": 8}, {"signal": "transition_fn", "line": 10}]
TS_FSM = (
    "export enum OrderStatus { Open, Closed }\n"
    "export const orderTransitions: Record<string, string[]> = {};\n"
    "export function nextState(s: OrderStatus): OrderStatus {\n  return s;\n}\n"
)
GO_FSM = (
    "package conn\n\ntype ConnState int\n\n"
    "var connTransitions = map[ConnState]ConnState{}\n\n"
    "func (c *Conn) SetState(s ConnState) {}\n"
)
RS_FSM = (
    "pub enum TaskPhase { Queued, Done }\n\n"
    "static TASK_TRANSITIONS: [(u8, u8); 1] = [(0, 1)];\n\n"
    "pub fn advance_state(p: TaskPhase) -> TaskPhase { p }\n"
)


def _report(texts: dict[str, str], **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"formal_hooks": [], "waivers": [], "unhonored": [], "scanned": len(texts),
                            "truncated": False}
    return sc.stateful_core_report(texts, **{**args, **kw})


class TestStatefulStack(unittest.TestCase):
    def test_eligible_suffixes_map_to_the_top_four_stacks(self) -> None:
        for path, stack in {"src/a.py": "python", "a.js": "js_ts", "a.mjs": "js_ts", "a.cjs": "js_ts",
                            "a.ts": "js_ts", "a.mts": "js_ts", "a.cts": "js_ts", "cmd/a.go": "go",
                            "crates/x/src/a.rs": "rust"}.items():
            with self.subTest(path=path):
                self.assertEqual(sc.stateful_stack(path), stack)

    def test_excluded_paths_are_ineligible(self) -> None:
        for path in ("ui/View.tsx", "ui/View.jsx", "types/x.d.ts", "README.md", "a.rb", ".hidden/a.py", "src/.a.py",
                     "tests/a.py", "pkg/test/a.go", "src/__tests__/a.ts", "spec/a.ts", "specs/a.ts", "testdata/a.go",
                     "fixtures/a.py", "examples/a.rs", "example/a.rs", "e2e/a.ts", "benches/a.rs", "bench/a.go",
                     "vendor/a.go", "third_party/a.py", "node_modules/x/a.js", "dist/a.js", "build/a.py",
                     "target/a.rs", "docs/a.py", "venv/a.py", "__pycache__/a.py", "coverage/a.js",
                     "src/test_a.py", "src/a_test.py", "src/conftest.py", "pkg/a_test.go", "src/a.test.ts",
                     "src/a.spec.mjs", "src/a.generated.ts", "src/a.generated.rs", "src/a_pb2.py", "pkg/a.pb.go",
                     "src//a.py", "src/"):
            with self.subTest(path=path):
                self.assertIsNone(sc.stateful_stack(path))

    def test_regenerable_dirs_are_ineligible(self) -> None:
        self.assertIsNone(sc.stateful_stack("gen/a.py", regenerable_dirs=["gen"]))
        self.assertIsNone(sc.stateful_stack("web/out/a.ts", regenerable_dirs=["web/out"]))
        self.assertEqual(sc.stateful_stack("src/gen/a.py", regenerable_dirs=["web/gen"]), "python")


class TestStatefulSignals(unittest.TestCase):
    def test_path_tokens_are_whole_words(self) -> None:
        for path in ("src/job_fsm.py", "raft/log.go", "src/StateMachine.ts", "src/state_machine.rs",
                     "pkg/lock/table.go", "src/TrailLedger.ts", "lifecycle.py", "src/workflowEngine.ts"):
            with self.subTest(path=path):
                self.assertTrue(sc.has_path_token(path))
        for path in ("tokio/time/clock.rs", "chain/blockchain.go", "src/statement.py", "src/unlocked.ts",
                     "src/machine_state.py", "src/stateful.py"):
            with self.subTest(path=path):
                self.assertFalse(sc.has_path_token(path))

    def test_python_signals_in_fixed_order_with_one_based_lines(self) -> None:
        self.assertEqual(sc.stateful_signals("src/job_fsm.py", "python", PY_FSM), PY_SIGNALS)
        self.assertTrue(sc.stateful_flagged(PY_SIGNALS))

    def test_each_stack_detects_its_idioms(self) -> None:
        for path, stack, text, expected in (
            ("src/order.ts", "js_ts", TS_FSM, [("state_type", 1), ("transition_table", 2), ("transition_fn", 3)]),
            ("pkg/conn.go", "go", GO_FSM, [("state_type", 3), ("transition_table", 5), ("transition_fn", 7)]),
            ("src/task.rs", "rust", RS_FSM, [("state_type", 1), ("transition_table", 3), ("transition_fn", 5)]),
        ):
            with self.subTest(stack=stack):
                signals = sc.stateful_signals(path, stack, text)
                self.assertEqual([(s["signal"], s["line"]) for s in signals], expected)
                self.assertTrue(sc.stateful_flagged(signals))

    def test_more_idioms(self) -> None:
        cases = (
            ("python", "class Phase(str, Enum):\n", "state_type"),
            ("python", "    _ALLOWED_TRANSITIONS: dict[str, str] = {}\n", "transition_table"),
            ("python", "async def transition_to(self):\n", "transition_fn"),
            ("js_ts", "type JobState = 'a' | 'b';\n", "state_type"),
            ("js_ts", "const enum Stage { A }\n", "state_type"),
            ("js_ts", "export const applyEvent = (s, e) => s;\n", "transition_fn"),
            ("js_ts", "  async changeState(next: S): Promise<void> {\n", "transition_fn"),
            ("go", "type RunStatus string\n", "state_type"),
            ("go", "\ttransitions := map[string]string{}\n", "transition_table"),
            ("go", "func TransitionTo(s int) {}\n", "transition_fn"),
            ("go", "func NextState() {}\n", "transition_fn"),
            ("rust", "    let mut transitions = Vec::new();\n", "transition_table"),
            ("rust", "pub(crate) async fn next_state(&self) {}\n", "transition_fn"),
        )
        for stack, text, kind in cases:
            with self.subTest(text=text):
                self.assertEqual([s["signal"] for s in sc.stateful_signals("x/a", stack, text)], [kind])

    def test_crlf_cr_and_go_terminators_keep_signals_and_lines(self) -> None:
        for path, stack, text in (("src/job_fsm.py", "python", PY_FSM), ("src/order.ts", "js_ts", TS_FSM),
                                  ("pkg/conn.go", "go", GO_FSM), ("src/task.rs", "rust", RS_FSM)):
            expected = sc.stateful_signals(path, stack, text)
            for newline in ("\r\n", "\r"):
                with self.subTest(stack=stack, newline=newline):
                    self.assertEqual(sc.stateful_signals(path, stack, text.replace("\n", newline)), expected)
        go_lf = "package job\n\ntype JobState int\n\nfunc NextState(s JobState) JobState { return s }\n"
        expected = [{"signal": "state_type", "line": 3}, {"signal": "transition_fn", "line": 5}]
        variants = {"lf": go_lf, "crlf": go_lf.replace("\n", "\r\n"),
                    "semicolon": go_lf.replace("int\n", "int;\n"), "semicolon_crlf": go_lf.replace("int\n", "int;\r\n"),
                    "block_comment": go_lf.replace("int\n", "int /* kinds */\n"),
                    "line_comment": go_lf.replace("int\n", "int\t// kinds\n")}
        for name, text in variants.items():
            with self.subTest(variant=name):
                self.assertEqual(sc.stateful_signals("pkg/job.go", "go", text), expected)
                self.assertEqual([g["path"] for g in _report({"pkg/job.go": text})["gaps"]], ["pkg/job.go"])
        for decl in ("type JobState intHelper", "type JobState int8x;", "type JobState stringer\r"):
            with self.subTest(decl=decl):
                text = go_lf.replace("type JobState int", decl)
                self.assertEqual([s["signal"] for s in sc.stateful_signals("pkg/job.go", "go", text)],
                                 ["transition_fn"])
                self.assertEqual(_report({"pkg/job.go": text})["gaps"], [])

    def test_js_arrow_needs_arrow_or_function_syntax(self) -> None:
        for text in ("const nextState = (s: JobState): JobState => s;\n", "const nextState = async (s) => s;\n",
                     "const nextState = s => s;\n", "let nextState = async s => s;\n", "var nextState = async(s) => s;\n",
                     "const nextState = function (s) { return s; };\n", "const nextState = async function* (s) {};\n",
                     "export const nextState = <T,>(s: T): Promise<T> => s;\n",
                     "const nextState = (s = init(), e) => s;\n", "const nextState = (\n  s: JobState,\n) => s;\n"):
            with self.subTest(text=text):
                self.assertEqual(sc.stateful_signals("x/a.ts", "js_ts", text), [{"signal": "transition_fn", "line": 1}])
        for text in ('const nextState: JobState = ("done");\n', 'const nextState = ("idle");\n',
                     "const nextState = (initial);\n", "const nextState = (a) ? b : c;\n", "const nextState = (s) + 1;\n",
                     "const nextState = computeNext(s);\n", "const nextState = async(s);\n", "const nextState = s;\n",
                     "const nextState = functions.pick(s);\n", "  nextState(s);\n", "nextState(s) || {};\n"):
            with self.subTest(text=text):
                self.assertEqual(sc.stateful_signals("x/a.ts", "js_ts", text), [])
                job = 'type JobState = "idle" | "done";\n' + text
                self.assertEqual([s["signal"] for s in sc.stateful_signals("src/job.ts", "js_ts", job)], ["state_type"])
                self.assertEqual(_report({"src/job.ts": job})["gaps"], [])

    def test_non_matches(self) -> None:
        cases = (
            ("python", "class JobState(Base):\nclass Color(Enum):\nx == TRANSITIONS\n"
                       "def _transition():\n    obj.set_state(1)\n# def transition():\n"),
            ("js_ts", "this.setState({ a: 1 });\nif (transition(x)) {\nconst state = 1;\ntype Foo = 1;\n"),
            ("go", "type ConnState struct{}\nfunc AdvanceState() {}\nx = map[int]int{}\n"),
            ("rust", "struct TaskState;\nenum Color { A }\nfn transfer() {}\n"),
            ("cobol", PY_FSM),
        )
        for stack, text in cases:
            with self.subTest(stack=stack):
                self.assertEqual(sc.stateful_signals("x/a", stack, text), [])

    def test_flag_rule_needs_a_state_and_a_transition_signal(self) -> None:
        def sig(*kinds: str) -> list[dict[str, Any]]:
            return [{"signal": k, "line": None if k == "path_token" else 1} for k in kinds]

        self.assertTrue(sc.stateful_flagged(sig("path_token", "transition_fn")))
        self.assertTrue(sc.stateful_flagged(sig("state_type", "transition_table")))
        self.assertFalse(sc.stateful_flagged(sig("path_token", "state_type")))
        self.assertFalse(sc.stateful_flagged(sig("transition_table", "transition_fn")))
        self.assertFalse(sc.stateful_flagged([]))

    def test_pathological_lines_stay_linear(self) -> None:
        import time

        text = "class " + "A" * 120_000 + "(" + "x," * 5000 + "\n" + "const " + "B" * 120_000 + " =" + "\n"
        start = time.monotonic()
        for stack in ("python", "js_ts", "go", "rust"):
            sc.stateful_signals("x/a", stack, text)
        self.assertLess(time.monotonic() - start, 5.0)


class TestStatefulCoreReport(unittest.TestCase):
    def test_schema_v1_gap_entry(self) -> None:
        report = _report({"src/job_fsm.py": PY_FSM, "src/util.py": "def helper():\n    pass\n"})
        self.assertEqual(report, {
            "schema_version": 1, "gap": "formal_spec", "severity": "advisory", "blocking": False,
            "scanned_files": 2, "scan_truncated": False,
            "gaps": [{"path": "src/job_fsm.py", "stack": "python", "signals": PY_SIGNALS,
                      "rationale": "path_token, state_type (line 3), transition_table (line 8), transition_fn "
                                   "(line 10): likely stateful core with no formal_spec covers glob or honored "
                                   "formal_spec gap waiver"}],
            "covered": [], "waived": [], "unhonored_waivers": [],
        })
        self.assertNotIn("SECRET_SOURCE_MARKER", json.dumps(report))

    def test_partition_covered_then_waived_then_gaps(self) -> None:
        texts = {"src/a_fsm.py": PY_FSM, "src/b_fsm.py": PY_FSM, "web/order.ts": TS_FSM, "pkg/conn.go": GO_FSM,
                 "src/task.rs": RS_FSM}
        report = _report(
            texts,
            formal_hooks=[("m2", ["src/a_*.py"]), ("m1", ["src/**"]), ("other", ["nothing/**"])],
            waivers=[{"gap": "formal_spec", "stack": "go"}, {"gap": "formal_spec", "stack": "js_ts",
                                                            "paths": ["web/**"]},
                     {"gap": "mutation"}],
            unhonored=["formal_spec@rust", "formal_spec@rust"],
        )
        self.assertEqual(report["covered"], [
            {"path": "src/a_fsm.py", "stack": "python", "hooks": ["m1", "m2"]},
            {"path": "src/b_fsm.py", "stack": "python", "hooks": ["m1"]},
            {"path": "src/task.rs", "stack": "rust", "hooks": ["m1"]},
        ])
        self.assertEqual(report["waived"], [{"path": "pkg/conn.go", "stack": "go", "waiver": "formal_spec@go"},
                                            {"path": "web/order.ts", "stack": "js_ts",
                                             "waiver": "formal_spec@js_ts"}])
        self.assertEqual(report["gaps"], [])
        self.assertEqual(report["unhonored_waivers"], ["formal_spec@rust"])

    def test_waiver_scope_mismatch_keeps_the_gap(self) -> None:
        texts = {"pkg/conn.go": GO_FSM, "web/order.ts": TS_FSM}
        report = _report(texts, waivers=[{"gap": "formal_spec", "stack": "rust"},
                                         {"gap": "formal_spec", "stack": "js_ts", "paths": ["lib/**"]},
                                         {"gap": "mutation", "stack": "go"}])
        self.assertEqual([g["path"] for g in report["gaps"]], ["pkg/conn.go", "web/order.ts"])
        self.assertEqual(_report(texts, waivers=[{"gap": "formal_spec"}])["waived"][0]["waiver"], "formal_spec")

    def test_ineligible_paths_are_ignored(self) -> None:
        self.assertEqual(_report({"tests/job_fsm.py": PY_FSM, "ui/x.tsx": TS_FSM})["gaps"], [])


class TestHonoredFormalWaivers(unittest.TestCase):
    V4 = {"schema_version": 4, "stack": ["python"]}

    def test_valid_and_loosened_labels(self) -> None:
        manifest = {**self.V4, "gap_waivers": [{"gap": "formal_spec", "reason": "r", "stack": "python"},
                                               {"gap": "mutation", "reason": "r"}]}
        self.assertEqual(hl.honored_formal_waivers(manifest, {}),
                         ([{"gap": "formal_spec", "stack": "python"}], []))
        gate = {"loosened_gap_waivers": ["formal_spec@python", "mutation"]}
        self.assertEqual(hl.honored_formal_waivers(manifest, gate), ([], ["formal_spec@python"]))

    def test_invalid_or_unattributable_lists_honor_nothing(self) -> None:
        bad = {**self.V4, "gap_waivers": [{"gap": "custom", "reason": "r"}]}
        self.assertEqual(hl.honored_formal_waivers(bad, {}), ([], ["gap_waivers"]))
        v3 = {"schema_version": 3, "stack": ["python"], "gap_waivers": [{"gap": "formal_spec", "reason": "r"}]}
        self.assertEqual(hl.honored_formal_waivers(v3, {}), ([], ["gap_waivers"]))
        ok = {**self.V4, "gap_waivers": [{"gap": "formal_spec", "reason": "r"}]}
        self.assertEqual(hl.honored_formal_waivers(ok, {"loosened_gap_waivers": ["gap_waivers"]}),
                         ([], ["gap_waivers"]))
        self.assertEqual(hl.honored_formal_waivers(None, {}), ([], []))
        self.assertEqual(hl.honored_formal_waivers(self.V4, {"loosened_gap_waivers": ["gap_waivers"]}), ([], []))
        mutation_only = {**self.V4, "gap_waivers": [{"gap": "mutation", "reason": "r"}]}
        self.assertEqual(hl.honored_formal_waivers(mutation_only, {"loosened_gap_waivers": ["gap_waivers"]}), ([], []))

    def test_honored_gap_waivers_keep_reason_only_when_honored(self) -> None:
        manifest = {**self.V4, "gap_waivers": [{"gap": "mutation", "reason": "slow", "paths": ["gen/**"]},
                                               {"gap": "formal_spec", "reason": "r", "stack": "python"}]}
        self.assertEqual(hl.honored_gap_waivers(manifest, {}),
                         ([{"gap": "formal_spec", "reason": "r", "stack": "python"},
                           {"gap": "mutation", "reason": "slow", "paths": ["gen/**"]}], []))
        self.assertEqual(hl.honored_gap_waivers(manifest, {"loosened_gap_waivers": ["mutation", "mutation"]}),
                         ([{"gap": "formal_spec", "reason": "r", "stack": "python"}], ["mutation"]))
        self.assertEqual(hl.honored_gap_waivers(manifest, {"loosened_gap_waivers": ["gap_waivers"]}),
                         ([], ["gap_waivers"]))
        self.assertEqual(hl.honored_gap_waivers({**manifest, "schema_version": 3}, {}), ([], ["gap_waivers"]))
        self.assertEqual(hl.honored_gap_waivers(self.V4, {"loosened_gap_waivers": ["gap_waivers"]}), ([], []))
        self.assertEqual(hl.honored_gap_waivers(None, {}), ([], []))


def _manifest(repo: Path) -> dict[str, Any]:
    return json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))


def _save(repo: Path, data: dict[str, Any]) -> None:
    (repo / ".factonio" / "harness.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _snapshot(repo: Path) -> tuple[Any, ...]:
    files = {}
    for dirpath, _dirs, names in os.walk(repo):
        for name in names:
            path = Path(dirpath) / name
            if not path.is_symlink():
                files[str(path.relative_to(repo))] = path.read_bytes()
    return files, _git(repo, "status", "--porcelain"), _git(repo, "rev-parse", "HEAD")


class TestAuditStatefulCore(unittest.TestCase):
    def test_clean_repo_with_a_gap_stays_clean_and_read_only(self) -> None:
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            _write(repo, "svc/job_fsm.py", PY_FSM)
            _write(repo, "svc/plain.py", "def transition():\n    pass\n")
            _commit_all(repo, "fsm")
            os.symlink("job_fsm.py", repo / "svc" / "link_fsm.py")
            _commit_all(repo, "symlink")
            before = _snapshot(repo)
            first = audit_harness(str(repo), record_trail=False)
            self.assertEqual(_snapshot(repo), before)
            second = audit_harness(str(repo), record_trail=False)
            self.assertEqual(json.dumps(first["stateful_core"]), json.dumps(second["stateful_core"]))
            block = first["stateful_core"]
            self.assertEqual([g["path"] for g in block["gaps"]], ["svc/job_fsm.py"])
            self.assertEqual(block["gaps"][0]["signals"], PY_SIGNALS)
            self.assertEqual((first["drifted"], first["severity"], first["warnings"], first["manifest_errors"]),
                             (False, "clean", [], []))
            self.assertEqual(first["drift_classification"]["classification"], "clean")
            recs = [r for r in first["recommendations"] if r.startswith("Advisory (non-blocking):")]
            self.assertEqual(len(recs), 1)
            for needle in ("1 likely", "svc/job_fsm.py", "hermes factonio harness formal-starter",
                           "owner-approved `formal_spec` gap waiver"):
                self.assertIn(needle, recs[0])

            code, out, _ = harness_cli()("harness", "audit", str(repo))
            self.assertEqual(code, 0, out)
            self.assertTrue(out.startswith("CLEAN:"), out)
            self.assertIn("  stateful_core_gaps: svc/job_fsm.py (python): path_token, state_type, transition_table, "
                          "transition_fn\n", out)
            self.assertIn("  gap: formal_spec (actions: scaffold, waive)\n", out)
            code, out, _ = harness_cli()("harness", "audit", str(repo), "--json")
            self.assertEqual((code, json.loads(out)["stateful_core"]), (0, block))

    def test_formal_spec_covers_and_committed_waiver_vs_loosened_waiver(self) -> None:
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            _write(repo, "svc/job_fsm.py", PY_FSM)
            _write(repo, "svc/conn.go", GO_FSM)
            sync = _commit_all(repo, "fsm")
            data = _manifest(repo)
            data["hooks"].append(_formal("job-model", ["svc/*.py"], sync, optional=True))
            _save(repo, {**data, "stack": ["python", "go"]})
            _commit_all(repo, "formal")
            approve_test_repo(repo)
            audit = audit_harness(str(repo), record_trail=False)
            self.assertEqual(audit["severity"], "clean", audit["warnings"])
            block = audit["stateful_core"]
            self.assertEqual(block["covered"], [{"path": "svc/job_fsm.py", "stack": "python", "hooks": ["job-model"]}])
            self.assertEqual([g["path"] for g in block["gaps"]], ["svc/conn.go"])

            waiver = {"gap": "formal_spec", "reason": "SECRET_REASON_MARKER", "stack": "go"}
            _save(repo, {**_manifest(repo), "gap_waivers": [waiver]})
            loosened = audit_harness(str(repo), record_trail=False)
            self.assertEqual(loosened["severity"], "stale")
            self.assertEqual(loosened["stateful_core"]["unhonored_waivers"], ["formal_spec@go"])
            self.assertEqual([g["path"] for g in loosened["stateful_core"]["gaps"]], ["svc/conn.go"])
            self.assertNotIn("SECRET_REASON_MARKER", json.dumps(loosened["stateful_core"]))
            formal = loosened["gap_report"]["categories"][6]
            self.assertEqual((formal["category"], formal["status"], formal["optional_hooks"], formal["waivers"],
                              formal["actions"]), ("formal_spec", "optional_only", ["job-model"], [],
                                                   ["adopt", "scaffold", "waive"]))
            self.assertEqual(loosened["gap_report"]["unhonored_waivers"], ["formal_spec@go"])
            self.assertNotIn("SECRET_REASON_MARKER", json.dumps(loosened))

            _commit_all(repo, "waiver")
            approve_test_repo(repo)
            waived = audit_harness(str(repo), record_trail=False)
            self.assertEqual(waived["severity"], "clean", waived["warnings"])
            self.assertEqual(waived["stateful_core"]["waived"],
                             [{"path": "svc/conn.go", "stack": "go", "waiver": "formal_spec@go"}])
            self.assertEqual((waived["stateful_core"]["gaps"], waived["stateful_core"]["unhonored_waivers"]), ([], []))
            self.assertFalse(any(r.startswith("Advisory") for r in waived["recommendations"]))
            formal = waived["gap_report"]["categories"][6]
            self.assertEqual((formal["status"], formal["actions"]), ("optional_only", ["adopt", "waive"]))
            self.assertEqual(formal["waivers"], [{"label": "formal_spec@go", "gap": "formal_spec", "stack": "go",
                                                  "paths": None, "reason": "SECRET_REASON_MARKER"}])

    def test_json_only_harness_applies_covers_waivers_and_regenerable_dirs(self) -> None:
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            _write(repo, "svc/job_fsm.py", PY_FSM)
            _write(repo, "svc/conn.go", GO_FSM)
            _write(repo, "gen/out_fsm.py", PY_FSM)
            sync = _commit_all(repo, "fsm")
            data = _manifest(repo)
            data["hooks"].append(_formal("job-model", ["svc/*.py"], sync, optional=True))
            waiver = {"gap": "formal_spec", "reason": "generated drivers", "stack": "go"}
            _save(repo, {**data, "stack": ["python", "go"], "regenerable_dirs": ["gen"],
                         "gap_waivers": [waiver]})
            (repo / ".factonio" / "verify.md").unlink()
            _commit_all(repo, "json-only harness")
            audit = audit_harness(str(repo), record_trail=False)
            self.assertEqual((audit["severity"], audit["drifted"]), ("missing", True))
            block = audit["stateful_core"]
            self.assertEqual(block["covered"], [{"path": "svc/job_fsm.py", "stack": "python", "hooks": ["job-model"]}])
            self.assertEqual(block["waived"], [{"path": "svc/conn.go", "stack": "go", "waiver": "formal_spec@go"}])
            self.assertEqual((block["gaps"], block["unhonored_waivers"]), ([], []))
            self.assertNotIn("gen/out_fsm.py", json.dumps(block))

    def test_missing_harness_and_non_git_tree_still_carry_the_block(self) -> None:
        from factonio.harness import audit_harness

        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain"
            _write(plain, "src/job_fsm.py", PY_FSM)
            audit = audit_harness(str(plain), record_trail=False)
            self.assertEqual(audit["severity"], "missing")
            self.assertEqual([g["path"] for g in audit["stateful_core"]["gaps"]], ["src/job_fsm.py"])
            repo = Path(tmp) / "git"
            repo.mkdir()
            _git(repo, "init", "-q")
            audit = audit_harness(str(repo), record_trail=False)
            self.assertEqual((audit["stateful_core"]["scanned_files"], audit["stateful_core"]["gaps"]), (0, []))

    def test_scan_cap_and_unreadable_files(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git(root, "init", "-q")
            for i in range(4):
                _write(root, f"src/m{i}.py", "x = 1\n")
            (root / "src" / "m3.py").chmod(0)
            with mock.patch.object(hl, "MAX_STATEFUL_SCAN_FILES", 3):
                block = hl.audit_stateful_core(root, [], None, {})
            self.assertTrue(block["scan_truncated"])
            self.assertEqual(block["scanned_files"], 3)
            block = hl.audit_stateful_core(root, [], None, {})
            self.assertEqual(block["scan_truncated"], False)
            self.assertEqual(block["scanned_files"], 4 if os.geteuid() == 0 else 3)

    def test_scan_cap_counts_only_regular_non_symlink_files(self) -> None:
        cap = hl.MAX_STATEFUL_SCAN_FILES
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git(root, "init", "-q")
            _write(root, "target.txt", "x = 1\n")
            for i in range(cap):
                os.symlink("target.txt", root / f"a{i:05d}.py")
            _write(root, "z_fsm.py", PY_FSM)
            block = hl.audit_stateful_core(root, [], None, {})
            self.assertEqual((block["scanned_files"], block["scan_truncated"]), (1, False))
            self.assertEqual([g["path"] for g in block["gaps"]], ["z_fsm.py"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git(root, "init", "-q")
            for i in range(cap + 1):
                _write(root, f"m{i:05d}.py", "x = 1\n")
            block = hl.audit_stateful_core(root, [], None, {})
            self.assertEqual((block["scanned_files"], block["scan_truncated"]), (cap, True))
            (root / f"m{cap:05d}.py").unlink()
            os.symlink(f"m{0:05d}.py", root / f"m{cap:05d}.py")
            block = hl.audit_stateful_core(root, [], None, {})
            self.assertEqual((block["scanned_files"], block["scan_truncated"]), (cap, False))

    def test_non_git_fallback_filters_eligible_files_before_the_cap(self) -> None:
        from unittest import mock

        cap = hl.MAX_STATEFUL_SCAN_FILES
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(cap + 5):
                _write(root, f"a{i:05d}.txt", "x\n")
            _write(root, "z_fsm.py", PY_FSM)
            block = hl.audit_stateful_core(root, [], None, {})
            self.assertEqual((block["scanned_files"], block["scan_truncated"]), (1, False))
            self.assertEqual([g["path"] for g in block["gaps"]], ["z_fsm.py"])
            _git(root, "init", "-q")
            failing = mock.Mock(returncode=128, stdout="", stderr="fatal")
            with mock.patch.object(hl.facade(), "_git_ro", return_value=failing) as git_ro:
                block = hl.audit_stateful_core(root, [], None, {})
            git_ro.assert_called()
            self.assertEqual((block["scanned_files"], block["scan_truncated"]), (1, False))
            self.assertEqual([g["path"] for g in block["gaps"]], ["z_fsm.py"])

    def test_non_git_fallback_scans_the_sorted_first_eligible_files(self) -> None:
        cap = hl.MAX_STATEFUL_SCAN_FILES
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(cap + 1):
                _write(root, f"m/{i % 7}/f{i:05d}.py", "x = 1\n")
            _write(root, "tests/t_fsm.py", PY_FSM)
            os.symlink("m", root / "link")
            block = hl.audit_stateful_core(root, [], None, {})
            self.assertEqual((block["scanned_files"], block["scan_truncated"]), (cap, True))
            files, truncated = hl.walk_stateful_files(root)
            self.assertTrue(truncated)
            everything = sorted(f"m/{i % 7}/f{i:05d}.py" for i in range(cap + 1))
            self.assertEqual(files, everything[:cap])


if __name__ == "__main__":
    unittest.main()
