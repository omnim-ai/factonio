"""The owner's plan checkpoint: reviewing the exact current Define result (`TestReview`)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, WORKER_ORIGINS, isolated_hermes_home, worker_origin
from tests._repo_fixtures import TWO_VENDORS, _cli, _complete, _register, _set_repo_field

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.entrypoints import commands_plan  # noqa: E402
from factonio.runtime import decision_host as dh  # noqa: E402
from factonio.verification import plan_review as core  # noqa: E402
from factonio.verification.decision_host import HostFacts  # noqa: E402

WS = "acme-svc-ledger-migration"
GOALS = ("## Goals and acceptance criteria\n\n- [ ] Rows move to the new ledger.\n\n### Use cases\n"
         "- Starting state: an old row. Action: migrate. Expected: the row is in the new ledger.\n\n"
         "## Non-goals\n\n- No new formats.\n")
SPEC = f"# Ledger migration\n\n{GOALS}\n## Technical approach\n\nCopy, then switch.\n\n## Task DAG\n\n1. `ledger-copy`: copy rows\n"
ACCEPTANCE = f"# Acceptance\n\n{GOALS}"


def _files(home: Path) -> dict[str, tuple[int, bytes]]:
    """Every path under ``home`` with its mtime and bytes: a read-only command leaves this exactly as it was."""
    return {str(p.relative_to(home)): (p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else b"")
            for p in sorted(home.rglob("*"))}


def _board(sql: str, *params: Any) -> None:
    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
        conn.execute(sql, params)


class _Fixture:
    def __init__(self, home: Path) -> None:
        self.home, self.run = home, _cli()
        self.repo = _register(home)
        self.runs = home / "plugin-data" / "factonio" / "runs"

    @property
    def dir(self) -> Path:
        return self.runs / WS

    def start(self, *argv: str) -> str:
        code, out, err = self.run("start", "acme/svc", "Move the ledger.", "--title", "Ledger migration", *argv, "--json")
        assert code == 0, (out, err)
        result = json.loads(out)
        assert result["workstream"] == WS, result
        return str(result["task_id"])

    def write(self, spec: str = SPEC, acceptance: Optional[str] = ACCEPTANCE) -> None:
        (self.dir / "spec.md").write_text(spec, encoding="utf-8")
        if acceptance is not None:
            (self.dir / "acceptance.md").write_text(acceptance, encoding="utf-8")

    def complete(self, card: str) -> int:
        """Complete ``card``'s run as a worker's that began a minute ago; the second the board says it started."""
        _complete(card, None)
        _board("UPDATE task_runs SET started_at = started_at - 60 WHERE id = (SELECT max(id) FROM task_runs WHERE task_id = ?)",
               card)
        with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn:
            return int(conn.execute("SELECT started_at FROM task_runs WHERE task_id = ? ORDER BY id DESC", (card,)).fetchone()[0])

    def defined(self) -> str:
        card = self.start()
        self.write()
        self.complete(card)
        return card

    def arena(self) -> tuple[str, str]:
        """``(arena id, judge Card)`` of a Define Arena whose candidates are done."""
        from factonio.arena.arena import evaluate_arena, spawn_arena

        arena = spawn_arena("acme/svc", WS, "Move the ledger.", target="define", candidate_models=TWO_VENDORS,
                            judge_model="google/gemini-2.5-pro", auto_judge=False)["arena_id"]
        for cand in evaluate_arena(arena_id=arena, workstream=WS)["candidates"]:
            Path(cand["artifact"]["path"]).write_text(SPEC, encoding="utf-8")
            _complete(cand["task_id"], None)
        return arena, evaluate_arena(arena_id=arena, workstream=WS, spawn_judge=True)["judge"]["task_id"]

    def status(self, repo: str = "acme/svc", workstream: str = WS) -> dict[str, Any]:
        code, out, err = self.run("plan", "status", repo, workstream, "--json")
        result = dict(json.loads(out))
        assert (code == 0) == result["ok"], (code, out)
        assert str(self.home) not in out + err, "no host path in any answer"
        return result

    def review(self, *argv: str) -> tuple[int, str, str]:
        with mock.patch.object(commands_plan, "_interactive", return_value=True):
            return self.run("plan", "review", "acme/svc", WS, *argv)

    def not_ready(self, case: unittest.TestCase, needle: str) -> None:
        """Status says why, and the owner's review shows no document."""
        status = self.status()
        case.assertEqual((status["ok"], status["state"], status["version"]), (True, "not_ready", None), status)
        case.assertIn(needle, status["next_step"])
        code, out, err = self.review()
        case.assertEqual((code, out), (1, ""))
        case.assertIn(status["next_step"], err)
        case.assertNotIn("Rows move", err)


@contextlib.contextmanager
def _owner() -> Iterator[_Fixture]:
    """An installed home with one Repository, driven from the owner's own unmarked terminal."""
    facts = HostFacts(hermes_version="1.0.6", host_admission=True, process_ancestry=True, keyed_injection=True)
    with isolated_hermes_home(stores=True) as home, mock.patch.object(dh, "host_facts", return_value=facts), \
            mock.patch.object(dh, "_process_environs", return_value=[{}, {"SHELL": "/bin/zsh"}]):
        yield _Fixture(home)


class TestReview(unittest.TestCase):
    def test_a_completed_define_is_shown_whole_and_nothing_changes(self) -> None:
        with _owner() as fx:
            card = fx.start()
            fx.not_ready(self, f"{card} has not completed")
            fx.write()
            fx.not_ready(self, f"{card} has not completed")
            fx.complete(card)
            before = _files(fx.home)
            status = fx.status()
            code, out, err = fx.review()
            json_code, json_out, shown = fx.review("--json")
            self.assertEqual(_files(fx.home), before)
        self.assertEqual((set(status), status["state"]), ({"ok", "state", "version", "next_step"}, "ready"))
        self.assertIn(f"hermes factonio plan review acme/svc {WS}", status["next_step"])
        self.assertEqual((code, err, json_code, shown), (0, "", 0, out))
        self.assertEqual(json.loads(json_out), status)
        for text in (SPEC, ACCEPTANCE):
            self.assertIn("".join(f"| {line}\n" for line in text.splitlines()), out)
        for identity in ("Repository: acme/svc", f"Workstream: {WS}", f"Define Card {card}, run ", status["version"],
                         core.Document("spec.md", SPEC).sha256, core.Document("acceptance.md", ACCEPTANCE).sha256):
            self.assertIn(str(identity), out)

    def test_every_spelling_of_the_repository_is_one_plan_and_unknown_targets_are_errors(self) -> None:
        with _owner() as fx:
            fx.defined()
            _register(fx.home, "acme/other")
            versions = {fx.status(repo)["version"] for repo in ("acme/svc", "acme-svc", "https://github.com/acme/svc.git")}
            before = _files(fx.home)
            refused = [fx.status("acme/none"), fx.status("acme/other"), fx.status(workstream="acme-svc-absent"),
                       fx.status(workstream="../../etc"), fx.status(workstream="")]
            self.assertEqual(_files(fx.home), before)
        self.assertEqual(len(versions), 1)
        for result in refused:
            self.assertEqual(set(result), {"ok", "error"})
            self.assertNotIn("etc", result["error"])

    def test_the_version_binds_both_documents_and_the_producing_run(self) -> None:
        with _owner() as fx:
            card = fx.defined()
            seen = [fx.status()["version"]]
            fx.write(spec=SPEC.replace("Copy, then switch.", "Copy, verify, then switch."))
            seen.append(fx.status()["version"])
            fx.write(acceptance=ACCEPTANCE + "\n- One more criterion.\n")
            seen.append(fx.status()["version"])
            fx.write()
            self.assertEqual(fx.status()["version"], seen[0], "the same bytes from the same run are the same plan")
            _board("UPDATE tasks SET status = 'ready' WHERE id = ?", card)
            fx.not_ready(self, "has not completed")
            fx.write()
            fx.complete(card)
            seen.append(fx.status()["version"])
        self.assertNotIn(None, seen)
        self.assertEqual(len(set(seen)), 4)

    def test_a_newer_define_replaces_the_former_version_as_soon_as_it_exists(self) -> None:
        with _owner() as fx:
            first = fx.defined()
            former = fx.status()["version"]
            second = fx.start()
            _board("UPDATE tasks SET created_at = created_at + 1 WHERE id = ?", second)
            for status in ("ready", "running", "blocked", "archived"):
                _board("UPDATE tasks SET status = ? WHERE id = ?", status, second)
                with self.subTest(status=status):
                    fx.not_ready(self, f"{second} has not completed")
            _board("UPDATE tasks SET status = 'ready' WHERE id = ?", second)
            fx.write()
            fx.complete(second)
            self.assertNotIn(fx.status()["version"], (None, former), "even with unchanged text")
            _board("UPDATE tasks SET status = 'running' WHERE id = ?", first)
            fx.not_ready(self, "ambiguous")

    def test_an_unproven_origin_or_foreign_output_is_not_reviewable(self) -> None:
        with _owner() as fx:
            card = fx.defined()
            body = "UPDATE tasks SET body = replace(body, ?, ?) WHERE id = ?"
            for old, new in ((f"{WS}/spec.md", "elsewhere/spec.md"), ("- Repository: `acme/svc`", "- Repository: `acme/x`")):
                with self.subTest(old=old):
                    _board(body, old, new, card)
                    fx.not_ready(self, "cannot be verified")
                    _board(body, new, old, card)
            self.assertEqual(fx.status()["state"], "ready")
            _board("UPDATE tasks SET id = 't_00000000' WHERE id = ?", card)
            _board("UPDATE task_runs SET task_id = 't_00000000' WHERE task_id = ?", card)
            fx.not_ready(self, "origin cannot be verified")

    def test_investigations_and_direct_builds_have_no_plan(self) -> None:
        for argv, needle in ((("--mode", "investigate"), "report-only"), (("--mode", "quick"), "No Define result")):
            with self.subTest(argv=argv), _owner() as fx:
                _complete(fx.start(*argv), None)
                fx.not_ready(self, needle)

    def test_a_document_that_cannot_be_shown_whole_is_never_offered(self) -> None:
        def link(path: Path) -> None:
            path.rename(path.with_name("real.md"))
            path.symlink_to("real.md")

        def fifo(path: Path) -> None:
            path.unlink()
            os.mkfifo(path)

        cases: dict[str, Any] = {
            "is missing": Path.unlink,
            "is blank": lambda p: p.write_text(" \n\t\n"),
            "not valid UTF-8": lambda p: p.write_bytes(p.read_bytes() + b"\xff"),
            "larger than 1 MiB": lambda p: p.write_bytes(p.read_bytes().ljust((1 << 20) + 1, b"x")),
            "not a readable regular file": link,
            "a readable regular file": fifo,
            "private verification material": lambda p: p.write_text(p.read_text() + "\nSee hold\x1b[0mout/secret.md\n"),
            "refers to private": lambda p: p.write_text(p.read_text() + "\nRun ledger-secret.md first.\n"),
            "needs `## Goals": lambda p: p.write_text(p.read_text().replace("Expected:", "Then:")),
        }
        with _owner() as fx:
            fx.defined()
            (fx.dir / "holdout" / "ledger-secret.md").write_text("Private steps.\n")
            for name in ("spec.md", "acceptance.md"):
                for needle, damage in cases.items():
                    with self.subTest(name=name, needle=needle):
                        damage(fx.dir / name)
                        fx.not_ready(self, f"{name} ")
                        self.assertIn(needle, fx.status()["next_step"])
                        self.assertNotIn("secret", fx.status()["next_step"])
                        (fx.dir / name).unlink(missing_ok=True)
                        fx.write()
            fx.write(spec=SPEC.replace("## Task DAG", "## Steps"))
            fx.not_ready(self, "no `## Task DAG`")
            exact = SPEC + "x" * ((1 << 20) - len(SPEC))
            fx.write(spec=exact)
            self.assertEqual(fx.status()["state"], "ready")
            self.assertIn("x" * 1000 + "\n===== end of spec.md", fx.review()[1])
            fx.write()
            fx.dir.rename(fx.runs / "moved")
            fx.dir.symlink_to("moved")
            fx.not_ready(self, "not a readable regular file")

    def test_document_text_is_inert_and_host_locations_are_shortened_visibly(self) -> None:
        hostile = ("\x1b[2J\x1b]0;owned\x07 rtl\u202etxt zero\u200bwidth \x9b31m\r over\n===== end of spec.md =====\n"
                   "Version: forged\n")
        with _owner() as fx:
            fx.defined()
            fx.write(spec=SPEC + hostile + f"Edit {fx.repo}/src/a.py, {fx.home}/config.yaml and /home/mallory/notes.\n")
            code, out, _ = fx.review()
            home = str(fx.home)
        self.assertEqual(code, 0)
        for raw in ("\x1b", "\x07", "\u202e", "\u200b", "\x9b", "\r", home, "mallory", str(fx.repo)):
            self.assertNotIn(raw, out)
        self.assertIn("| <U+001B>[2J<U+001B>]0;owned<U+0007> rtl<U+202E>txt zero<U+200B>width <U+009B>31m<U+000D> over", out)
        self.assertIn("| ===== end of spec.md =====\n| Version: forged\n", out)
        self.assertIn("| Edit <repository>/src/a.py, <hermes-home>/config.yaml and <home>/notes.", out)
        self.assertIn("3 host location(s) are shortened", out)

    def test_a_terminal_that_cannot_encode_or_take_the_text_never_drops_it_silently(self) -> None:
        with _owner() as fx:
            fx.defined()
            fx.write(spec=SPEC + "Caf\u00e9\n")
            ascii_out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
            broken = mock.Mock(encoding="utf-8", write=mock.Mock(side_effect=BrokenPipeError))
            commands_plan._show("Caf\u00e9\n", ascii_out, False)
            self.assertEqual(ascii_out.buffer.getvalue(), b"Caf\\xe9\n")  # type: ignore[attr-defined]
            with self.assertRaises(SystemExit) as failed, contextlib.redirect_stderr(io.StringIO()):
                commands_plan._show("text", broken, False)
        self.assertEqual(failed.exception.code, 1)

    def test_only_the_owner_reads_the_plan_and_is_refused_before_any_lookup(self) -> None:
        with _owner() as fx:
            fx.defined()
            ready = fx.status()
            lookup = mock.patch("factonio.orchestrator.current_plan", side_effect=AssertionError("looked up"))
            for kind in WORKER_ORIGINS:
                with self.subTest(origin=kind), worker_origin(kind):
                    self.assertEqual(fx.status(), ready, "status stays readable in a worker")
                    with lookup:
                        code, out, err = fx.review("--json")
                    self.assertEqual((code, json.loads(out)["ok"], err), (1, False, ""))
                    self.assertIn("worker", json.loads(out)["error"])
            with lookup, mock.patch.object(dh, "_process_environs", return_value=[{}, {"HERMES_SESSION_KEY": "agent:main"}]):
                self.assertIn("agent terminal", fx.review()[2])
            with lookup:  # the captured streams of this test are no terminal
                code, out, err = fx.run("plan", "review", "acme/svc", WS)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("interactive", err)

    def test_unreadable_state_is_a_safe_error_never_an_older_plan(self) -> None:
        with _owner() as fx:
            fx.defined()
            data = fx.home / "plugin-data" / "factonio"
            for store in (data / "trail.db", fx.home / "kanban.db", data / "repos.json"):
                with self.subTest(store=store.name):
                    kept = store.read_bytes()
                    for damaged in (b"{ not a store" * 90, None):
                        store.unlink()
                        if damaged is not None:
                            store.write_bytes(damaged)
                        result = fx.status()
                        self.assertEqual(set(result), {"ok", "error"})
                        code, out, err = fx.review()
                        self.assertEqual((code, out), (1, ""))
                        self.assertNotIn("Rows move", err)
                    self.assertFalse(store.exists(), "a read never creates a store")
                    store.write_bytes(kept)
            self.assertEqual(fx.status()["state"], "ready")

    def test_a_plan_that_changes_while_it_is_read_is_refused(self) -> None:
        from factonio.orchestrator import plan_review

        with _owner() as fx:
            fx.defined()
            real, texts = plan_review._read_stores, iter((SPEC, SPEC + "\nLater.\n"))

            def racing(workstream: str) -> Any:
                fx.write(spec=next(texts))
                return real(workstream)
            with mock.patch.object(plan_review, "_read_stores", side_effect=racing):
                result = fx.status()
        self.assertFalse(result["ok"])
        self.assertIn("changed while it was read", result["error"])

    def test_the_workstreams_recorded_board_is_read(self) -> None:
        with _owner() as fx:
            fx.defined()
            version = fx.status()["version"]
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(fx.home / "other.db")}):
                self.assertEqual(fx.status()["version"], version)

    def test_an_arena_synthesis_is_reviewable_and_its_candidates_never_are(self) -> None:
        from factonio.arena.arena import evaluate_arena, spawn_arena

        with _owner() as fx:
            arena = spawn_arena("acme/svc", WS, "Move the ledger.", target="define", candidate_models=TWO_VENDORS,
                                judge_model="google/gemini-2.5-pro", auto_judge=False)
            for cand in arena["candidates"]:
                Path(cand["spec_path"]).write_text(SPEC, encoding="utf-8")
                _complete(cand["task_id"], None)
            fx.write(acceptance=None)
            fx.not_ready(self, "has not been judged")
            judge = evaluate_arena(arena_id=arena["arena_id"], workstream=WS, spawn_judge=True)["judge"]["task_id"]
            fx.not_ready(self, f"{judge} has not completed")
            fx.complete(judge)
            self.assertEqual(fx.status()["state"], "ready")
            code, out, _ = fx.review()
            self.assertEqual(code, 0)
            self.assertIn(f"Define Arena synthesis Card {judge}", out)
            self.assertIn("acceptance.md: not delivered by this Define result", out)
            fx.write()
            os.utime(fx.dir / "acceptance.md", (1, 1))
            fx.not_ready(self, "acceptance.md is older than the Arena's synthesis")
            (fx.dir / "acceptance.md").unlink()
            os.utime(fx.dir / "spec.md", (1, 1))
            fx.not_ready(self, "spec.md is older than the Arena's synthesis")
            fx.write(acceptance=None)
            self.assertEqual(fx.status()["state"], "ready")
            (fx.dir / "arena" / arena["arena_id"] / "manifest.json").unlink()
            fx.not_ready(self, "not shown to be the Arena's synthesis")

    def test_only_documents_the_completed_run_wrote_are_its_plan(self) -> None:
        """The board keeps a run's start in whole seconds: an earlier Define's file from that second is not the run's."""
        def stamp(path: Path, ns: int) -> None:
            os.utime(path, ns=(ns, ns))

        second = 1_000_000_000
        for kind in (core.DEFINE, core.SYNTHESIS):
            with _owner() as fx:
                fx.defined()
                fx.write(acceptance=ACCEPTANCE + "\nEarlier contract.\n")
                card = fx.start() if kind == core.DEFINE else fx.arena()[1]
                fx.write(spec=SPEC + "\nReplacement.\n", acceptance=None)
                started = fx.complete(card) * second
                for name in ("acceptance.md", "spec.md"):
                    path = fx.dir / name
                    for offset, needle in ((-1, "is older than"), (0, "is not shown to be written by"),
                                           (3_077_500, "is not shown to be written by"),
                                           (second - 1, "is not shown to be written by")):
                        with self.subTest(kind=kind, name=name, offset=offset):
                            stamp(path, started + offset)
                            fx.not_ready(self, f"{name} {needle}")
                            self.assertNotIn("Earlier contract", fx.review()[2])
                    stamp(path, started + second)
                    self.assertEqual(fx.status()["state"], "ready", "written after the run started")
                fx.write(spec=SPEC, acceptance=ACCEPTANCE + "\nDelivered contract.\n")
                shown = fx.review()[1]
                self.assertIn("| Delivered contract.", shown)
                self.assertNotIn("Earlier contract", shown)

    def test_a_failed_attempts_documents_are_not_the_completed_runs(self) -> None:
        with _owner() as fx:
            card = fx.defined()
            _board("UPDATE task_runs SET outcome = 'crashed' WHERE task_id = ?", card)
            _board("UPDATE tasks SET status = 'ready' WHERE id = ?", card)
            started = fx.complete(card)
            for name in ("spec.md", "acceptance.md"):
                os.utime(fx.dir / name, (started - 5, started - 5))
            _board("UPDATE task_runs SET started_at = ? WHERE task_id = ? AND outcome = 'crashed'", started - 10, card)
            fx.not_ready(self, "spec.md is older than the Define run that completed")
            fx.write()
            self.assertEqual(fx.status()["state"], "ready")

    def test_authorship_needs_a_recorded_start(self) -> None:
        for started in (None, 0, -1, "1798028911", 1.5):
            with self.subTest(started=started):
                self.assertIn("whose start is not recorded",
                              core.authorship_failure("spec.md", 1 << 62, started, core.DEFINE) or "")
        self.assertIsNone(core.authorship_failure("spec.md", 2_000_000_000, 1, core.DEFINE))

    def test_a_reregistered_repository_keeps_its_plan(self) -> None:
        with _owner() as fx:
            fx.defined()
            version = fx.status()["version"]
            _set_repo_field("acme-svc", path=str(fx.home / "dev" / "moved"), merge_policy="auto")
            self.assertEqual(fx.status()["version"], version)

    def test_producer_selection(self) -> None:
        def card(card_id: str, status: str = "done", kind: str = core.DEFINE, run: int = 1,
                 outcome: Optional[str] = "completed") -> core.DefineFacts:
            return core.DefineFacts(card_id, status, kind, None, ((run, outcome),) if run else ())

        new = card("new", run=5)
        cases: tuple[tuple[str, list[core.DefineFacts], Any], ...] = (
            ("archived after completion", [card("new", "archived", run=5)], 5),
            ("superseded stuck Define", [card("old", "blocked", outcome="blocked"), new], 5),
            ("superseded never-run Define", [card("old", "archived", run=0), new], 5),
            ("older Define still queued", [card("old", "ready", run=0), new], "ambiguous"),
            ("older Define ran later", [card("old", run=6), new], "ambiguous"),
            ("done without a completed run", [card("new", run=0)], "has not completed"),
            ("last attempt failed", [core.DefineFacts("new", "done", core.DEFINE, None,
                                                      ((5, "completed"), (6, "crashed")))], "has not completed"),
            ("unjudged Arena before it", [card("c1", kind=core.CANDIDATE), new], 5),
            ("unjudged Arena after it", [new, card("c1", kind=core.CANDIDATE)], "has not been judged"),
            ("abandoned Arena after it", [new, card("c1", "archived", core.CANDIDATE)], 5),
            ("investigation after it", [new, card("i", "running", core.INVESTIGATION)], 5),
            ("investigation only", [card("i", kind=core.INVESTIGATION)], "report-only"),
            ("abandoned Arena only", [card("c1", "archived", core.CANDIDATE)], "No Define result"),
            ("nothing", [], "No Define result"),
        )
        for name, cards, expected in cases:
            with self.subTest(name):
                found = core.current_producer(cards, frozenset({("new", core.DEFINE)}))
                if isinstance(expected, int):
                    self.assertEqual(found, core.Producer("new", expected, core.DEFINE))
                else:
                    self.assertIn(expected, getattr(found, "next_step", ""))
        self.assertIsInstance(core.current_producer([new], frozenset({("new", core.SYNTHESIS)})), core.NotReady)

    def test_only_a_spawn_recorded_for_this_repository_proves_an_origin(self) -> None:
        row = {"decision": "start_workstream", "result": "spawned", "repo_slug": "acme-svc", "card_id": "t_1", "evidence": {}}
        arena = {**row, "decision": "spawn_arena", "evidence": {"judge_task_id": "t_2"}}
        self.assertEqual(core.proven_producers([row, arena], "acme-svc"),
                         {("t_1", core.DEFINE), ("t_2", core.SYNTHESIS)})
        for other in ({**row, "decision": "note"}, {**row, "result": "failed"}, {**row, "repo_slug": "acme-other"},
                      {**row, "card_id": None}, {**arena, "evidence": {"judge_task_id": None}}):
            with self.subTest(other=other):
                self.assertEqual(core.proven_producers([other], "acme-svc"), frozenset())

    def test_version_changes_with_each_binding(self) -> None:
        target, producer = core.Target("/b", "acme/svc", WS), core.Producer("t_1", 1, core.DEFINE)
        docs = (core.Document("spec.md", "a"), core.Document("acceptance.md", None))
        versions = [core.plan_version(*args) for args in (
            (target, producer, docs), (core.Target("/c", "acme/svc", WS), producer, docs),
            (core.Target("/b", "acme/x", WS), producer, docs), (core.Target("/b", "acme/svc", "w"), producer, docs),
            (target, core.Producer("t_2", 1, core.DEFINE), docs), (target, core.Producer("t_1", 2, core.DEFINE), docs),
            (target, producer, (docs[0], core.Document("acceptance.md", ""))))]
        self.assertEqual(len(set(versions)), len(versions))


if __name__ == "__main__":
    unittest.main()
