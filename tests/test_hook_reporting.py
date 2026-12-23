"""Mechanical-only CLI to live, settled and historical HTTP reads in a disposable repository."""

from __future__ import annotations

import json
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from typing import Any

from tests._env import isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _write, harness_cli
from tests.contracts.runner_contract import fake_toolchain
from tests.test_harness_batches import _batched
from tests.test_merged_pr_unit_settlement import _insert_cards

BASE = "/api/plugins/factonio"

# The test runner executes the fixture command, then its next cache setup fails. No container daemon.
RUNNER = r'''
import json, os, sys
from pathlib import Path
log, script = Path({log!r}), {script!r}
if sys.argv[1] == "up":
    print(json.dumps(dict(outcome="success", containerId="c0ffee", remoteWorkspaceFolder="/workspaces/repo")))
elif "mkdir" in sys.argv:
    sys.exit(39 if log.exists() else 0)
elif script in sys.argv:
    os.execv(sys.executable, [sys.executable, *sys.argv[sys.argv.index(script):]])
else:
    sys.exit(40)
'''


class TestHookReporting(unittest.TestCase):
    def views(self, client: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        cards = client.get(BASE + "/cards?workstream=check")
        detail = client.get(BASE + "/v2/workstreams/check")
        self.assertEqual((cards.status_code, detail.status_code), (200, 200))
        for private in ("threshold-output", "threshold-outliers", "browser/e2e"):
            self.assertFalse(private in cards.text + detail.text, "unsafe hook label in HTTP response")
        gate, = cards.json()["workstreams"]["check"]["mechanical_verifications"]
        return gate, detail.json()["units"][0]["rounds"][0]["mechanical"]

    def test_execution_is_not_a_display_label(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from dashboard import plugin_api
        from factonio import trail
        from factonio.repos import add_repo

        app = FastAPI()
        app.include_router(plugin_api.router, prefix=BASE)
        client = TestClient(app)

        # A legacy, untyped result cannot inherit either kind merely from declaration order.
        for kinds in (("formal_spec", "custom"), ("custom", "formal_spec")):
            with self.subTest(legacy=kinds), isolated_hermes_home(stores=True):
                evidence = {
                    "schema_version": 1, "repo": "acme/demo", "head_sha": "b" * 40, "target_mode": "pr",
                    "pr_number": 8, "base_branch": "main", "status": "fail", "ok": False, "harness_present": True,
                    "mechanical_checks": {"status": "fail", "ran": True, "ok": False, "hooks_ok": False},
                    "required_hooks": [{"name": "[redacted]", "kind": k, "optional": False} for k in kinds],
                    "hook_results": [{"name": "[redacted]", "ok": True}],
                }
                trail.log_decision("mechanical_verify", workstream="old", repo_slug="acme-demo", phase="verify",
                                   why="fixture", result="fail", evidence=evidence)
                old, = client.get(BASE + "/cards?workstream=old").json()["workstreams"]["old"]["mechanical_verifications"]
                self.assertIsNone(old["formal_spec"])
                self.assertFalse(any(h["kind"] and h["status"] == "pass" for h in old["hooks"]))
                self.assertEqual((old["counts"]["harness_passed"], old["counts"]["harness_total"]), (1, 2))

        # name, expected required non-Formal ratio, Formal state, CLI exit
        for case, ratio, formal, code in (
            ("collision", (0, 1), "pass", 1), ("same-kind", (1, 2), "skipped", 1),
            ("stop", (1, 3), "skipped", 1), ("failed-model", (1, 1), "fail", 1),
            ("runner", (0, 1), "pass", 1), ("optional", (1, 1), "pass", 0),
        ):
            with self.subTest(case=case), _batched() as repo, ExitStack() as stack:
                root = repo.root
                meta = dict(kind="formal_spec", covers=["svc/cli.py"], sync_commit=_git(root, "rev-parse", "HEAD"),
                            bounds="3 states", mutation_proof={"command": "false"})
                lint, model = repo.hook("lint"), repo.hook("model", **meta)
                first, second = "threshold-output", "threshold-outliers"
                hooks = {
                    "collision": [repo.hook(first, **meta), repo.hook(second, 2)],
                    "same-kind": [repo.hook(first), repo.hook(second, 2, partner="go")],
                    "stop": [lint, repo.hook("bad", 3), repo.hook("browser/e2e"), model],
                    "failed-model": [lint, repo.hook("model", 4, **meta)],
                    "runner": [model, lint],
                    "optional": [lint, repo.hook("warn", 2, optional=True), model],
                }[case]
                opts: dict[str, Any] = {}
                if case == "runner":
                    _, tools = stack.enter_context(fake_toolchain(("devcontainer", "docker")))
                    runner = RUNNER.format(log=str(repo.log), script=str(repo.script))
                    (tools.bindir / "devcontainer").write_text(f"#!{sys.executable}\n{runner}", encoding="utf-8")
                    _write(root, ".devcontainer/devcontainer.json", "{}")
                    opts = {"runtime": {"runner": "devcontainer"}, "cache_env": {"X_DIR": "{cache_dir}/x"}}
                repo.plan(hooks, [[h["name"]] for h in hooks], **opts)
                head = _commit_all(root, "plan")
                _git(root, "branch", "feat")
                add_repo("acme/svc", local_path=str(root), clone=False, inspect_remote=False)
                _insert_cards(root.parent / "kanban.db", "check", [{
                    "id": "t_build", "title": "[build] Fixture", "status": "done", "skill": "factonio:build",
                    "offset": 1, "body": "- Repository: `acme/svc`",
                    "meta": {"repo": "acme/svc", "branch": "feat", "head_sha": head, "base_branch": "main"},
                }])
                trail.log_decision("start_workstream", workstream="check", repo_slug="acme-svc", phase="define",
                                   why="fixture", result="started")
                cli = harness_cli()
                args = ("verify", "acme/svc", "--workstream", "check", "--branch", "feat", "--head-sha", head,
                        "--base-branch", "main", "--mechanical-only", "--json")
                if case == "same-kind":
                    with ThreadPoolExecutor(1) as pool:
                        result = pool.submit(cli, *args)
                        try:
                            deadline = time.monotonic() + 10
                            while not repo.log.exists() or "+" + second not in repo.log.read_text():
                                self.assertFalse(result.done() or time.monotonic() >= deadline)
                                time.sleep(0.02)
                            live, current = self.views(client)
                        finally:
                            with repo.log.open("a") as log:
                                log.write("+go\n")
                        rc, text, _ = result.result()
                    with self.subTest(view="live"):
                        self.assertTrue(live["live"])
                        self.assertEqual((current["state"], current["harness_passed"], current["harness_total"]),
                                         ("running", 1, 2))
                else:
                    rc, text, _ = cli(*args)
                data = json.loads(text)
                self.assertEqual((rc, data["status"], data["reused"]), (code, "fail" if code else "pass", False))
                receipt = data["receipt"]
                events = repo.events()
                ran = hooks[:1] if case == "runner" else hooks[:2] if case == "stop" else hooks
                self.assertEqual([x for x in events if x.startswith("-")], ["-" + h["name"] for h in ran])
                if case == "runner":
                    self.assertIn("exit 39", str(receipt["public_errors"]))
                    with self.subTest(view="completion"):
                        self.assertEqual([(h["kind"], h["ok"]) for h in receipt["hook_results"]], [("formal_spec", True)])
                gate, run = self.views(client)
                self.assertEqual((gate["live"], gate["status"], run["state"]), (False, data["status"], data["status"]))
                with self.subTest(view="counts"):
                    self.assertEqual((run["harness_passed"], run["harness_total"]), ratio)
                    self.assertEqual(gate["counts"]["harness_total"], sum(not h.get("optional") for h in hooks))
                with self.subTest(view="formal"):
                    self.assertEqual((receipt["formal_spec"]["status"], gate["formal_spec"], run["formal"]), (formal,) * 3)
                if case in ("collision", "same-kind"):
                    with self.subTest(view="individual"):
                        self.assertCountEqual([(h["kind"], h["status"]) for h in gate["hooks"]],
                                              [(hooks[0]["kind"], "pass"), ("custom", "fail")])
                if case == "stop":
                    with self.subTest(view="private"):
                        self.assertFalse("browser/e2e" in text, "path-like name in CLI receipt")
                    self.assertEqual(cli(*args)[0], 1)
                    earlier, = self.views(client)[1]["earlier_runs"]
                    self.assertEqual((earlier["state"], earlier["harness_total"], earlier["formal"]), ("fail", 3, "skipped"))


if __name__ == "__main__":
    unittest.main()
