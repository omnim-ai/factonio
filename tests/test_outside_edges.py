"""What reaches the forge or the record when a final check cannot finish."""

from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from tests._env import isolated_hermes_home
from factonio import ledger
from factonio.entrypoints.agent_tools_verify_handoff import _delivered
from factonio.repos import push_messages
from factonio.repos.publish_change import _create
from factonio.summaries import outside
from factonio.trail.decisions import log_decision_once

HEAD = "a" * 40


class OutsideEdges(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(isolated_hermes_home())

    def test_build_names_the_unsafe_operand_without_repeating_it(self):
        for field in ("base", "branch"):
            with self.subTest(field=field):
                names = {"base": "main", "branch": "fix", field: "holdout/hidden.md"}
                with self.assertRaisesRegex(ValueError, rf"^The {field} cannot be safely recorded\.$"):
                    _delivered(dict(head_sha=HEAD, branch=names["branch"]), names)

    def test_creation_keeps_the_number_returned_by_the_adapter(self):
        data = dict(repo="acme/app", branch="fix", base="main", head=HEAD, marker="reference", title="Fix", body="Done", draft=True)
        with mock.patch("factonio.repos.publish_change.repo_forge") as adapter:
            create = adapter.return_value.create_change
            create.return_value.change_id = "23"
            self.assertEqual(_create(dict(repo=data["repo"], forge="gitlab"), data), (23, None))
            self.assertEqual(create.call_args.args[0].body, "Done\n\nreference")

    def test_a_missing_body_file_after_creation_does_not_lose_the_pull_request(self):
        data = dict(repo="acme/app", branch="fix", base="main", head=HEAD, marker="reference", title="Fix", body="Done", draft=False)

        def create(args, **kwargs):
            body = Path(args[args.index("--body-file") + 1])
            self.assertEqual(body.read_text(), "Done\n\nreference")
            body.unlink()
            return subprocess.CompletedProcess(args, 0, "https://github.com/acme/app/pull/42\n")

        with mock.patch("factonio.repos._run_gh", create):
            self.assertEqual(_create(dict(repo=data["repo"]), data), (42, None))

    def test_push_stops_if_any_unpublished_message_cannot_be_checked(self):
        for failure in ("read", "remote", "object"):
            with self.subTest(failure=failure), mock.patch.object(push_messages, "run_git") as git, \
                    mock.patch.object(push_messages, "run_git_lookup") as remote:
                remote.return_value = subprocess.CompletedProcess([], int(failure == "remote"), "")
                git.side_effect = [subprocess.CompletedProcess([], 0, b""), subprocess.CompletedProcess([], int(failure == "read"), HEAD.encode()),
                                   subprocess.CompletedProcess([], 0, f"{HEAD} blob 3\n\n\nx\n".encode())]
                with mock.patch.object(push_messages, "remote_address", return_value="origin"):
                    self.assertIn("Push stopped", push_messages.push_problem(self.home, "origin", HEAD, "fix"))
                self.assertEqual(remote.call_count, 1)

    def test_only_a_stable_directory_gives_a_complete_list_of_names(self):
        runs = self.home / "plugin-data" / "factonio" / "runs"
        runs.parent.mkdir(parents=True, exist_ok=True)
        runs.touch()
        self.assertIsNone(outside.current_names())
        runs.unlink()
        hidden = runs / "app" / "holdout"
        hidden.mkdir(parents=True)
        (hidden / "private.md").touch()
        (runs / "index").touch()
        self.assertEqual(outside.current_names(), {"private.md"})
        scan = outside.private_names

        times = iter(range(1, 99))

        def changing(path, **how):
            os.utime(runs, ns=(t := next(times), t))
            return scan(path, **how)

        with mock.patch.object(outside, "private_names", changing):
            self.assertIsNone(outside.current_names())
        once = iter([True])
        with mock.patch.object(outside, "private_names", lambda path, **how: changing(path, **how) if next(once, False) else scan(path, **how)):
            self.assertEqual(outside.current_names(), {"private.md"})
        (hidden / "linked.md").symlink_to(self.home / "nowhere")
        (runs / "elsewhere").symlink_to(self.home)
        self.assertEqual(outside.current_names(), {"private.md", "linked.md"})

    def test_existing_observation_returns_the_first_row_without_writing(self):
        first, status = log_decision_once("intervention_request", workstream="sample", card_id="card", why="Which file?")
        self.assertEqual(status, "written")
        found, status = log_decision_once("intervention_request", workstream="sample", card_id="card",
                                          existing=lambda rows: rows[0]["id"], late=lambda: self.fail("not a new request"))
        self.assertEqual((status, found["id"], found["why"]), ("existing", first["id"], "Which file?"))
        self.assertEqual([e.id for e in ledger.read("sample")], [first["id"]])
