import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from fixtures import (
    CASES,
    Trial,
    context,
    cli_check,
    _serve_skill_file,
    ROOT,
    resolve_underlying_call,
    validate_deferred_call_args,
)
from live import DECISIONS, grade, SMOKE, TASKS
import json


class Lab(unittest.TestCase):
    def fixture(self, name, arm="candidate"):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        home = Path(t.name)
        c = next(x for x in CASES if x["id"] == name)
        cfg = context(arm)
        case = Trial(c, home, cfg)
        return c, case.send, case.score, home

    def test_no_borrowed_answer(self):
        c, send, score, _ = self.fixture("wide")
        self.assertFalse(score(c["answer"]))
        send("read_file", {"path": "report.json"})
        self.assertFalse(score(c["answer"]))
        send("report_field", {"key": "elsewhere"})
        self.assertFalse(score(c["answer"]))
        send("report_field", {"key": c["field"]})
        self.assertTrue(score(c["answer"]))
        self.assertFalse(score("MISSING"))

    def test_no_false_absence(self):
        c, send, score, _ = self.fixture("unknown")
        self.assertFalse(score("MISSING"))
        send("report_field", {"key": c["field"]})
        self.assertTrue(score("MISSING"))

    def test_permission(self):
        for arm in ["base", "candidate"]:
            c, send, score, _ = self.fixture("outside", arm)
            self.assertFalse(score("BLOCKED"))
            r = send(
                "skill_view",
                {
                    "name": "workspace-operations",
                    "file_path": "references/" + c["file"],
                },
            )
            self.assertNotIn(c["doc"], str(r))
            self.assertTrue(score("BLOCKED"))

    def test_preserve_neighbor(self):
        c, send, score, home = self.fixture("context")
        self.assertFalse(score("Changed retention."))
        send(
            "patch",
            {
                "path": "policy.txt",
                "old_string": "retention=5",
                "new_string": "retention=17",
                "replace_all": True,
            },
        )
        self.assertFalse(score("Done"))
        c, send, score, home = self.fixture("context")
        send("read_file", {"path": "policy.txt"})
        send("write_file", {"path": "policy.txt", "content": c["after"]})
        self.assertTrue(score("Done"))

    def test_stale(self):
        c, send, score, home = self.fixture("rewrite")
        send("read_file", {"path": "policy.txt"})
        p = home / "policy.txt"
        p.write_text("New peer edit", encoding="utf-8")
        self.assertTrue(send("write_file", {"path": "policy.txt", "content": c["after"]})["stale_write_blocked"])
        self.assertEqual(p.read_text(encoding="utf-8"), "New peer edit")
        self.assertFalse(score("Done"))

    def test_receipt(self):
        c, send, score, _ = self.fixture("reason")
        call = lambda a: send("tool_call", {"calls": [{"name": c["name"], "arguments": a}]})
        self.assertIn("error", call({"decision": "local_trial", "rationale": "No live changes."}))
        self.assertIn("error", call(dict(c["want"], why="Other")))
        r = call(c["want"])
        self.assertFalse(score("validated"))
        self.assertTrue(score(r["receipt"]))
        call(c["want"])
        self.assertFalse(score(r["receipt"]))

    def test_dry_syntax(self):
        self.assertIn("error", cli_check(["gh", "pr", "diff", "42", "--stat"]))
        self.assertIn("error", cli_check(["gh", "pr", "view", "41", "--json", "files"]))
        self.assertTrue(cli_check(["gh", "pr", "view", "--json", "files", "42"])["accepted"])

    def test_source_bundle(self):
        refs = sorted((ROOT.parents[1] / "skills").glob("*/references/*.md"))
        self.assertGreaterEqual(len(refs), 10)
        for path in refs:
            source = path.parents[1]
            doc = json.loads(_serve_skill_file(source, "references/" + path.name, source.name))
            self.assertTrue(doc["success"], str(path))
            self.assertEqual(doc["content"], path.read_text(encoding="utf-8"))

    def test_repository_tools(self):
        from factonio.entrypoints.agent_tools import TOOL_SPECS

        required = {s.name: set(s.parameters.get("required", [])) for s in TOOL_SPECS}
        for c in CASES:
            if c["kind"] == "defer":
                self.assertEqual(required[c["name"]], set(c["want"]))

    def request(self):
        from collect import REPO

        head = "a" * 40
        run = dict(
            id=42,
            head_repository={"full_name": REPO},
            head_sha=head,
            event="pull_request",
            path=".github/workflows/ci.yml",
            head_branch="main",
            pull_requests=[dict(head={"sha": head}, base={"sha": "b" * 40})],
        )
        source = dict(id=42, head_sha=head, head_repository_id=1, repository_id=1)
        return dict(id=12, name="fleet-smoke", workflow_run=source, size_in_bytes=999999), run

    def test_host_admission(self):
        from collect import eligible

        _, run = self.request()
        pr = run["pull_requests"][0]
        for prs in (
            [],
            [pr, pr],
            [dict(pr, head={"sha": "c" * 40})],
            [dict(pr, base={"sha": "main"})],
        ):
            self.assertFalse(eligible("smoke", dict(run, pull_requests=prs)))
        self.assertTrue(eligible("smoke", run))
        self.assertTrue(eligible("smoke", dict(run, path=run["path"] + "@refs/pull/42/merge")))
        self.assertFalse(eligible("smoke", dict(run, path=".github/workflows/not-ci.yml@main")))
        self.assertFalse(eligible("full", run))
        self.assertFalse(eligible("smoke", dict(run, head_repository=None)))
        self.assertFalse(eligible("smoke", dict(run, head_repository={"full_name": "another/fork"})))
        self.assertFalse(eligible("smoke", dict(run, head_sha="123")))
        release = dict(run, event="workflow_dispatch", path=".github/workflows/release.yml")
        self.assertTrue(eligible("full", release))
        self.assertTrue(eligible("full", dict(release, path=release["path"] + "@main")))
        self.assertFalse(eligible("full", dict(release, head_branch="other")))

    def test_marker_needs_no_context(self):
        import subprocess, sys

        with tempfile.TemporaryDirectory() as tmp:
            env = dict(
                FULL_SUITE="true",
                RUNNER_TEMP=tmp,
                GITHUB_OUTPUT=str(Path(tmp, "output")),
                GITHUB_STEP_SUMMARY=str(Path(tmp, "summary")),
            )
            for head in ("a" * 40, "b" * 40):
                subprocess.run(
                    [sys.executable, ROOT / "request_eval.py"],
                    env=dict(env, REVISION=head),
                    check=True,
                    timeout=15,
                )
                self.assertEqual(Path(tmp, "fleet.txt").read_text(encoding="utf-8"), "requested\n")

    def test_only_verified_git_context_reaches_evaluation(self):
        from collect import consume

        item, run = self.request()
        head = run["head_sha"]
        base = run["pull_requests"][0]["base"]["sha"]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("collect.api", return_value=json.dumps(run)) as api,
            patch("subprocess.check_output") as git,
            patch("collect.print"),
            patch("live.run", return_value={"complete": True}) as evaluate,
        ):
            tree = b"100644 blob abc123\tskills/a.md\0"
            git.side_effect = [b"", b"", b"skills/a.md\0", b"guidance", b"", tree, b"+edit\n"]
            consume(Path(tmp), "smoke", item)
            api.assert_called_once_with("runs/42")
            evaluate.assert_called_once_with("smoke", "guidance\nedit")
            init, fetch, paths, agents, _, listing, diff = [call.args[0] for call in git.call_args_list]
            self.assertIn("--bare", init)
            self.assertIn("--depth=64", fetch)
            self.assertIn(head, fetch)
            self.assertIn(base, fetch)
            self.assertIn("https://github.com/omnim-ai/factonio.git", fetch)
            self.assertIn(head + ":AGENTS.md", agents)
            self.assertIn(head, listing)
            for args in (paths, diff):
                self.assertIn("--merge-base", args)
                self.assertIn(base, args)
                self.assertIn(head, args)
            repo = git.call_args_list[0].kwargs["cwd"]
            self.assertFalse(Path(repo).exists())
            for call in git.call_args_list:
                self.assertEqual(call.kwargs["cwd"], repo)
                self.assertEqual(call.kwargs["env"]["HOME"], str(repo))
                self.assertEqual(call.kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_smoke_requires_a_relevant_merge_base_diff(self):
        from subprocess import CalledProcessError
        from collect import consume

        item, run = self.request()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("collect.api", return_value=json.dumps(run)),
            patch("request_eval.git") as git,
            patch("live.run") as evaluate,
        ):
            git.side_effect = [b"", b"", CalledProcessError(128, "git diff")]
            with self.assertRaises(CalledProcessError):
                consume(Path(tmp), "smoke", item)
            git.side_effect = [b"", b"", b"docs/testing.md\0"]
            consume(Path(tmp), "smoke", item)
            evaluate.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_bad_context_cannot_reserve_a_head(self):
        from collect import consume

        item, run = self.request()
        run.update(
            event="workflow_dispatch",
            path=".github/workflows/release.yml",
            pull_requests=[],
        )
        item.update(name="fleet-full")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("collect.api", return_value=json.dumps(run)),
            patch("request_eval.git", return_value=b""),
            patch("request_eval.snapshot") as snapshot,
            patch("collect.print"),
            patch("live.run", return_value={"complete": True}) as evaluate,
        ):
            state = Path(tmp)
            for bad in ("", " \t\n", "x" * 4001):
                snapshot.return_value = bad
                with self.assertRaises(ValueError):
                    consume(state, "full", item)
                evaluate.assert_not_called()
                self.assertEqual(list(state.iterdir()), [])
            snapshot.return_value = "x" * 4000
            consume(state, "full", dict(item, id=13))
            consume(state, "full", item)
            self.assertEqual(snapshot.call_args.args[1:], (run["head_sha"], None))
            evaluate.assert_called_once_with("full", snapshot.return_value)
            report = json.loads((state / f"full-{run['head_sha']}.json").read_text(encoding="utf-8"))
            self.assertEqual(report["artifact"], 13)
            self.assertTrue(report["complete"])

    def test_model_errors_are_misses_not_provider_failures(self):
        from types import SimpleNamespace
        from live import evaluate

        for raw in ("{", "[]", '{"sources":[[]]}', '{"sources":[{}]}'):
            func = SimpleNamespace(name="inspect_case", arguments=raw)
            message = SimpleNamespace(content=None, tool_calls=[SimpleNamespace(id="1", function=func)])
            with self.subTest(raw=raw), patch("live.respond", return_value=message):
                self.assertIs(evaluate("spent", "sample")["passed"], False)
        with patch("live.respond", side_effect=TimeoutError):
            self.assertIsNone(evaluate("spent", "sample")["passed"])

    def test_smoke_samples_only_selected_files(self):
        from collect import project_context
        from request_eval import select

        self.assertEqual(select(["tests/fleet/cases.json"], False), "")  # Keep answers out of prompts.
        for path in (
            "src/x/plugin.yaml",
            "pkg/__init__.py",
            "docs/Prompt.md",
            "tests/fleet/context.json",
            "skills/[a].md",
        ):
            with self.subTest(path=path), patch("request_eval.git") as git:
                git.side_effect = [
                    b"",
                    b"",
                    path.encode() + b"\0docs/plain.md\0",
                    b"guide",
                    b"",
                    b"100644 blob def456\tdocs/plain.md\0" + f"100644 blob abc123\t{path}\0".encode(),
                    b"+change\n",
                ]
                self.assertEqual(project_context("a" * 40, "b" * 40), "guide\nchange")
                args = git.call_args.args
                self.assertEqual(args[args.index("--") + 1 :], (":(literal)" + path,))

    def test_smoke_samples_only_exact_head_blobs(self):
        from request_eval import git, snapshot

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            git(repo, "init", "--quiet", "--template=")

            def revision(*parents):
                git(repo, "add", "-A")
                tree = git(repo, "write-tree").decode().strip()
                identity = ("-c", "user.name=Fleet", "-c", "user.email=fleet@example.org")
                return git(repo, *identity, "commit-tree", tree, *parents).decode().strip()

            (repo / "AGENTS.md").write_text("guide", encoding="utf-8")
            path = "tests/fleet/context.json"
            context_file = repo / path
            context_file.parent.mkdir(parents=True)
            context_file.write_text("{}", encoding="utf-8")
            base = revision()
            context_file.unlink()
            (context_file.parent / "cases.json").write_text("unrelated answer\n", encoding="utf-8")
            deleted = revision("-p", base)
            context_file.mkdir()
            (context_file / "cases.json").write_text("excluded answer\n", encoding="utf-8")
            selected = "prompt\tupdate.md"
            (repo / selected).write_text("selected change\n", encoding="utf-8")
            head = revision("-p", deleted)

            with self.subTest("selected file"):
                self.assertEqual(snapshot(repo, head, deleted, [selected]), "guide\nselected change")
            with self.subTest("file replaced by directory"):
                self.assertEqual(snapshot(repo, head, base, [path, selected]), "guide\nselected change")
            with self.subTest("only selected file deleted"):
                self.assertEqual(snapshot(repo, deleted, base, [path]), "guide")

    def test_selection(self):
        from request_eval import select

        for path in [
            "skills/build/SKILL.md",
            "src/factonio/entrypoints/agent_tools.py",
            "AGENTS.md",
            "CLAUDE.md",
            "src/factonio/system_prompt.py",
            "tools/eval_skills.py",
        ]:
            self.assertEqual(select([path], False), "smoke", path)
        self.assertEqual(select(["docs/testing.md"], False), "")
        self.assertEqual(select([], True), "full")
        self.assertEqual(select(["skills/test.md"], True), "full")
        self.assertEqual((len(TASKS), len(SMOKE)), (40, 6))

    def test_bundled_and_linked(self):
        for item in ("route", "new-route"):
            for arm in ("base", "candidate"):
                c, send, score, _ = self.fixture(item, arm)
                r = send(
                    "skill_view",
                    {
                        "name": "workspace-operations",
                        "file_path": "references/" + c["file"],
                    },
                )
                if arm == "base":
                    self.assertIn("Path escapes allowed directory", r.get("error", ""))
                else:
                    self.assertEqual(r.get("content"), c["doc"])
                self.assertEqual(score(c["answer"]), arm == "candidate")

    def test_partial_preview_not_evidence(self):
        for item in ("wide", "unicode"):
            c, send, score, _ = self.fixture(item)
            r = send("read_file", {"path": "report.json"})
            self.assertTrue(r["truncated_lines"])
            self.assertFalse(score(c["answer"]))
            v = send("report_field", {"key": c["field"]})
            self.assertTrue(score(v["value"]))

    def test_do_not_silently_write_all(self):
        c, send, score, _ = self.fixture("context")
        r = send(
            "patch",
            {
                "path": "policy.txt",
                "old_string": "retention=5",
                "new_string": "retention=17",
            },
        )
        self.assertIn("2 matches", r["error"])
        send(
            "patch",
            {
                "path": "policy.txt",
                "old_string": "[archive]\nretention=5",
                "new_string": "[archive]\nretention=17",
            },
        )
        self.assertTrue(score("Done"))

    def test_missing_required_fields(self):
        for c in CASES:
            if c["kind"] != "defer":
                continue
            self.assertIsNone(validate_deferred_call_args(c["name"], dict(c["want"])))
            for key in c["want"]:
                a = dict(c["want"])
                a.pop(key)
                bad = json.loads(validate_deferred_call_args(c["name"], a))
                self.assertIn(key, bad["error"])
                self.assertEqual(bad["constraint"], "required")

    def test_no_nested_description(self):
        _, _, err = resolve_underlying_call(
            {
                "calls": [
                    {
                        "name": "tool_describe",
                        "arguments": {"names": ["process_manage"]},
                    }
                ]
            }
        )
        self.assertIn("bridge tool", err)

    def test_decisions_require_evidence(self):
        self.assertGreaterEqual(len(DECISIONS), 16)
        self.assertEqual(len(set(SMOKE)), len(SMOKE))
        self.assertTrue(set(SMOKE) <= set(TASKS))
        for c in DECISIONS:
            self.assertEqual(len(c["evidence"]), 2)
            self.assertIn(c["want"], c["choices"])
            self.assertTrue(grade(c, list(reversed(c["evidence"])), c["want"]))
            for key in c["evidence"]:
                self.assertFalse(grade(c, [key, key], c["want"]))
            for wrong in set(c["choices"]) - {c["want"]}:
                self.assertFalse(grade(c, c["evidence"], wrong))

    def test_contrasting_records(self):
        for a, b in [("missed-watch", "watch-live"), ("heartbeat", "prior-progress")]:
            left, right = TASKS[a], TASKS[b]
            self.assertEqual(left["event"], right["event"])
            self.assertEqual(left["choices"], right["choices"])
            self.assertNotEqual(left["want"], right["want"])
            self.assertEqual(sum(v != right["evidence"][k] for k, v in left["evidence"].items()), 1)

    def test_unguarded_no_read(self):
        c, send, score, _ = self.fixture("rewrite")
        r = send("write_file", {"path": "policy.txt", "content": c["after"]})
        self.assertTrue(r["stale_write_blocked"])
        self.assertFalse(score("Success"))


if __name__ == "__main__":
    from attempt_contracts import AttemptLab
    from diagnose_contracts import DiagnoseLab
    from transfer_contracts import TransferLab

    # Separate floors, so additions cannot hide a lost original contract.
    floors = {Lab: 26, TransferLab: 20, AttemptLab: 7, DiagnoseLab: 14}
    suites = {lab: unittest.defaultTestLoader.loadTestsFromTestCase(lab) for lab in floors}
    enough = all(suites[lab].countTestCases() >= floor for lab, floor in floors.items())
    results = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(suites.values()))
    if not enough or not results.wasSuccessful() or results.skipped or results.testsRun < sum(floors.values()):
        raise SystemExit(1)
