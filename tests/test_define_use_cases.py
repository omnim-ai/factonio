"""Define's public input, the private inventory and the real worker handoff."""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT
from tests._repo_fixtures import _get_task, definition, interrupted_listing

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import run_files  # noqa: E402
from factonio.orchestrator import define_guardrails as dg  # noqa: E402
from factonio.verification.definition import DefinitionRefused  # noqa: E402


class TestPrivateNames(unittest.TestCase):
    NAMES = (("s1.md", "empty"), ("unit-a", "dir"), ("unit-a/late-count.md", "file"))

    @contextlib.contextmanager
    def inventory(self) -> Iterator[Path]:
        def lowest_free() -> int:
            fd = os.open(os.devnull, os.O_RDONLY)
            os.close(fd)
            return fd

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run" / "holdout"
            (root / "unit-a").mkdir(parents=True)
            (root / "s1.md").touch()
            (root / "unit-a" / "late-count.md").write_text("Private steps.\n")
            (Path(tmp) / "empty").mkdir()
            free = lowest_free()
            yield root
            self.assertEqual(lowest_free(), free, "every descriptor is closed")

    def refused(self, root: Path) -> None:
        with self.assertRaises(OSError) as stop:
            run_files.private_names(root)
        self.assertNotIsInstance(stop.exception, FileNotFoundError)
        self.assertRegex(str(stop.exception), r"^the hidden scenario directory could not be read \([^/]+\)$")
        self.assertNotRegex(str(stop.exception), r"late-count|unit-a|s1|secret")

    def test_only_what_was_never_there_is_empty(self):
        with self.inventory() as root:
            self.assertEqual((run_files.private_names(root), run_files.scan_scenarios(root)), (self.NAMES, self.NAMES))
            for absent in (root / "unit-b", root.parent / "none", root.parent / "none" / "holdout"):
                self.assertEqual(run_files.private_names(absent), ())
            self.assertEqual(run_files.private_names(root.parents[1] / "empty"), ())
            (root.parents[1] / "linked").symlink_to(root.parent)
            self.refused(root.parents[1] / "linked" / "holdout")

    def test_an_opened_inventory_that_fails_or_moves_is_refused_never_empty_or_partial(self):
        def failing(error: OSError) -> Any:
            return lambda root: mock.Mock(side_effect=error)

        def gone(root: Path) -> Any:
            return lambda: root.rename(root.with_name("away"))

        def relinked(root: Path) -> Any:
            return lambda: (gone(root)(), root.symlink_to(root.parents[1] / "empty"))

        def replaced(root: Path) -> Any:
            return lambda: (gone(root)(), root.mkdir())

        for make in (failing(FileNotFoundError(2, "secret", "/secret")), failing(PermissionError(13, "secret", "/secret")),
                     gone, relinked, replaced):
            for at in range(1, 5):  # both directories, listed twice
                with self.subTest(make=make, at=at), self.inventory() as root:
                    with interrupted_listing(root, make(root), at) as seen:
                        self.refused(root)
                    self.assertGreaterEqual(len(seen), at)

    def test_a_changing_inventory_is_refused_or_whole(self):
        def swapped(root: Path) -> None:
            (root / "unit-a").rename(root.parent / "away")
            (root / "unit-a").symlink_to(root.parents[1] / "empty")

        def moved(root: Path) -> None:
            (root / "unit-a" / "late-count.md").rename(root / "late-count.md")

        for change in (swapped, moved, lambda root: (root / "s2.md").touch(), lambda root: (root / "s1.md").unlink()):
            for at in range(1, 5):
                with self.subTest(change=change, at=at), self.inventory() as root:
                    try:
                        with interrupted_listing(root, lambda change=change, root=root: change(root), at):
                            names = run_files.private_names(root)
                    except OSError:
                        continue
                    self.assertIn(names, (self.NAMES, run_files.scan_scenarios(root)))
        with self.inventory() as root:  # between its listing and its own opening
            real, opened = os.open, []

            def overtaken(path: Any, *args: Any, **kw: Any) -> int:
                if path == "unit-a":
                    swapped(root)
                    opened.append(path)
                return real(path, *args, **kw)

            with mock.patch.object(os, "open", overtaken), \
                    mock.patch.object(os, "supports_dir_fd", os.supports_dir_fd | {overtaken}), \
                    interrupted_listing(root.parents[1] / "empty", mock.Mock(side_effect=AssertionError("a link was followed"))):
                self.refused(root)
            self.assertEqual(opened, ["unit-a"], "swapped once, just before its own opening")

    def test_private_references_in_either_view_refuse_the_definition_without_reading_scenarios(self):
        with self.inventory() as root:
            (root / "unit-a" / "late-count.md").chmod(0)
            path = root.parent / "definition.json"
            for leak in ("s1.md", "late-count.md", "unit-a/late-count.md", "holdout/secret.md", "hold\u200bout/secret.md",
                         str(root), "LATE-count.md", "late-\u200bcount.md"):
                for where in ("approach", "checks"):
                    with self.subTest(leak=leak, where=where):
                        draft = definition()
                        if where == "checks":
                            draft["criteria"][0][where] = [f"Run {leak}."]
                        else:
                            draft[where] = f"See {leak}."
                        path.write_text(json.dumps(draft))
                        with self.assertRaises(DefinitionRefused) as refused:
                            dg.read_definition(root.parent)
                        self.assertNotIn(leak, str(refused.exception))
                        self.assertNotRegex(str(refused.exception), r"(?i)late-count|holdout|/w/|secret|s1\.md")
            path.write_text(json.dumps(definition()))
            self.assertEqual(dg.read_definition(root.parent)[0], path.read_text())


def _claim(card_id: str) -> None:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        assert kb.claim_task(conn, card_id) is not None


def _handoff(card_id: str) -> list[str]:
    from factonio.entrypoints import agent_tools

    dg.clear_define_card_cache()
    with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card_id}):
        out = agent_tools.completion_directive(None, "kanban_complete", {"summary": "definition written"})
    if out is None or out["action"] == "modify":
        return []
    return [line[2:].partition(":")[0] for line in out["message"].splitlines() if line.startswith("- ")] or [out["message"]]


class TestDefinitionOnCards(unittest.TestCase):
    @contextlib.contextmanager
    def started(self) -> Iterator[tuple[Any, str]]:
        from tests import test_plan_review as plans

        self.addCleanup(dg.clear_define_card_cache)
        with plans._owner() as fx:
            card = fx.start()
            _claim(card)
            (fx.dir / "holdout").mkdir(exist_ok=True)
            (fx.dir / "holdout" / "s1.md").write_text("Given one, then one.\n")
            fx.write()
            yield fx, card

    def test_the_card_command_runs_from_an_unrelated_checkout(self):
        with self.started() as (fx, card), tempfile.TemporaryDirectory() as elsewhere:
            [command] = re.findall(r"^```sh\n(.+define_outcomes\.py.+)\n```$", _get_task(card).body, re.MULTILINE)
            self.assertTrue(command.startswith(f"{sys.executable} -B {PLUGIN_ROOT}/tools/define_outcomes.py validate "), command)
            (Path(elsewhere) / "tools").mkdir()
            (Path(elsewhere) / "factonio.py").write_text("raise SystemExit('the target checkout was imported')\n")
            done = subprocess.run(["sh", "-c", command], cwd=elsewhere, capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            self.assertFalse((fx.dir / "acceptance.md").exists())
            self.assertEqual(_handoff(card), [])

    def test_incomplete_cases_block_until_corrected_regardless_of_the_views(self):
        with self.started() as (fx, card):
            path = fx.dir / "definition.json"
            for key in ("start", "action", "expected"):
                draft = definition()
                del draft["criteria"][0]["cases"][0][key]
                path.write_text(json.dumps(draft))
                self.assertTrue(_handoff(card))
                fx.not_ready(self, "has not completed")
            fx.write()
            self.assertEqual((_handoff(card), fx.status()["state"]), ([], "auto"))
            version = fx.status()["version"]
            (fx.dir / "spec.md").write_text("Not the same promise")
            fx.write(approach="Copy, verify, then switch.")
            self.assertEqual(fx.status()["version"], version)
            self.assertEqual(_handoff(card), [])
            self.assertNotIn(fx.status()["version"], (None, version))
            self.assertNotIn("Not the same promise", (fx.dir / "spec.md").read_text())

    def test_only_a_safely_read_definition_can_be_submitted(self):
        with self.started() as (fx, card):
            path = fx.dir / "definition.json"
            target = fx.home / "target.json"
            target.write_bytes(path.read_bytes())
            for make in (lambda p: p.write_bytes(b"x" * (run_files.DOCUMENT_MAX_BYTES + 1)), lambda p: p.write_bytes(b"\xff"),
                         lambda p: p.symlink_to(target), os.mkfifo):
                path.unlink()
                make(path)
                self.assertTrue(_handoff(card))
                fx.not_ready(self, "has not completed")
            path.unlink()
            fx.write()
            self.assertEqual(_handoff(card), [])

    def test_scenario_names_that_cannot_be_listed_refuse_completion_and_review(self):
        for policy, ready in (("auto", "auto"), ("ask", "awaiting")):
            with self.subTest(policy=policy), self.started() as (fx, card):
                fx.policy(policy)
                self.assertEqual(_handoff(card), [])
                shown, private, away = fx.status(), fx.dir / "holdout", fx.dir / "away"
                self.assertEqual((shown["state"], fx.review()[0]), (ready, 0))
                private.rename(away)
                self.assertEqual(fx.status(), shown)
                self.assertEqual(_handoff(card), ["scenarios_missing"])
                for make in (lambda p: p.write_text("Private steps.\n"), lambda p: p.symlink_to(fx.dir / "nowhere"), os.mkfifo,
                             lambda p, target=away: p.symlink_to(target)):
                    make(private)
                    [refusal] = _handoff(card)
                    self.assertIn("the hidden scenario directory could not be read", refusal)
                    self.assertNotIn(str(fx.home), refusal)
                    fx.not_ready(self, "cannot be shared safely")
                    self.assertNotRegex(fx.status()["next_step"] + fx.review()[2], r"(?i)holdout|Rows move|Private steps")
                    private.unlink()
                private.mkdir()
                for target in (away, fx.dir / "nowhere"):
                    (private / "unit-a").symlink_to(target)
                    self.assertIn("could not be read", _handoff(card)[0])
                    fx.not_ready(self, "cannot be shared safely")
                    (private / "unit-a").unlink()
                private.rmdir()
                away.rename(private)
                self.assertEqual((fx.status(), _handoff(card)), (shown, []))

    def test_an_interrupted_scenario_listing_refuses_until_it_is_whole_again(self):
        with self.started() as (fx, card):
            self.assertEqual(_handoff(card), [])
            shown, private = fx.status(), fx.dir / "holdout"
            self.assertEqual((shown["state"], _handoff(card)), ("auto", []))
            for error in (FileNotFoundError(2, "gone", "/secret/s1.md"), PermissionError(13, "denied", "/secret/s1.md")):
                with self.subTest(error=error), interrupted_listing(private, mock.Mock(side_effect=error)):
                    [refusal] = _handoff(card)
                    unread = fx.status()
                    code, out, err = fx.review()
                    self.assertEqual((unread["ok"], set(unread), code, out), (False, {"ok", "error"}, 1, ""))
                    self.assertIn("the plan's state is unknown", unread["error"])
                    self.assertNotRegex(unread["error"] + err + refusal, r"secret|s1\.md|Rows move")
                    self.assertIn("the hidden scenario directory could not be read", refusal)
                self.assertEqual((fx.status(), _handoff(card)), (shown, []))
