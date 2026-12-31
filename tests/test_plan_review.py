"""The owner's plan checkpoint: reviewing the exact current Define result (`TestReview`), deciding on it before any
Build (`TestCheckpoint`), returning it to Define (`TestRevision`) and the Design between plan and Build, which stays its
own decision (`TestIndependentDesign`)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import stat
import sys
import threading
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._desktop_plan_cases import DesktopPlanCases
from tests._env import PLUGIN_ROOT, WORKER_ORIGINS, isolated_hermes_home, worker_origin
from tests._mechanical_verify import change_base_stub, skipped_mechanical_verify
from tests._repo_fixtures import (
    TWO_VENDORS, _cli, _complete, _get_task, _register, _set_repo_field, _store, _task_count, _tools, _trail_rows, unstamp_define,
)

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.entrypoints import commands_plan  # noqa: E402
from factonio.runtime import decision_host as dh  # noqa: E402
from factonio.verification import decision_host as core_dh  # noqa: E402
from factonio.verification import plan_review as core  # noqa: E402
from factonio.verification.decision_host import HostFacts  # noqa: E402

WS = "acme-svc-ledger-migration"
GOALS = ("## Goals and acceptance criteria\n\n- [ ] Rows move to the new ledger.\n\n### Use cases\n"
         "- Starting state: an old row. Action: migrate. Expected: the row is in the new ledger.\n\n"
         "## Non-goals\n\n- No new formats.\n")
SPEC = f"# Ledger migration\n\n{GOALS}\n## Technical approach\n\nCopy, then switch.\n\n## Verification commands\n\n- Run: `ledger check`\n\n## Task DAG\n\n1. `ledger-copy`: copy rows\n"
ACCEPTANCE = f"{GOALS}\n## Verification commands\n\n- Run: `ledger check`\n\n"


def _files(home: Path) -> dict[str, tuple[int, bytes]]:
    """Every path under ``home`` with its mtime and bytes: a read-only command leaves this exactly as it was."""
    return {str(p.relative_to(home)): (p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else b"")
            for p in sorted(home.rglob("*"))}


def _board(sql: str, *params: Any) -> None:
    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
        conn.execute(sql, params)


# The request text `CHOICE_EFFECTS` was released with: requests recorded under it may still wait for delivery.
RELEASED_REQUEST = {core.REQUEST_CHANGES: (
    "This exact plan can no longer be approved. The whole plan goes back to Define in this Workstream as one new Define "
    "Card with this feedback and the original request, and Build waits until you approve its replacement. No Build starts, "
    "no Retry is spent and no other approval changes.")}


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

    def complete(self, card: str, **meta: Any) -> int:
        """Complete ``card``'s run as a worker's that began a minute ago; the second the board says it started."""
        _complete(card, None, **meta)
        _board("UPDATE task_runs SET started_at = started_at - 60 WHERE id = (SELECT max(id) FROM task_runs WHERE task_id = ?)",
               card)
        with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn:
            return int(conn.execute("SELECT started_at FROM task_runs WHERE task_id = ? ORDER BY id DESC", (card,)).fetchone()[0])

    def defined(self, **meta: Any) -> str:
        card = self.start()
        self.write()
        self.complete(card, **meta)
        return card

    def tool(self, name: str, **args: Any) -> dict[str, Any]:
        return dict(json.loads(_tools()[name]["handler"]({"repo": "acme/svc", "workstream": WS, **args})))

    def design(self, **args: Any) -> str:
        """A new Design Card."""
        result = self.tool("factonio_spawn_design", title="Ledger screen", **args)
        assert result["ok"], result
        return str(result["task_id"])

    def designed(self, **args: Any) -> str:
        """A completed Design Card that wrote its own `DESIGN.md`."""
        card = self.design(**args)
        self.finish_design(card)
        return card

    def finish_design(self, card: str) -> None:
        """Write ``card``'s `DESIGN.md` where its own header says and complete it."""
        [output] = re.findall(r"^- (?:Canonical d|D)esign output directory: `(.+)`$", _get_task(card).body, re.MULTILINE)
        (Path(output) / "DESIGN.md").write_text(f"# Design of {card}\n", encoding="utf-8")
        _complete(card, None)

    def decide_design(self, card: Optional[str], decision: str = "design_approved", **args: Any) -> dict[str, Any]:
        call = {"decision": decision, "phase": "design", "workstream": WS, "card_id": card, "why": "The owner said so", **args}
        result = dict(json.loads(_tools()["factonio_log_decision"]["handler"](call)))
        assert result["ok"], result
        return result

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
        with mock.patch("factonio.entrypoints.commands_decision_host._interactive", return_value=True):
            return self.run("plan", "review", "acme/svc", WS, *argv)

    def owner(self, *argv: str, typed: Any = None) -> tuple[int, str, str]:
        """An owner command that types back the prefix it is shown (or ``typed``; an exception is raised instead)."""
        shown: list[str] = []
        real = commands_plan._show

        def show(text: str, display: Any, as_json: bool) -> None:
            shown.append(text)
            real(text, display, as_json)

        def answer() -> str:
            if isinstance(typed, BaseException):
                raise typed
            asked = re.findall(r"Type ([0-9a-f]{8}) to confirm", "".join(shown))
            return typed if isinstance(typed, str) else asked[-1]
        with mock.patch("factonio.entrypoints.commands_decision_host._interactive", return_value=True), \
                mock.patch.object(commands_plan, "_show", side_effect=show), \
                mock.patch("builtins.input", side_effect=answer):
            return self.run("plan", *argv)

    def policy(self, value: str) -> None:
        code, out, err = self.owner("policy", "acme/svc", "--set", value, "--json")
        assert code == 0 and json.loads(out)["plan_approval"] == value, (out, err)

    def choose(self, choice: str, *argv: str, **kw: Any) -> dict[str, Any]:
        code, out, _ = self.owner("review", "acme/svc", WS, "--choice", choice, *argv, "--json", **kw)
        result = dict(json.loads(out))
        assert (code == 0) == result["ok"], (code, out)
        return result

    def request(self, why: str = "Add a rollback step.", **kw: Any) -> dict[str, Any]:
        return self.choose("request-changes", "--why", why, **kw)

    def revisions(self) -> list[tuple[str, str]]:
        """``(id, body)`` of every Card stamped as a plan revision, in any status."""
        with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn:
            return list(conn.execute("SELECT id, body FROM tasks WHERE body LIKE '%- Revises plan version%'"))

    def decisions(self) -> list[dict[str, Any]]:
        return _trail_rows("plan_decision", WS)[::-1]

    def build(self, **args: Any) -> dict[str, Any]:
        """A direct `factonio_spawn_build` tool call, with no Define parent."""
        call = {"repo": "acme/svc", "workstream": WS, "title": "Copy rows", "body": "Copy the rows.", **args}
        return dict(json.loads(_tools()["factonio_spawn_build"]["handler"](call)))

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


class TestPlanCore(DesktopPlanCases):
    """The pure decisions of `verification/plan_review.py` on typed facts: no store, file or command, so its mutants run
    against this class alone (`.factonio/mutation_manifest.json`)."""

    TARGET, PRODUCER = core.Target("/b", "acme/svc", WS), core.Producer("t_1", 1, core.DEFINE)

    def test_authorship_needs_a_recorded_start(self) -> None:
        for started in (None, 0, -1, "1798028911", 1.5):
            with self.subTest(started=started):
                self.assertIn("whose start is not recorded",
                              core.authorship_failure("spec.md", 1 << 62, started, core.DEFINE) or "")
        self.assertIsNone(core.authorship_failure("spec.md", 2_000_000_000, 1, core.DEFINE))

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
                      {**row, "card_id": None}, {**row, "card_id": ""}, {**row, "card_id": 7},
                      {**arena, "evidence": {"judge_task_id": None}}):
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

    def test_state_follows_only_the_newest_owner_choice_on_these_exact_terms(self) -> None:
        target, producer = core.Target("/b", "acme/svc", WS), core.Producer("t_1", 1, core.DEFINE)
        docs = (core.Document("spec.md", "a"), core.Document("acceptance.md", None))
        version, period = core.plan_version(target, producer, docs), "a" * 32

        def row(choice: str = "approve", **other: Any) -> dict[str, Any]:
            evidence = {"schema": 1, "choice": choice, "version": version, "period": period, **other.pop("evidence", {})}
            return {"id": "d_1", "decision": "plan_decision", "actor": "cli", "phase": "define", "repo_slug": "acme-svc",
                    "evidence": evidence, **other}
        cases: tuple[tuple[str, list[dict[str, Any]], str], ...] = (
            ("none", [], "awaiting"), ("approve", [row()], "approved"), ("hold", [row("hold")], "held"),
            ("later hold", [row(), row("hold")], "held"), ("later approve", [row("hold"), row()], "approved"),
            ("other version", [row(evidence={"version": "f" * 64})], "awaiting"),
            ("other period", [row(evidence={"period": "b" * 32})], "awaiting"),
            ("newer choice on another version", [row(), row("hold", evidence={"version": "f" * 64})], "awaiting"),
            ("unknown choice", [row(), row("maybe")], "awaiting"),
            ("unknown schema", [row(), row(evidence={"schema": 2})], "awaiting"),
            ("unreadable evidence", [row(), {**row(), "evidence": None}], "awaiting"),
            ("agent", [row(actor="orchestrator")], "awaiting"), ("worker", [row(actor="worker")], "awaiting"),
            ("another phase", [row(phase="build")], "awaiting"), ("another name", [row(decision="note")], "awaiting"),
            ("another Repository", [row(repo_slug="acme-x")], "awaiting"),
            ("unrelated later rows", [row(), row("hold", actor="human"), row("hold", decision="note")], "approved"),
        )
        for name, rows, state in cases:
            with self.subTest(name):
                choices = core.owner_choices(rows, "acme-svc")
                plan = core.Plan(target, producer, docs, checkpoint=core.Checkpoint("ask", period, choices))
                self.assertEqual(core.plan_state(plan), state)
                self.assertEqual(core.build_refusal(plan) is None, state == "approved")
                auto = core.Plan(target, producer, docs, checkpoint=core.Checkpoint("auto", None, choices))
                self.assertEqual((core.plan_state(auto), core.build_refusal(auto)), ("auto", None))
                self.assertEqual(core.choice_verdict(auto, "approve").code, "auto")
                waiting = core.Plan(target, core.NotReady("Wait."), checkpoint=plan.checkpoint)
                self.assertEqual((core.plan_state(waiting), core.build_refusal(waiting)), ("not_ready", "Wait."))
                self.assertEqual(core.choice_verdict(waiting, "approve").code, "not_ready")
                expected = {"awaiting": ("allowed", "allowed"), "held": ("allowed", "standing"),
                            "approved": ("standing", "settled")}[state]
                self.assertEqual(tuple(core.choice_verdict(plan, c).code for c in ("approve", "hold")), expected)
                for verdict in (core.choice_verdict(p, c) for p in (plan, auto, waiting) for c in ("approve", "hold")):
                    self.assertEqual(verdict.allowed, verdict.code == "allowed")
        unknown = core.choice_verdict(plan, "maybe")
        self.assertEqual((unknown.allowed, unknown.code), (False, "unknown_choice"))

    def test_confirmation_terms_change_with_each_binding(self) -> None:
        def digest(choice: str = "approve", board: str = "/b", repo: str = "acme/svc", run: int = 1, text: str = "a",
                   period: str = "p", earlier: int = 0) -> str:
            earlier_choices = (core.OwnerChoice("d", "hold", "v", "p"),) * earlier
            plan = core.Plan(core.Target(board, repo, WS), core.Producer("t_1", run, core.DEFINE),
                             (core.Document("spec.md", text),), checkpoint=core.Checkpoint("ask", period, earlier_choices))
            return core_dh.intent_digest(core.choice_terms(plan, choice))
        terms = [digest(), digest("hold"), digest(board="/c"), digest(repo="acme/x"), digest(run=2), digest(text="b"),
                 digest(period="q"), digest(earlier=1)]
        self.assertEqual(len(set(terms)), len(terms))
        policy = [core_dh.intent_digest(core.policy_terms(*args)) for args in (
            ("acme/svc", "auto", None, "ask"), ("acme/x", "auto", None, "ask"), ("acme/svc", "invalid", None, "ask"),
            ("acme/svc", "ask", "p", "auto"), ("acme/svc", "ask", "q", "auto"))]
        self.assertEqual(len(set(policy)), len(policy))
        with self.assertRaises(ValueError):
            core.policy_terms("acme/svc", "auto", None, "off")

    def test_a_request_settles_its_version_for_every_later_choice(self) -> None:
        target, producer = core.Target("/b", "acme/svc", WS), core.Producer("t_1", 1, core.DEFINE)
        version = core.plan_version(target, producer, ())

        def codes(*choices: core.OwnerChoice) -> list[tuple[bool, str]]:
            plan = core.Plan(target, producer, checkpoint=core.Checkpoint("ask", "p", choices))
            self.assertEqual(core.plan_state(plan), "changes_requested")
            self.assertIsNotNone(core.build_refusal(plan))
            verdicts = [core.choice_verdict(plan, "approve"), core.choice_verdict(plan, "hold"),
                        core.choice_verdict(plan, "request-changes", "W"), core.choice_verdict(plan, "request-changes", "X")]
            return [(verdict.allowed, verdict.code) for verdict in verdicts]
        request = core.OwnerChoice("d_1", "request-changes", version, "p", "t_1", {"inputs": {"why": "W"}})
        settled, again = (False, "settled"), (True, "allowed")
        self.assertEqual(codes(request), [settled, settled, (False, "standing"), settled])
        for later in (core.OwnerChoice("d_2", "approve", "f" * 64, "p"), core.OwnerChoice("d_2", "", "", "")):
            self.assertEqual(codes(request, later), [settled, settled, again, again])

    def test_only_a_proven_stamped_card_is_shown_as_the_revision(self) -> None:
        stamp = core.revision_stamp("a" * 64, "d_0123456789ab")
        self.assertEqual(core.revision_decision(f"## Card\n{stamp}"), "d_0123456789ab")
        for header in ("", stamp.replace("- Rev", "> - Rev"), stamp.replace("d_0123456789ab", "d_x")):
            self.assertIsNone(core.revision_decision(header))
        card = core.DefineFacts("t_2", "ready", core.DEFINE, None, (), decision_id="d_0123456789ab")
        for proven, revision in ((frozenset({("t_2", core.DEFINE)}), core.Revision("t_2", "d_0123456789ab")), (frozenset(), None)):
            result = core.current_producer([card], proven)
            assert isinstance(result, core.NotReady)
            self.assertEqual(result.revision, revision)
            shown = {policy: core.plan_status(core.Plan(self.TARGET, result, checkpoint=core.Checkpoint(policy)))["next_step"]
                     for policy in ("ask", "auto")}
            self.assertEqual(shown["auto"], result.next_step)
            self.assertNotIn("waits", shown["auto"])
            wait = " New Design and Build work waits until the owner approves the revised plan." if revision else ""
            self.assertEqual(shown["ask"], result.next_step + wait)
        self.assertEqual(core.proven_producers([{"decision": "spawn_revision", "result": "spawned", "repo_slug": "acme-svc",
                                                 "card_id": "t_2", "evidence": {}}], "acme-svc"), {("t_2", core.DEFINE)})

        def replay(policy: str = "ask", period: str = "p", why: str = "W", decision: str = "d_0123456789ab",
                   choices: int = 1) -> Optional[core.Revision]:
            choice = core.OwnerChoice(decision, "request-changes", "v", period, "t_1", {"inputs": {"why": why}})
            plan = core.Plan(core.Target("/b", "acme/svc", WS), core.NotReady("Wait.", core.Revision("t_2", "d_0123456789ab")),
                             checkpoint=core.Checkpoint(policy, "p", (choice,) * choices))
            return core.delivered_request(plan, "W")
        self.assertEqual(replay(), core.Revision("t_2", "d_0123456789ab"))
        for other in ({"policy": "auto"}, {"period": "q"}, {"why": "X"}, {"decision": "d_1"}, {"choices": 0}):
            self.assertIsNone(replay(**other))  # type: ignore[arg-type]

    def test_a_write_is_the_runs_only_after_the_second_it_started(self) -> None:
        for kind, result in ((core.DEFINE, "the Define run that completed"), (core.SYNTHESIS, "the Arena's synthesis")):
            for written, failure in ((9_999_999_999, f"spec.md is older than {result}"),
                                     (10_999_999_999, f"spec.md is not shown to be written by {result}: it dates from the "
                                                      "second that run started"), (11_000_000_000, None)):
                with self.subTest(kind=kind, written=written):
                    self.assertEqual(core.authorship_failure("spec.md", written, 10, kind), failure)

    def test_the_kind_of_a_define_card(self) -> None:
        def arena(role: str) -> str:
            return f"- Arena: `ar_012345` (role=`{role}`, target=`define`, vendor=`openai`)"
        for header, mode, expected in (("", "feature", (core.DEFINE, None)), ("", "investigate", (core.INVESTIGATION, None)),
                                       (arena("candidate"), "feature", (core.CANDIDATE, "ar_012345")),
                                       (arena("judge"), "investigate", (core.SYNTHESIS, "ar_012345"))):
            with self.subTest(header=header, mode=mode):
                self.assertEqual(core.define_kind(header, mode), expected)

    def test_each_state_names_its_own_next_step(self) -> None:
        def step(*choices: str, policy: str = "ask", period: Optional[str] = "p", chosen_in: str = "p") -> str:
            plan = core.Plan(self.TARGET, self.PRODUCER)
            rows = tuple(core.OwnerChoice("d_1", choice, str(plan.version), chosen_in) for choice in choices)
            return str(core.plan_status(core.Plan(self.TARGET, self.PRODUCER,
                                                  checkpoint=core.Checkpoint(policy, period, rows)))["next_step"])
        for shown, start in ((step(policy="auto", period=None), "Build does not wait for the owner."),
                             (step("approve"), "The owner approved this exact plan."),
                             (step(), "New Design and Build work waits for the owner's approval. The owner reads"),
                             (step("hold"), "The owner holds this plan, so new Design and Build work waits."),
                             (step(period=None), "New Design and Build work waits for the owner's approval, but the setting "
                                                 "was not turned on")):
            with self.subTest(start=start):
                self.assertTrue(shown.startswith(start), shown)
        self.assertIn("No Define Card delivers the request yet.", step("request-changes"))
        self.assertIn("That request no longer applies", step("request-changes", chosen_in="q"))
        unset = core.choice_verdict(core.Plan(self.TARGET, self.PRODUCER, checkpoint=core.Checkpoint("ask")), "approve")
        self.assertEqual((unset.allowed, unset.code), (False, "no_period"))

    def test_only_feedback_that_reaches_define_as_given_is_accepted(self) -> None:
        for why in ("W", "Add it.\n\tThen test it.", "Caf\u00e9", "x" * core.FEEDBACK_MAX_CHARS):
            self.assertIsNone(core.feedback_failure(why), why[:20])
        for why in (None, 7, "", " \n\t", "x" * (core.FEEDBACK_MAX_CHARS + 1), "a\x1b[31m", "a\rb", "a\u202e", "a\u3164",
                    "a\udcff", "see holdout/a.md", "password: marker", "see /home/mallory/x"):
            with self.subTest(why=str(why)[:20].encode("ascii", "backslashreplace")):
                self.assertTrue((core.feedback_failure(why) or "").startswith("--why must be 1 to 4000 characters"))

    def test_a_request_is_due_only_on_the_terms_its_row_recorded(self) -> None:
        docs = (core.Document("spec.md", "a"), core.Document("acceptance.md", None))

        def plan(*choices: core.OwnerChoice, policy: str = "ask", period: str = "p") -> core.Plan:
            return core.Plan(self.TARGET, self.PRODUCER, docs, checkpoint=core.Checkpoint(policy, period, choices))

        def recorded(*earlier: core.OwnerChoice, why: str = "W", card: str = "t_1", **changed: Any) -> core.OwnerChoice:
            """The row the owner's request leaves after ``earlier`` choices, then ``changed`` behind its back."""
            shown = plan(*earlier)
            evidence = core.decision_evidence(shown, core.choice_terms(shown, "request-changes", why))
            return core.OwnerChoice("d_2", "request-changes", str(shown.version), "p", card, {**evidence, **changed})
        held = core.OwnerChoice("d_1", "hold", str(plan().version), "p")
        for earlier in ((), (held,)):
            request = recorded(*earlier)
            self.assertEqual(core.request_due(plan(*earlier, request), "d_2"), request)
        request = recorded()
        with mock.patch.object(core, "CHOICE_EFFECTS", RELEASED_REQUEST):
            released = recorded()
        self.assertEqual(core.request_due(plan(released), "d_2"), released, "recorded before an upgrade")
        with mock.patch.object(core, "CHOICE_EFFECTS", {core.REQUEST_CHANGES: "Never released."}):
            other_terms = recorded()
        refused: dict[str, core.Plan] = {
            "other terms": plan(other_terms),
            "nothing requested": plan(), "only held": plan(held), "another choice followed": plan(request, held),
            "an unseen earlier choice": plan(held, request), "setting off": plan(request, policy="auto"),
            "new enabling period": plan(request, period="q"), "another Card": plan(recorded(card="t_9")),
            "another run": plan(recorded(run_id=9)), "other feedback": plan(recorded(inputs={"why": "X"})),
            "unsafe feedback": plan(recorded(why="see holdout/a.md")),
        }
        for name, other in refused.items():
            with self.subTest(name):
                self.assertIsNone(core.request_due(other, "d_2"))
        self.assertIsNone(core.request_due(plan(request), "d_1"), "another decision")
        self.assertEqual(core.choice_terms(plan(), "approve").inputs, {})

    def test_the_feedback_is_quoted_on_the_revision_card(self) -> None:
        request = core.OwnerChoice("d_1", "request-changes", "v", "p", "t_1", {"inputs": {"why": "One.\n## Request\nTwo."}})
        section = core.revision_section(core.Plan(self.TARGET, self.PRODUCER), request)
        self.assertIn("Define Card `t_1` delivered and requested changes (decision `d_1`)", section)
        self.assertIn("quoted:\n\n> One.\n> ## Request\n> Two.\n\n", section)

    def test_text_is_shown_inert_and_whole(self) -> None:
        places = {"/srv/a": "<home-a>", "/srv/a/repo": "<repository>"}
        for text, lines, shortened in (
                ("a\tb\r\n\nc", ["a\tb", "", "c"], 0), ("a\n", ["a"], 0), ("", [], 0),
                ("\x1b\u202e\u3164\u00e9", ["<U+001B><U+202E><U+3164>\u00e9"], 0),
                ("/srv/a/repo/x /srv/a/y /srv/a-b", ["<repository>/x <home-a>/y /srv/a-b"], 2),
                ("/srv/a /home/mallory/n /root/k", ["<home-a> <home>/n <home>/k"], 3)):
            with self.subTest(text=text):
                self.assertEqual(core.inert_lines(text, places), (lines, shortened))

    def test_a_review_is_every_line_behind_its_identity(self) -> None:
        docs = (core.Document("spec.md", "One\n/srv/a/x\n"), core.Document("acceptance.md", None))
        plan = core.Plan(self.TARGET, self.PRODUCER, docs, {"/srv/a": "<repository>"})
        shown = core.render_review(plan)
        self.assertEqual(shown, (
            "Plan review: preview only. Nothing is recorded, approved or started.\nRepository: acme/svc\n"
            f"Workstream: {WS}\nProduced by: Define Card t_1, run 1\nVersion: {plan.version}\nState: auto\n"
            f"spec.md: sha256 {docs[0].sha256}, 13 bytes, 2 lines\nacceptance.md: not delivered by this Define result\n"
            "1 host location(s) are shortened to a <label>; the rest of each path is shown.\n"
            "Each document line starts with '| '. Control and invisible characters show as <U+XXXX>.\n\n"
            "===== spec.md =====\n| One\n| <repository>/x\n===== end of spec.md =====\n"))
        self.assertTrue(core.render_review(plan, "hold").startswith(
            "Plan review: read this exact plan before you confirm 'hold'. Nothing is recorded until you do.\n"))

    def test_when_a_design_is_due_and_which_one_counts(self) -> None:
        def card(card_id: str = "t_1", status: str = "done", run: int = 1, outcome: Optional[str] = "completed", *,
                 kind: str = core.DEFINE, version: Optional[str] = "v", follows: bool = True,
                 key: Optional[str] = None) -> core.DesignFacts:
            return core.DesignFacts(card_id, status, kind, None, ((run, outcome),), version, follows, key)

        approve, revise = {"t_1": "approve_design"}, {"t_1": "request_design_revision"}
        candidate = card("t_2", kind=core.CANDIDATE)
        cases: tuple[tuple[str, list[core.DesignFacts], dict[str, str], dict[str, Any], Optional[str]], ...] = (
            ("no ui", [], {}, {"ui": False}, None),
            ("no signal", [], {}, {"ui": None}, None),
            ("ui, provider off", [], {}, {"enabled": False}, None),
            ("ui", [], {}, {}, "has none"),
            ("undecided", [card()], {}, {}, "waits for the owner's Design decision"),
            ("other Card", [card()], {"t_9": "approve_design"}, {}, "waits for the owner's Design decision"),
            ("unknown policy", [card()], {}, {"approval": "maybe"}, "waits for the owner's Design decision"),
            ("approved", [card()], approve, {}, "t_1"),
            ("approved, archived", [card(status="archived")], approve, {}, "t_1"),
            ("auto", [card()], {}, {"approval": "auto"}, "t_1"),
            ("auto, revision", [card()], revise, {"approval": "auto"}, "revision of Design Card t_1"),
            ("ask, revision", [card()], revise, {}, "revision of Design Card t_1"),
            ("no stamp", [card(version=None)], approve, {}, "not made for this exact approved plan"),
            ("other plan", [card(version="w")], approve, {}, "not made for this exact approved plan"),
            ("blocked run", [card(outcome="blocked")], approve, {}, "has not completed"),
            ("reopened", [card(status="ready")], approve, {}, "has not completed"),
            ("commissioned, no ui", [card()], {}, {"ui": False}, "waits for the owner's Design decision"),
            ("commissioned, off", [card()], {}, {"enabled": False}, "waits for the owner's Design decision"),
            ("other plan, off", [card(version="w")], approve, {"enabled": False}, None),
            ("other plan, off, no signal", [card(version="w")], approve, {"enabled": False, "ui": None}, None),
            ("newer for another plan, off", [card(), card("t_2", version="w")], approve, {"enabled": False}, "t_1"),
            ("withdrawn, no ui", [card(status="archived", outcome=None)], {}, {"ui": False}, None),
            ("withdrawn, ui", [card(status="archived", outcome=None)], {}, {}, "has not completed"),
            ("earlier Define's, no ui", [card(follows=False, version="w")], {}, {"ui": False}, None),
            ("earlier Define's, no signal", [card(follows=False, version="w")], {}, {"ui": None}, "not made for"),
            ("unfinished replacement", [card(), card("t_2", "running", 2, None)], approve, {}, "t_2 has not completed"),
            ("withdrawn replacement", [card(), card("t_2", "archived", 2, None)], approve, {}, "t_2 has not completed"),
            ("open earlier", [card("t_0", "running", 0, None), card()], approve, {}, "t_1"),
            ("earlier ran again", [card("t_0", run=2), card()], approve, {}, "t_1"),
            ("blocked earlier", [card("t_0", "blocked", 0, "blocked"), card()], approve, {}, "t_1"),
            ("open Arena", [card(), candidate], approve, {}, "has not been judged"),
            ("open Arena, no ui", [candidate], {}, {"ui": False}, "has not been judged"),
            ("withdrawn Arena", [card("t_2", "archived", kind=core.CANDIDATE)], {}, {"ui": False}, None),
            ("judged Arena", [candidate, card(kind=core.SYNTHESIS)], approve, {}, "t_1"),
        )
        for name, designs, choices, facts, expected in cases:
            with self.subTest(name):
                known = {"ui": True, "enabled": True, "approval": "ask", **facts}
                try:
                    found = core.due_design("v", designs, choices, **known)
                    result = found and found.card_id
                except core.PlanRefused as exc:
                    self.assertNotIn(expected, (None, "t_1"), f"nothing refuses this: {exc}")
                    self.assertIn(str(expected), str(exc))
                    continue
                self.assertEqual(result, expected)
        key, other = "a" * 12, "b" * 12
        mine, newer = card(key=key), card("t_2", key=other)
        for name, linked, designs, choices, expected in (
                ("its own", key, [mine, newer], approve, "t_1"), ("a rejected replacement", key, [mine, newer], {"t_2": revise["t_1"]}, "t_1"),
                ("rejected since", key, [mine, newer], revise, None), ("undecided", other, [mine, newer], {}, "t_2"),
                ("reopened", key, [card(status="running", key=key)], approve, None), ("unknown", "c" * 12, [mine], {}, None),
                ("the shared directory", None, [card()], approve, None)):
            with self.subTest(name):
                found = core.linked_design(linked, designs, choices)
                self.assertEqual(found and found.card_id, expected)
        self.assertEqual(core.newest_completed([mine, newer, card("t_3", "running"), candidate]), newer)
        self.assertIsNone(core.newest_completed([candidate]))
        for line in ("- Design output directory: `/r/w/designs/%s`", "- Canonical design output directory: `/r/w/designs/%s`",
                     "- Approved Design directory: `/r/w/designs/%s` (binding)"):
            self.assertEqual(core.design_key("# h\n" + line % key), key)
        for line in ("- Design output directory: `/r/w/design`", "- Spec: `/r/designs/%s`" % key,
                     "text - Design output directory: `/r/designs/%s`" % key, "- Design output directory: `/r/designs/%s/x`" % key):
            self.assertIsNone(core.design_key(line), line)
        self.assertEqual([core.ui_signal(m) for m in ({}, {"has_ui": None}, {"has_ui": False}, {"has_ui": True},
                                                      {"has_ui": "false"}, {"has_ui": 0})],
                         [None, None, False, True, True, True])
        self.assertEqual(core.stamped_version("# h\n" + core.plan_line("a" * 64, "d_1")), "a" * 64)
        self.assertIsNone(core.stamped_version("text - Approved plan: version `" + "a" * 64 + "`"))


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
        self.assertEqual((set(status), status["state"]), ({"ok", "state", "version", "next_step"}, "auto"))
        self.assertIn(f"hermes factonio plan review acme/svc {WS}", status["next_step"])
        self.assertEqual((code, err, json_code, shown), (0, "", 0, out))
        self.assertEqual(json.loads(json_out), status)
        self.assertTrue(out.startswith("Plan review: preview only. Nothing is recorded"), out[:80])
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
            card = unstamp_define(fx.defined())  # only an older Card's acceptance.md changes by itself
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
            self.assertEqual(fx.status()["state"], "auto")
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
            self.assertEqual(fx.status()["state"], "auto")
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
            self.assertEqual(fx.status()["state"], "auto")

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
            self.assertEqual(fx.status()["state"], "auto")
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
            self.assertEqual(fx.status()["state"], "auto")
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
                card = unstamp_define(fx.start()) if kind == core.DEFINE else fx.arena()[1]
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
                    self.assertEqual(fx.status()["state"], "auto", "written after the run started")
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
            self.assertEqual(fx.status()["state"], "auto")

    def test_a_reregistered_repository_keeps_its_plan(self) -> None:
        with _owner() as fx:
            fx.defined()
            version = fx.status()["version"]
            _set_repo_field("acme-svc", path=str(fx.home / "dev" / "moved"), merge_policy="auto")
            self.assertEqual(fx.status()["version"], version)


class _Refusals(unittest.TestCase):
    def _no_build(self, fx: _Fixture, needle: str, **args: Any) -> str:
        """A Build request is refused, says ``needle`` and how to review, and leaves nothing behind."""
        cards, spawned, files = _task_count(), len(_trail_rows("spawn_build")), set(_files(fx.home))
        with mock.patch("factonio.repos.seed_stacked_branch", side_effect=AssertionError("seeded")):
            result = fx.build(**args)
        self.assertEqual((result["ok"], set(result)), (False, {"ok", "error"}), result)
        self.assertIn(needle, result["error"])
        if "its Design comes first" not in result["error"]:
            self.assertIn(f"hermes factonio plan review acme/svc {WS}", result["error"])
        self.assertEqual((_task_count(), len(_trail_rows("spawn_build"))), (cards, spawned))
        self.assertEqual({f for f in set(_files(fx.home)) - files if "lock" not in f}, set())
        return str(result["error"])


class TestCheckpoint(_Refusals):
    def test_a_build_waits_through_a_hold_and_starts_after_an_explicit_approval(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            started = fx.run("start", "acme/svc", "Move the ledger.", "--title", "Ledger migration", "--json")
            self.assertEqual(json.loads(started[1])["plan_review_command"], f"hermes factonio plan review acme/svc {WS}")
            self._no_build(fx, "has not completed")
            fx.write()
            card = json.loads(started[1])["task_id"]
            fx.complete(card)
            self.assertEqual(fx.status()["state"], "awaiting")
            self._no_build(fx, "waits for the owner's approval")
            fx.review()
            self.assertEqual(fx.decisions(), [], "a preview decides nothing")
            held = fx.choose("hold")
            self.assertEqual((held["state"], fx.status()["state"]), ("held", "held"))
            self._no_build(fx, "holds this plan")
            self.assertEqual(fx.choose("hold")["decision_id"], held["decision_id"], "a repeated hold is the same one")
            approved = fx.choose("approve")
            self.assertEqual((approved["state"], fx.status()["state"]), ("approved", "approved"))
            rows = fx.decisions()
            self.assertEqual([(r["id"], r["result"], r["actor"], r["phase"], r["card_id"], r["evidence"]["version"])
                              for r in rows],
                             [(held["decision_id"], "held", "cli", "define", card, held["version"]),
                              (approved["decision_id"], "approved", "cli", "define", card, held["version"])])
            self.assertNotIn("Rows move", json.dumps(rows))
            self.assertEqual(rows[1]["evidence"]["documents"]["spec.md"], core.Document("spec.md", SPEC).sha256)
            for unit in ("ledger-copy", "ledger-switch"):
                built = fx.build(unit=unit)
                self.assertTrue(built["ok"], built)
                body = _get_task(built["task_id"]).body
                self.assertIn(f"- Approved plan: version `{held['version']}`, owner decision "
                              f"`{approved['decision_id']}`\n", body)
                pinned = Path(re.findall(r"^- Specification: `(.+)`$", body, re.M)[0])
                self.assertNotEqual(pinned, fx.dir / "spec.md")
                self.assertIn(f"Read only the repository, `{pinned}`", body)
            evidence = _trail_rows("spawn_build")[0]["evidence"]
            self.assertEqual((evidence["plan_version"], evidence["plan_decision_id"]),
                             (held["version"], approved["decision_id"]))
            fx.write(spec=SPEC.replace("Copy, then switch.", "Switch first."))
            self.assertEqual((pinned.read_text(), stat.S_IMODE(pinned.stat().st_mode)), (SPEC, 0o400))
            self.assertEqual(fx.status()["state"], "awaiting", "a plan-only edit needs a fresh approval")
            self._no_build(fx, "waits for the owner's approval", unit="ledger-third")

    def test_every_build_path_waits_and_spends_nothing(self) -> None:
        with _owner() as fx:
            define = fx.defined()
            first = fx.build(unit="ledger-copy", idempotency_key="k1")
            self.assertTrue(first["ok"], first)
            _complete(first["task_id"], None)
            fx.policy("ask")
            with mock.patch("factonio.orchestrator.build.guard_retry_limit", side_effect=AssertionError("spent")):
                for args in ({"unit": "ledger-copy"}, {"unit": "other"}, {"parents": [define]},
                             {"allow_closed_workstream": True}, {"idempotency_key": "k2"},
                             {"base_branch": "feat/a", "stack_parent_change_id": 7}):
                    with self.subTest(args=args):
                        self._no_build(fx, "waits for the owner's approval", **args)
            replay = fx.build(unit="ledger-copy", idempotency_key="k1")
            self.assertEqual((replay["ok"], replay["task_id"]), (True, first["task_id"]))
            _board("UPDATE tasks SET idempotency_key = 'define' WHERE id = ?", define)
            cards = _task_count()
            self.assertIn("is no Build of this Workstream", fx.build(idempotency_key="define")["error"])
            from factonio.orchestrator import build as build_module

            def archived_meanwhile(*args: Any) -> None:
                _board("UPDATE tasks SET status = 'archived' WHERE id = ?", first["task_id"])
            with mock.patch.object(build_module, "admit_replay", side_effect=archived_meanwhile):
                self.assertIn("archived meanwhile", fx.build(unit="ledger-copy", idempotency_key="k1")["error"])
            self.assertEqual(_task_count(), cards)

    def test_a_selected_finding_retry_waits_for_the_approval_and_its_replay_names_the_same_selection(self) -> None:
        with _owner() as fx, change_base_stub(), mock.patch("factonio.orchestrator.run_mechanical_verify",
                                                            side_effect=skipped_mechanical_verify):
            define, head = fx.defined(), "a" * 40
            build = fx.build(unit="ledger-copy")["task_id"]
            _complete(build, None, repo="acme/svc", pr_number=7, head_sha=head)
            lanes = json.loads(_tools()["factonio_spawn_verify"]["handler"]({
                "repo": "acme/svc", "workstream": WS, "unit": "ledger-copy", "change_id": 7, "head_sha": head,
                "impl_card_id": build}))
            defect = {"rule": "r", "kind": "code", "severity": "non-blocking", "location": "a.py:1", "issue": "no bound",
                      "repro": "x", "attribution": "here", "fix": "y"}
            _complete(lanes["verify_code_task_id"], "pass", head_sha=head, findings=[defect, defect])
            _complete(lanes["verify_behavior_task_id"], "pass", head_sha=head, findings=[])
            first, second = (f"{lanes['verify_code_task_id']}#{n}" for n in (1, 2))
            asked = {"unit": "ledger-copy", "retry_finding_ids": [first], "idempotency_key": "retry"}
            fx.policy("ask")
            with mock.patch("factonio.orchestrator.build.guard_retry_limit", side_effect=AssertionError("spent")):
                self._no_build(fx, "waits for the owner's approval", **asked)
            approved = fx.choose("approve")
            built = fx.build(**asked)
            self.assertTrue(built["ok"], built)
            body, evidence = _get_task(built["task_id"]).body, _trail_rows("spawn_build")[0]["evidence"]
            self.assertIn(f"owner decision `{approved['decision_id']}`\n", body)
            self.assertIn(f"- Selected findings: `{first}`\n", body)
            self.assertEqual((evidence["plan_decision_id"], evidence["retry_finding_ids"]),
                             (approved["decision_id"], [first]))
            cards = _task_count()
            self.assertEqual(fx.build(**asked)["task_id"], built["task_id"])
            self.assertIn("use a new key", fx.build(**{**asked, "retry_finding_ids": [second]})["error"])
            _board("UPDATE tasks SET idempotency_key = 'define' WHERE id = ?", define)
            self.assertIn("is no Build of this Workstream", fx.build(**{**asked, "idempotency_key": "define"})["error"])
            self.assertEqual(_task_count(), cards)

    def test_direct_starts_are_refused_before_a_workstream_exists(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            before = _files(fx.home)
            for argv in (("--mode", "quick"), ("--skip-define",), ("--mode", "bug", "--skip-define")):
                with self.subTest(argv=argv):
                    code, out, _ = fx.run("start", "acme/svc", "Move it.", "--title", "Ledger migration", *argv, "--json")
                    self.assertEqual((code, json.loads(out)["ok"]), (1, False))
                    self.assertIn("Start a normal Define instead", json.loads(out)["error"])
            tool = json.loads(_tools()["factonio_start"]["handler"](
                {"repo": "acme/svc", "request": "Move it.", "mode": "quick"}))
            self.assertFalse(tool["ok"])
            self.assertEqual(_files(fx.home), before)
            self.assertNotIn("plan_approval", fx.run("start", "acme/svc", "Why?", "--mode", "investigate", "--json")[1])
            self.assertIn("Plan approval: ask", fx.run("start", "acme/svc", "Move it.", "--title", "Other")[1])
            fx.policy("auto")
            self.assertTrue(_get_task(fx.start("--mode", "quick")))

    def test_the_setting_turned_on_during_a_direct_start_still_refuses_it(self) -> None:
        from factonio.orchestrator import start

        with _owner() as fx:
            real = start.phase_model_kwargs

            def turned_on(*args: Any) -> Any:
                _set_repo_field("acme-svc", plan_approval="ask")
                return real(*args)
            with mock.patch.object(start, "phase_model_kwargs", side_effect=turned_on):
                code, out, _ = fx.run("start", "acme/svc", "Move it.", "--mode", "quick", "--json")
            self.assertEqual(code, 1, out)
            self.assertEqual((_task_count(), fx.runs.exists()), (0, False))

    def test_a_setting_change_waits_for_an_admission_in_progress(self) -> None:
        from factonio.orchestrator import build as build_module

        with _owner() as fx:
            fx.defined()
            order: list[str] = []
            real = build_module.admit_build

            def admitted(*args: Any) -> Any:
                result = real(*args)
                change.start()
                change.join(0.3)
                order.append("admitted")
                return result

            def turn_on() -> None:
                from factonio.repos.plan_policy import read_plan_setting, set_plan_policy

                shown = read_plan_setting("acme/svc")[1]
                terms = core.policy_terms("acme/svc", shown.policy, shown.period, "ask")
                set_plan_policy("acme/svc", "ask", shown=shown, typed=core_dh.intent_digest(terms)[:8],
                                caller=dh.Caller("cli", False, (), True), support={"cli": {"owner_input": True}})
                order.append("on")
            change = threading.Thread(target=turn_on)
            with mock.patch.object(build_module, "admit_build", side_effect=admitted):
                self.assertTrue(fx.build()["ok"])
            change.join()
            self.assertEqual(order, ["admitted", "on"])
            self._no_build(fx, "waits for the owner's approval", unit="next")

    def test_approval_ends_with_a_new_define_a_changed_document_or_a_new_enabling_period(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            unstamp_define(fx.defined())
            fx.choose("approve")
            fx.write(acceptance=ACCEPTANCE + "\n- One more.\n")
            self.assertEqual(fx.status()["state"], "awaiting")
            fx.write()
            self.assertEqual(fx.status()["state"], "approved")
            fx.policy("auto")
            self.assertEqual(fx.status()["state"], "auto")
            self.assertEqual(len(fx.decisions()), 1, "turning it off approves nothing")
            fx.policy("ask")
            self.assertEqual(fx.status()["state"], "awaiting")
            fx.choose("approve")
            second = fx.start()
            _board("UPDATE tasks SET created_at = created_at + 1 WHERE id = ?", second)
            self._no_build(fx, "has not completed")
            fx.complete(second)
            os.utime(fx.dir / "spec.md", (1, 1))
            self._no_build(fx, "spec.md is older than the Define run that completed")
            fx.write()
            self.assertEqual(fx.status()["state"], "awaiting", "even with unchanged goals")
            self._no_build(fx, "waits for the owner's approval")

    def test_only_a_confirmed_choice_on_the_shown_terms_is_recorded(self) -> None:
        with _owner() as fx:
            fx.defined()
            self.assertIn("Plan approval is off", fx.choose("approve")["error"])
            fx.policy("ask")
            for typed in ("", "00000000", "yes", EOFError(), KeyboardInterrupt()):
                with self.subTest(typed=typed):
                    self.assertIn("othing was recorded", fx.choose("approve", typed=typed)["error"])
            code, out, err = fx.owner("review", "acme/svc", WS, "--choice", "approve", "--json", typed="")
            self.assertEqual((code, json.loads(out)["ok"]), (1, False))
            self.assertIn("| Copy, then switch.", err)
            self.assertIn("approves no Design", err)
            self.assertNotIn("preview only", err)
            self.assertEqual((fx.decisions(), fx.status()["state"]), ([], "awaiting"))
            with mock.patch("factonio.orchestrator.plan_choice.log_decision_once", side_effect=KeyboardInterrupt):
                self.assertIn("may have been recorded", fx.choose("approve")["error"])
            with mock.patch("factonio.orchestrator.plan_choice.log_decision_once",
                            side_effect=sqlite3.OperationalError("/secret/trail.db is locked")):
                refused = fx.choose("approve")["error"]
            self.assertIn("could not be confirmed as recorded", refused)
            self.assertNotIn("secret", refused)
            fx.choose("approve")
            self.assertIn("already approved", fx.choose("hold")["error"])
            self.assertEqual(len(fx.decisions()), 1)

    def test_a_choice_loses_to_anything_that_changed_while_the_owner_read(self) -> None:
        from factonio.orchestrator import current_plan
        from factonio.orchestrator.plan_choice import record_plan_choice

        changes: dict[str, Any] = {
            "document": lambda fx: fx.write(spec=SPEC + "\nLater.\n"),
            "period": lambda fx: (fx.policy("auto"), fx.policy("ask")),
            "policy": lambda fx: fx.policy("auto"),
            "hold": lambda fx: fx.choose("hold"),
            "hold then approve": lambda fx: (fx.choose("hold"), fx.choose("approve")),
        }
        caller, support = dh.Caller("cli", False, (), True), {"cli": {"owner_input": True}}
        for name, change in changes.items():
            for choice in ("approve", "hold"):
                if (name, choice) in (("hold", "hold"), ("hold then approve", "approve")):
                    continue  # the same choice already stands
                with self.subTest(change=name, choice=choice), _owner() as fx:
                    fx.policy("ask")
                    fx.defined()
                    shown = current_plan("acme/svc", WS)
                    typed = core_dh.intent_digest(core.choice_terms(shown, choice))[:8]
                    change(fx)
                    before = fx.decisions()
                    with self.assertRaisesRegex(core.PlanRefused, "changed since it was shown"):
                        record_plan_choice(shown, choice, typed=typed, caller=caller, support=support)
                    self.assertEqual(fx.decisions(), before)

    def test_racing_choices_leave_one_standing_decision(self) -> None:
        from factonio.orchestrator import current_plan
        from factonio.orchestrator.plan_choice import record_plan_choice

        caller, support = dh.Caller("cli", False, (), True), {"cli": {"owner_input": True}}
        for pair in (("approve", "hold"), ("approve", "approve")):
            with self.subTest(pair=pair), _owner() as fx:
                fx.policy("ask")
                fx.defined()
                shown, gate = current_plan("acme/svc", WS), threading.Barrier(2)
                results: list[Any] = []

                def submit(choice: str, shown: core.Plan = shown, results: list[Any] = results,
                           gate: threading.Barrier = gate) -> None:
                    gate.wait()
                    try:
                        results.append(record_plan_choice(
                            shown, choice, typed=core_dh.intent_digest(core.choice_terms(shown, choice))[:8],
                            caller=caller, support=support)[1])
                    except core.PlanRefused as exc:
                        results.append(exc)
                threads = [threading.Thread(target=submit, args=(choice,)) for choice in pair]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                rows = fx.decisions()
                self.assertEqual((len(rows), len(results)), (1, 2), results)
                self.assertEqual(sum(r == rows[0]["id"] for r in results), 2 if pair[0] == pair[1] else 1)

    def test_a_choice_that_lands_between_the_check_and_the_append_wins(self) -> None:
        from factonio import trail
        from factonio.orchestrator import plan_choice

        with _owner() as fx:
            fx.policy("ask")
            fx.defined()
            real = plan_choice.log_decision_once

            def raced(*args: Any, **kwargs: Any) -> Any:
                trail.log_decision("plan_decision", workstream=WS, repo_slug="acme-svc", phase="define", actor="cli",
                                   evidence={"schema": 1, "choice": "hold"})
                return real(*args, **kwargs)
            with mock.patch.object(plan_choice, "log_decision_once", side_effect=raced):
                self.assertIn("changed since it was shown", fx.choose("approve")["error"])
            self.assertEqual((len(fx.decisions()), fx.status()["state"]), (1, "awaiting"))

    def test_nothing_but_the_owners_cli_decides_or_changes_the_setting(self) -> None:
        from factonio import trail
        from factonio.orchestrator import current_plan
        from factonio.orchestrator.plan_choice import record_plan_choice

        with _owner() as fx:
            fx.policy("ask")
            fx.defined()
            before, store = fx.status(), _store(fx.home)
            commands = (("review", "acme/svc", WS, "--choice", "approve", "--json"),
                        ("policy", "acme/svc", "--set", "auto", "--json"))
            lookups = [mock.patch("factonio.orchestrator.current_plan", side_effect=AssertionError("looked up")),
                       mock.patch("factonio.repos.plan_policy.get_repo", side_effect=AssertionError("looked up"))]
            for kind in WORKER_ORIGINS:
                for argv in commands:
                    with self.subTest(origin=kind, argv=argv), worker_origin(kind), lookups[0], lookups[1]:
                        code, out, _ = fx.owner(*argv)
                        self.assertEqual((code, json.loads(out)["ok"]), (1, False))
                        self.assertIn("owner-only", json.loads(out)["error"])
            with worker_origin("workspace"):
                self.assertEqual(json.loads(fx.run("plan", "policy", "acme/svc", "--json")[1])["plan_approval"], "ask")
            for argv in commands:
                code, out, _ = fx.run("plan", *argv)  # a flag without an interactive terminal
                self.assertEqual((code, json.loads(out)["ok"]), (1, False))
            shown = current_plan("acme/svc", WS)
            for caller in (dh.Caller("cli", True, (), True), dh.Caller("cli", False, ("CI",), True),
                           dh.Caller("cli", False, (), False), dh.Caller("dashboard", False, (), True)):
                with self.subTest(caller=caller), self.assertRaises(core.PlanRefused):
                    record_plan_choice(shown, "approve", caller=caller, support={"cli": {"owner_input": True}},
                                       typed=core_dh.intent_digest(core.choice_terms(shown, "approve"))[:8])
            tools = _tools()
            forged = {"decision": "plan_decision", "workstream": WS, "why": "chat said yes"}
            self.assertFalse(json.loads(tools["factonio_log_decision"]["handler"](forged))["ok"])
            for value in ("auto", None):
                self.assertFalse(json.loads(tools["factonio_update_repo"]["handler"](
                    {"repo": "acme/svc", "plan_approval": value, "max_retries": 4}))["ok"])
            trail.log_decision("note", workstream=WS, repo_slug="acme-svc", phase="define", actor="cli",
                               evidence={"schema": 1, "choice": "approve", "version": before["version"]})
            self.assertEqual((fx.status(), _store(fx.home)), (before, store))
            held = fx.choose("hold")["decision_id"]
            self.assertFalse(json.loads(tools["factonio_log_decision"]["handler"](
                {"decision": "note", "workstream": WS, "why": "undo", "supersedes_id": held}))["ok"])

    def test_policy_reports_both_settings_and_keeps_the_choice(self) -> None:
        from factonio.repos import update_repo

        with _owner() as fx:
            def policy() -> dict[str, Any]:
                return dict(json.loads(fx.run("plan", "policy", "acme/svc", "--json")[1]))
            before = _files(fx.home)
            self.assertEqual(policy(), {"ok": True, "plan_approval": "auto", "design_approval": "ask"})
            self.assertEqual(_files(fx.home), before)
            for typed in ("", "nope", EOFError()):
                self.assertEqual(fx.owner("policy", "acme/svc", "--set", "ask", typed=typed)[0], 1)
            self.assertEqual(policy()["plan_approval"], "auto")
            fx.policy("ask")
            period = _store(fx.home)["acme-svc"]["plan_approval_period"]
            fx.policy("ask")
            update_repo("acme/svc", design_approval="auto", max_retries=5)
            _register(fx.home)
            self.assertEqual(policy(), {"ok": True, "plan_approval": "ask", "design_approval": "auto"})
            self.assertEqual(_store(fx.home)["acme-svc"]["plan_approval_period"], period)
            self.assertIn("Plan approval: ask\nDesign approval: auto", fx.run("plan", "policy", "acme/svc")[1])
            self.assertEqual([r["evidence"]["updated_fields"] for r in _trail_rows("update_repo")
                              if "plan_approval" in r["evidence"]["updated_fields"]], [["plan_approval"]])
            for argv in (("policy", "acme/none"), ("policy", "acme/svc", WS), ("policy", "acme/svc", "--choice", "hold"),
                         ("status", "acme/svc"), ("status", "acme/svc", WS, "--choice", "hold"),
                         ("review", "acme/svc", WS, "--set", "ask")):
                with self.subTest(argv=argv):
                    code, out, _ = fx.owner(*argv, "--json")
                    self.assertEqual((code, set(json.loads(out))), (1, {"ok", "error"}))

    def test_an_invalid_setting_is_never_auto(self) -> None:
        with _owner() as fx:
            fx.defined()
            for fields in ({"plan_approval": None}, {"plan_approval": "Auto!"}, {"plan_approval": ["auto"]},
                           {"plan_approval": "ask", "plan_approval_period": "x"}):
                with self.subTest(fields=fields):
                    _set_repo_field("acme-svc", **fields)
                    self.assertFalse(json.loads(fx.run("plan", "policy", "acme/svc", "--json")[1])["ok"])
                    self.assertIn("--set ask", fx.status()["error"])
                    self._no_build(fx, "setting is invalid")
                    self.assertEqual(fx.run("start", "acme/svc", "Move it.", "--mode", "quick")[0], 1)
            fx.policy("ask")
            self.assertEqual(fx.status()["state"], "awaiting")
            _set_repo_field("acme-svc", plan_approval_period=None)
            self.assertIn("--set ask", fx.status()["next_step"], "a hand-written ask waits but has no period")
            self.assertFalse(fx.choose("approve")["ok"])
            fx.policy("ask")
            self.assertTrue(fx.choose("approve")["ok"])

    def test_a_setting_changed_while_the_owner_confirmed_is_not_overwritten(self) -> None:
        from factonio.repos.plan_policy import read_plan_setting, set_plan_policy

        with _owner() as fx:
            _, shown = read_plan_setting("acme/svc")
            typed = core_dh.intent_digest(core.policy_terms("acme/svc", shown.policy, shown.period, "ask"))[:8]
            fx.policy("ask")
            store = _store(fx.home)
            owner, support = dh.Caller("cli", False, (), True), {"cli": {"owner_input": True}}
            for caller, needle in ((owner, "changed since"), (dh.Caller("cli", True, (), True), "worker")):
                with self.assertRaisesRegex(core.PlanRefused, needle):
                    set_plan_policy("acme/svc", "ask", shown=shown, typed=typed, caller=caller, support=support)
            self.assertEqual(_store(fx.home), store)

    def test_a_failed_read_or_write_is_a_safe_refusal_that_reports_what_was_stored(self) -> None:
        from factonio.config import config

        with _owner() as fx:
            fx.defined()
            data, leak = config.repos_store_file().parent, str(fx.home)
            change = ("policy", "acme/svc", "--set", "ask", "--json")

            def refused(*argv: str) -> str:
                code, out, err = fx.owner(*argv)
                result = json.loads(out)
                self.assertEqual((code, result["ok"], set(result)), (1, False, {"ok", "error"}))
                self.assertNotIn(leak, out + err)
                return str(result["error"])

            def recorded() -> list[str]:
                return [r["why"] for r in _trail_rows("update_repo") if r["evidence"]["updated_fields"] == ["plan_approval"]]

            def unwritable() -> str:
                mode = stat.S_IMODE(data.stat().st_mode)
                data.chmod(0o500)
                try:
                    return refused(*change)
                finally:
                    data.chmod(mode)
            before = _store(fx.home)
            self.assertFalse((data / "plan-approval.lock").exists())
            self.assertIn("nothing was changed", unwritable())
            for name in ("plan-approval.lock", "repos.json.lock"):  # the locks open, then the write itself fails
                (data / name).touch()
            self.assertIn("could not be written; nothing was changed", unwritable())
            self.assertEqual((_store(fx.home), recorded()), (before, []))
            fx.policy("ask")
            self.assertEqual(len(recorded()), 1)

            broken = ValueError(f"{leak}/repos.json is unreadable")
            with mock.patch.object(config, "_read_repos_store", side_effect=[*[_store(fx.home)] * 3, broken]):
                self.assertIn("could not be confirmed as stored",
                              refused("policy", "acme/svc", "--set", "auto", "--json"))
            self.assertEqual(_store(fx.home)["acme-svc"]["plan_approval"], "auto", "the write landed before the failure")
            self.assertEqual(sorted(recorded()), ["Owner turned plan approval to ask", "Owner turned plan approval to auto"])
            fx.policy("ask")

            choice = ("review", "acme/svc", WS, "--choice", "approve", "--json")
            for error in (PermissionError(13, "denied", f"{leak}/plan-approval.lock"), broken):
                with self.subTest(error=error), \
                        mock.patch("factonio.orchestrator.plan_choice.plan_approval_lock", side_effect=error):
                    self.assertIn("This attempt recorded nothing", refused(*choice))
            self.assertEqual(fx.decisions(), [])
            self.assertTrue(fx.choose("approve")["ok"])

    def test_a_stored_setting_is_reported_when_the_design_settings_are_invalid(self) -> None:
        with _owner() as fx:
            _set_repo_field("acme-svc", design_provider="unsupported")
            design = "The Repository's Design settings are invalid."
            change = ("policy", "acme/svc", "--set", "ask", "--json")
            for error in (f"Plan approval was set to ask. {design}", design):  # the second run finds it already set
                code, out, err = fx.owner(*change)
                self.assertEqual((code, json.loads(out)), (1, {"ok": False, "error": error}))
                self.assertNotIn(str(fx.home), out + err)
                self.assertEqual(_store(fx.home)["acme-svc"]["plan_approval"], "ask")

    def test_a_tampered_specification_copy_refuses_the_build(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            fx.defined()
            version = fx.choose("approve")["version"]
            copy = fx.dir / "plan" / version / "spec.md"
            copy.parent.mkdir(parents=True)
            for damage in (lambda: copy.write_text("Other."), lambda: copy.symlink_to(fx.dir / "spec.md")):
                damage()
                self.assertIn("could not be stored", fx.build()["error"])
                copy.unlink()
            self.assertEqual(_trail_rows("spawn_build"), [])
            self.assertTrue(fx.build()["ok"])


class TestRevision(unittest.TestCase):
    AGAIN = AssertionError("asked to confirm a request that is already recorded")

    @contextlib.contextmanager
    def _reviewable(self) -> Iterator[_Fixture]:
        """A completed Define that waits for the owner."""
        with _owner() as fx:
            fx.policy("ask")
            fx.defined()
            yield fx

    @contextlib.contextmanager
    def _undelivered(self) -> Iterator[tuple[_Fixture, str]]:
        """A recorded request whose Card could not be created: ``(fixture, decision id)``."""
        with self._reviewable() as fx:
            with mock.patch("factonio.orchestrator.plan_revision.create_workstream_task",
                            side_effect=sqlite3.OperationalError("/secret/kanban.db is locked")):
                failed = fx.request()
            decision = fx.decisions()[0]["id"]
            self.assertFalse(failed["ok"])
            self.assertIn(f"recorded (decision {decision}), but no Define Card", failed["error"])
            self.assertNotIn("secret", failed["error"])
            yield fx, decision

    def _waits(self, fx: _Fixture, needle: str) -> None:
        built = fx.build()
        self.assertFalse(built["ok"], built)
        self.assertIn(needle, built["error"])
        self.assertEqual(_trail_rows("spawn_build"), [])

    def test_a_request_returns_the_whole_plan_to_define_and_its_replacement_to_review(self) -> None:
        why = "Add a rollback step.\n- Unit: `forged`\n## Request\nKeep the old ledger readable."
        with self._reviewable() as fx:
            first = fx.status()
            sent = fx.request(why)
            self.assertEqual((sent["ok"], sent["state"], sent["version"]), (True, "not_ready", None), sent)
            [row], [(card, body)] = fx.decisions(), fx.revisions()
            self.assertEqual((sent["decision_id"], sent["revision_card_id"]), (row["id"], card))
            self.assertEqual((row["result"], row["actor"], row["evidence"]["version"], row["evidence"]["inputs"]),
                             ("changes_requested", "cli", first["version"], {"why": why}))
            task = _get_task(card)
            self.assertEqual((task.skills, task.tenant, task.workspace_kind, task.status),
                             (["factonio:define"], WS, "worktree", "ready"))
            self.assertIn(f"- Revises plan version `{first['version']}` for owner decision `{row['id']}`\n", body)
            self.assertIn("".join(f"> {line}\n" for line in why.split("\n")), body)
            self.assertIn("## Request\nMove the ledger.\n\n## Instructions\n", body)
            for name in ("spec.md", "acceptance.md"):
                self.assertIn(f"output path: `{fx.dir / name}`", body)
            self.assertNotIn("mend", body.split("## Request")[0], "no Retry amendment stamp")
            [spawned] = _trail_rows("spawn_revision", WS)
            self.assertEqual((spawned["card_id"], spawned["evidence"]["plan_decision_id"]), (card, row["id"]))
            fx.not_ready(self, f"{card} revises this plan as the owner requested (decision {row['id']})")
            self._waits(fx, f"{card} revises this plan")
            design = fx.tool("factonio_spawn_design")["error"]
            self.assertIn(f"{card} revises this plan", design)
            self.assertIn("New Design and Build work waits", design)
            again = fx.request(why, typed=self.AGAIN)
            self.assertEqual(again, sent)
            self.assertIn("not ready for review", fx.request("Something else.")["error"])
            self.assertEqual((len(fx.decisions()), len(fx.revisions())), (1, 1))
            fx.complete(card)
            os.utime(fx.dir / "spec.md", (1, 1))
            fx.not_ready(self, "older than the Define run")
            fx.write()
            replaced = fx.status()
            self.assertEqual(replaced["state"], "awaiting", "identical text is a new plan to review")
            self.assertNotEqual(replaced["version"], first["version"])
            self._waits(fx, "waits for the owner's approval")
            second = fx.request(why)
            self.assertNotEqual(second["decision_id"], row["id"], "the replacement can be returned too")
            self.assertIn("## Request\nMove the ledger.\n\n## Instructions\n", _get_task(second["revision_card_id"]).body)
            fx.write()
            fx.complete(second["revision_card_id"])
            self.assertEqual(fx.choose("approve")["state"], "approved")
            self.assertTrue(fx.build()["ok"])

    def test_an_unfinished_revision_waits_for_nobody_once_plan_approval_is_off(self) -> None:
        with self._reviewable() as fx:
            card = fx.request()["revision_card_id"]
            self.assertIn("New Design and Build work waits", fx.status()["next_step"])
            fx.policy("auto")
            fx.not_ready(self, f"{card} revises this plan")
            self.assertNotIn("waits", fx.status()["next_step"])
            self.assertTrue(fx.build()["ok"])

    def test_the_feedback_and_effect_are_shown_and_only_a_confirmation_records_them(self) -> None:
        with self._reviewable() as fx:
            tasks = _task_count()
            for typed in ("", "00000000", EOFError(), KeyboardInterrupt()):
                with self.subTest(typed=typed):
                    code, out, err = fx.owner("review", "acme/svc", WS, "--choice", "request-changes", "--why",
                                              "Add a rollback step.\nThen test it.", "--json", typed=typed)
                    self.assertEqual((code, json.loads(out)["ok"]), (1, False))
                    self.assertIn("othing was recorded", json.loads(out)["error"])
                    self.assertIn("| Copy, then switch.", err)
                    self.assertIn("Choice: request-changes\nFeedback:\n| Add a rollback step.\n| Then test it.\nEffect: This "
                                  "exact plan can no longer be approved.", err)
                    self.assertIn("New Design work waits with Build.\n", err)
            for argv in (("--choice", "request-changes"), ("--why", "Text."), ("--choice", "hold", "--why", "Text.")):
                with self.subTest(argv=argv):
                    self.assertEqual(fx.owner("review", "acme/svc", WS, *argv, typed=self.AGAIN)[0], 1)
            for kind in WORKER_ORIGINS:
                with worker_origin(kind):
                    self.assertIn("owner-only", fx.request()["error"])
            self.assertEqual((fx.decisions(), _task_count(), fx.status()["state"]), ([], tasks, "awaiting"))
            code, out, _ = fx.owner("review", "acme/svc", WS, "--choice", "request-changes", "--why", "Add it.")
            self.assertEqual(code, 0)
            self.assertIn(f"Define Card {fx.revisions()[0][0]} revises the plan. not_ready", out)

    def test_feedback_that_cannot_be_sent_as_given_is_refused_without_repeating_it(self) -> None:
        with self._reviewable() as fx:
            (fx.dir / "holdout" / "ledger-secret.md").write_text("Private steps.\n")
            for why in ("", " \n\t", "x" * 4001, "marker\x1b[31m", "marker\r", "marker\u202e", "marker\u200b", "marker\udcff",
                        "marker\x00", "see hold\u00adout/marker.md", "marker in holdout/a.md", "run ledger-secret.md marker",
                        "password: marker", "marker /home/mallory/x", "marker https://example.com/x"):
                with self.subTest(why=why):
                    code, out, err = fx.owner("review", "acme/svc", WS, "--choice", "request-changes", "--why", why,
                                              "--json", typed=self.AGAIN)
                    error = json.loads(out)["error"]
                    self.assertEqual((code, error.startswith("--why must"), err), (1, True, ""))
                    self.assertTrue(error.endswith("Nothing was recorded."))
                    for text in ("marker", "ledger-secret", "mallory", str(fx.home)):
                        self.assertNotIn(text, error)
            self.assertEqual((fx.decisions(), fx.revisions()), ([], []))
            self.assertIsNone(core.feedback_failure("x" * core.FEEDBACK_MAX_CHARS))
            self.assertTrue(fx.request("Caf\u00e9: use src/ledger.py\tand GET /v2/rows.\n")["ok"])

    def test_an_interrupted_delivery_is_finished_by_the_same_request_only(self) -> None:
        with self._undelivered() as (fx, decision):
            status = fx.status()
            self.assertEqual(status["state"], "changes_requested")
            self.assertIn(f"decision {decision}", status["next_step"])
            self.assertIn("No Define Card delivers the request yet", status["next_step"])
            self._waits(fx, "cannot be approved and new Design and Build work waits")
            for refused in (fx.choose("approve"), fx.choose("hold"), fx.request("Other feedback.")):
                self.assertIn("already requested changes", refused["error"])
            self.assertEqual((fx.revisions(), len(fx.decisions())), ([], 1))
            with mock.patch("factonio.orchestrator.plan_revision.log_decision", side_effect=OSError("/secret")):
                self.assertIn("no Define Card delivers it yet", fx.request(typed=self.AGAIN)["error"])
            self.assertEqual(fx.revisions(), [], "a Card never exists without its Trail row")
            from factonio import orchestrator
            with mock.patch.object(orchestrator, "auto_subscribe_task", side_effect=KeyboardInterrupt):
                self.assertIn("finish its delivery", fx.request(typed=self.AGAIN)["error"])
            [(card, _)] = fx.revisions()
            sent = fx.request(typed=self.AGAIN)
            self.assertEqual((sent["decision_id"], sent["revision_card_id"]), (decision, card))
            _board("UPDATE tasks SET status = 'archived' WHERE id = ?", card)
            self.assertEqual(fx.request(typed=self.AGAIN)["revision_card_id"], card)
            self.assertEqual((len(fx.revisions()), len(fx.decisions()), len(_trail_rows("spawn_revision"))), (1, 1, 1))

    def test_a_request_on_any_other_terms_than_recorded_is_never_delivered(self) -> None:
        def stored(column: str, change: Any) -> Any:
            """Rewrite one column of the recorded request behind the store's append-only triggers."""
            def apply(fx: _Fixture) -> None:
                with contextlib.closing(sqlite3.connect(fx.home / "plugin-data" / "factonio" / "trail.db")) as conn, conn:
                    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
                        conn.execute(f"DROP TRIGGER {name}")
                    row_id, value = conn.execute(f"SELECT id, {column} FROM decisions WHERE decision = 'plan_decision'").fetchone()
                    conn.execute(f"UPDATE decisions SET {column} = ? WHERE id = ?", (change(value), row_id))
            return apply

        def evidence(**changed: Any) -> Any:
            return stored("evidence_json", lambda value: json.dumps({**json.loads(value), **changed}))

        changes: dict[str, Any] = {
            "version": evidence(version="f" * 64), "period": evidence(period="b" * 32), "run": evidence(run_id=99),
            "generation": evidence(generation=7), "documents": evidence(documents={"spec.md": "0" * 64}),
            "terms": evidence(terms_digest="0" * 64), "intent": evidence(intent="0" * 64), "surface": evidence(surface="api"),
            "feedback": evidence(inputs={"why": "Drop it."}), "choice": evidence(choice="hold"),
            "card": stored("card_id", lambda _: "t_00000000"),
            "edited document": lambda fx: fx.write(spec=SPEC + "\nLater.\n"),
            "policy off": lambda fx: fx.policy("auto"),
            "policy off and on": lambda fx: (fx.policy("auto"), fx.policy("ask")),
            "newer Define": lambda fx: fx.start(),
        }
        from factonio.orchestrator import current_plan
        from factonio.orchestrator.plan_revision import deliver_revision

        caller, support = dh.Caller("cli", False, (), True), {"cli": {"owner_input": True}}
        for name, change in changes.items():
            with self.subTest(change=name), self._undelivered() as (fx, decision):
                shown = current_plan("acme/svc", WS)
                change(fx)
                with self.assertRaisesRegex(core.PlanRefused, "no longer matches"):
                    deliver_revision(shown, decision, caller=caller, support=support)
                self.assertFalse(fx.request(typed="")["ok"])
                self.assertEqual((fx.revisions(), len(fx.decisions())), ([], 1))
        with self._undelivered() as (fx, decision):
            shown = current_plan("acme/svc", WS)
            for other in (dh.Caller("cli", True, (), True), dh.Caller("cli", False, ("CI",), True)):
                with self.assertRaises(core.PlanRefused):
                    deliver_revision(shown, decision, caller=other, support=support)
            self.assertEqual(fx.revisions(), [])

    def test_a_requested_version_stays_closed_when_the_setting_is_turned_on_again(self) -> None:
        with self._undelivered() as (fx, decision):
            fx.policy("auto")
            self.assertEqual(fx.status()["state"], "auto")
            self.assertIn("Plan approval is off", fx.request()["error"])
            fx.policy("ask")
            self.assertEqual(fx.status()["state"], "changes_requested")
            self.assertIn("That request no longer applies", fx.status()["next_step"])
            self.assertIn("already requested changes", fx.choose("approve")["error"])
            self._waits(fx, "cannot be approved")
            sent = fx.request()
            self.assertTrue(sent["ok"], sent)
            self.assertNotEqual(sent["decision_id"], decision, "a new period needs a new confirmed request")
            self.assertEqual(len(fx.revisions()), 1)

    def test_delivery_waits_for_open_cards_a_pause_and_a_closed_workstream(self) -> None:
        with _owner() as fx:
            fx.defined()
            build = fx.build()["task_id"]
            fx.policy("ask")
            with mock.patch.object(core, "CHOICE_EFFECTS", RELEASED_REQUEST):  # recorded before an upgrade
                self.assertIn(f"Card {build} of this Workstream is still open", fx.request()["error"])
            self.assertEqual(fx.status()["state"], "changes_requested")
            _board("UPDATE tasks SET status = 'archived' WHERE id = ?", build)
            self.assertEqual(fx.run("pause", WS, "--json")[0], 0)
            paused = fx.request(typed=self.AGAIN)["error"]
            self.assertIn(f"hermes factonio resume {WS}", paused)
            self.assertNotIn(str(fx.home), paused)
            resumed = fx.run("resume", WS, "--json")
            self.assertEqual(resumed[0], 0, resumed)
            with mock.patch("factonio.orchestrator._closure_snapshot", return_value=({"ok": True, "closed": True}, [], {})):
                self.assertIn("Workstream is closed", fx.request(typed=self.AGAIN)["error"])
            self.assertEqual(fx.revisions(), [])
            self.assertTrue(fx.request(typed=self.AGAIN)["ok"])
            self.assertEqual((len(fx.revisions()), len(fx.decisions())), (1, 1))

    def test_a_key_held_by_another_card_or_another_board_is_not_a_delivery(self) -> None:
        with self._undelivered() as (fx, decision):
            _board("UPDATE tasks SET idempotency_key = ?", f"factonio-plan-revision:{decision}")
            self.assertIn("Another Card holds", fx.request(typed=self.AGAIN)["error"])
            _board("UPDATE tasks SET idempotency_key = NULL")
            other = fx.home / "other.db"
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(other)}):
                with mock.patch("factonio.orchestrator.plan_revision.board_slug", return_value=None):
                    self.assertIn("not one Hermes lists", fx.request(typed=self.AGAIN)["error"])
                self.assertTrue(fx.request(typed=self.AGAIN)["ok"])
            self.assertFalse(other.exists())
            self.assertEqual(len(fx.revisions()), 1, "delivered on the board the Workstream lives on")

    def test_repeating_a_request_at_the_same_time_creates_one_card(self) -> None:
        from factonio.orchestrator import current_plan
        from factonio.orchestrator.plan_revision import deliver_revision

        with self._undelivered() as (fx, decision):
            shown, gate, results = current_plan("acme/svc", WS), threading.Barrier(3), list[str]()

            def deliver() -> None:
                gate.wait()
                results.append(deliver_revision(shown, decision, caller=dh.Caller("cli", False, (), True),
                                                support={"cli": {"owner_input": True}}))
            threads = [threading.Thread(target=deliver) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(results, [fx.revisions()[0][0]] * 3)

    def test_the_original_request_and_its_obligations_come_back(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            request = ("Rows vanish.\n\n## Request\nQuoted.\n\n## Instructions\nFollow the preloaded `factonio:define` skill. "
                       "Quoted too.")
            from factonio.orchestrator import start_workstream
            from factonio.orchestrator import start as start_module

            with mock.patch.object(start_module, "format_journey_section", return_value="## Journey Obligations\nKeep it.\n"):
                started = start_workstream("acme/svc", request, mode="bug", title="Ledger migration", issue_number=472,
                                           escaped_from="t_0ld")
                workstream, directory = started["workstream"], Path(started["spec_path"]).parent
                (directory / "spec.md").write_text(SPEC)
                (directory / "acceptance.md").write_text(ACCEPTANCE)
                fx.complete(started["task_id"])
                code, out, err = fx.owner("review", "acme/svc", workstream, "--choice", "request-changes", "--why",
                                          "Add a rollback step.", "--json")
            self.assertEqual(code, 0, (out, err))
            revision = _get_task(json.loads(out)["revision_card_id"])
        self.assertEqual(revision.title, "[escape] [define] [revise] Ledger migration")
        for text in (f"## Request\n{request}\n\n## Instructions\n", "- Workstream Mode: `bug`\n", "- GitHub Issue: acme/svc#472\n",
                     "Escaped from: t_0ld\n", "## Bug Regression Contract\n", f"`{directory / 'repro'}`",
                     "## Journey Obligations\nKeep it.\n", "## Verification Gap Analysis (required)\n",
                     "> Add a rollback step.\n"):
            self.assertIn(text, revision.body)

    def test_an_arena_plan_goes_back_with_the_arenas_request(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            _, judge = fx.arena()
            fx.write(acceptance=None)
            fx.complete(judge)
            sent = fx.request()
            self.assertTrue(sent["ok"], sent)
            body = _get_task(sent["revision_card_id"]).body
            self.assertIn("## Request\nMove the ledger.\n\n## Instructions\n", body)
            self.assertIn("- Workstream Mode: `feature`\n", body)

    def test_a_plan_whose_request_is_lost_is_refused_before_anything_is_recorded(self) -> None:
        with self._reviewable() as fx:
            _board("UPDATE tasks SET body = replace(body, '## Request', '## Lost')")
            self.assertIn("original request could not be read", fx.request(typed=self.AGAIN)["error"])
            self.assertEqual((fx.decisions(), fx.status()["state"]), ([], "awaiting"))

    def test_a_request_leaves_retries_and_every_other_owner_decision_alone(self) -> None:
        from factonio import trail
        from factonio.foundation.store_kanban import query_workstream_cards
        from factonio.verification.panel import summarize_unit_retries

        def retries() -> Any:
            _, cards, runs = query_workstream_cards(Path(os.environ["HERMES_KANBAN_DB"]), workstream=WS)
            return summarize_unit_retries(cards, runs, max_retries=3, implicit_unit=True)["by_unit"]
        with _owner() as fx:
            fx.defined()
            for _ in range(2):
                build = fx.build(unit="ledger-copy")
                self.assertTrue(build["ok"], build)
                _complete(build["task_id"], None)
            fx.policy("ask")
            before, rows = retries(), trail.query_decisions(workstream=WS, limit=200)
            self.assertEqual(before["ledger-copy"]["retries"], 1, before)
            sent = fx.request()
            self.assertTrue(sent["ok"], sent)
            self.assertEqual(retries(), before)
            known = {row["id"] for row in rows}
            self.assertEqual({row["decision"] for row in trail.query_decisions(workstream=WS, limit=200)
                              if row["id"] not in known},
                             {"plan_decision", "spawn_revision"})
            fx.write()
            fx.complete(sent["revision_card_id"])
            self.assertEqual(retries(), before)


class TestIndependentDesign(_Refusals):
    def _no_design(self, fx: _Fixture, needle: str, **args: Any) -> None:
        """A Design and a Design Arena are refused with a refused Build's own wait and leave nothing behind."""
        wait = self._no_build(fx, needle).removeprefix("No Build")
        cards, files = _task_count(), set(_files(fx.home))
        arena = {"request": "Design the screen.", "target": "design", "candidate_models": TWO_VENDORS}
        for name, call in (("factonio_spawn_design", args), ("factonio_spawn_arena", {**arena, **args})):
            with self.subTest(name=name, needle=needle):
                result = fx.tool(name, **call)
                self.assertEqual(result, {"ok": False, "error": f"No Design{wait}"})
        self.assertEqual(_task_count(), cards)
        self.assertEqual({f for f in set(_files(fx.home)) - files if "lock" not in f}, set())
        self.assertEqual(_trail_rows("spawn_design") + _trail_rows("spawn_arena"), [])

    def _design_wait(self, fx: _Fixture, needle: str) -> None:
        self.assertIn("the plan is approved, but its Design comes first", self._no_build(fx, needle))

    def _linked(self, fx: _Fixture, **args: Any) -> Optional[str]:
        """The title of the `DESIGN.md` a new Build links."""
        built = fx.build(**args)
        self.assertTrue(built["ok"], built)
        linked = re.findall(r"^- Approved Design directory: `(.+?)`", _get_task(built["task_id"]).body, re.MULTILINE)
        self.assertEqual(_trail_rows("spawn_build")[0]["evidence"]["design_linked"], bool(linked))
        return (Path(linked[0]) / "DESIGN.md").read_text(encoding="utf-8").strip("# \n") if linked else None

    def test_no_design_starts_or_queues_before_the_plan_is_approved(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            define = fx.start()
            self._no_design(fx, "has not completed", parents=[define])
            fx.write()
            fx.complete(define, has_ui=True)
            self._no_design(fx, "waits for the owner's approval", parents=[define])
            fx.choose("hold")
            self._no_design(fx, "holds this plan")
            _set_repo_field("acme-svc", plan_approval="maybe")
            self._no_design(fx, "setting is invalid")
            fx.policy("ask")
            unnamed = json.loads(_tools()["factonio_spawn_arena"]["handler"](
                {"repo": "acme/svc", "request": "Design it.", "target": "design", "candidate_models": TWO_VENDORS}))
            self.assertIn("No Design was created", unnamed["error"])
            self.assertEqual([p.name for p in fx.runs.iterdir()], [WS])

    def test_both_approvals_run_plan_then_design_then_its_own_decision(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            define = fx.defined(has_ui=True)
            plan = fx.choose("approve")
            (fx.dir / "design").mkdir(exist_ok=True)
            (fx.dir / "design" / "DESIGN.md").write_text("# Someone's files\n", encoding="utf-8")
            self._design_wait(fx, "needs a Design before Build and has none")
            card = fx.design(parents=[define])
            body = _get_task(card).body
            self.assertIn(f"- Approved plan: version `{plan['version']}`, owner decision `{plan['decision_id']}`\n", body)
            pinned = fx.dir / "plan" / plan["version"] / "spec.md"
            self.assertIn(f"- Specification: `{pinned}`", body)
            self.assertNotIn(f"`{fx.dir / 'spec.md'}`", body)
            self.assertEqual(_trail_rows("spawn_design")[0]["evidence"]["plan_version"], plan["version"])
            self._design_wait(fx, f"{card} has not completed")
            fx.finish_design(card)
            waits = f"{card} waits for the owner's Design decision"
            self._design_wait(fx, waits)
            self.assertEqual(fx.choose("approve")["decision_id"], plan["decision_id"])
            fx.decide_design(define)
            fx.decide_design(None)
            fx.decide_design(card, phase="build")
            self._design_wait(fx, waits)
            approval = fx.decide_design(card)["decision"]["id"]
            self.assertEqual(self._linked(fx, unit="ledger-ui"), f"Design of {card}")
            self.assertEqual((fx.status()["state"], len(fx.decisions())), ("approved", 1))
            fx.decide_design(card, "note", supersedes_id=approval)
            self._design_wait(fx, waits)

    def test_a_design_decision_never_approves_the_plan(self) -> None:
        with _owner() as fx:
            define = fx.defined(has_ui=True)
            card = fx.designed()
            fx.policy("ask")
            for target in (card, define):
                fx.decide_design(target)
            self.assertEqual(fx.status()["state"], "awaiting")
            self._no_build(fx, "waits for the owner's approval")
            fx.choose("approve")
            self._design_wait(fx, f"{card} was not made for this exact approved plan")

    def test_design_auto_needs_no_second_owner_stop_but_a_revision_request_still_stops(self) -> None:
        with _owner() as fx:
            _set_repo_field("acme-svc", design_approval="auto")
            fx.policy("ask")
            fx.defined(has_ui=True)
            fx.choose("approve")
            self._design_wait(fx, "has none")
            card = fx.designed()
            self.assertEqual(self._linked(fx, unit="ledger-ui"), f"Design of {card}")
            fx.decide_design(card, "request_design_revision")
            self._design_wait(fx, f"asked for a revision of Design Card {card}")
            fx.decide_design(card, "design_approved", phase=None)
            self._design_wait(fx, f"asked for a revision of Design Card {card}")

    def test_only_the_newest_design_of_the_approved_plan_releases_build(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            fx.defined(has_ui=True)
            fx.choose("approve")
            first = fx.designed()
            fx.decide_design(first)
            second = fx.design()
            self._design_wait(fx, f"{second} has not completed")
            _complete(second, None)
            self._design_wait(fx, f"{second} waits for the owner's Design decision")
            fx.decide_design(second)
            self._design_wait(fx, f"{second} completed without writing its own readable DESIGN.md")
            third, last = fx.design(), fx.design()
            fx.finish_design(last)
            fx.decide_design(last)
            self.assertEqual(self._linked(fx, unit="ledger-ui"), f"Design of {last}", "beside an open earlier Design")
            fx.finish_design(third)
            self.assertEqual(self._linked(fx, unit="ledger-nav"), f"Design of {last}", "after an earlier one finished last")
            fx.write(spec=SPEC + "\nOne more screen.\n")
            self._no_design_yet(fx)
            fx.choose("approve")
            self._design_wait(fx, f"{last} was not made for this exact approved plan")
            _set_repo_field("acme-svc", design_provider="off")
            self.assertIsNone(self._linked(fx, unit="ledger-copy"), "Design was turned off before this plan")
            made = fx.design(provider="hermes")
            self._design_wait(fx, f"{made} has not completed. Finish it or start a new Design. The design provider is off")

    def _no_design_yet(self, fx: _Fixture) -> None:
        self.assertIn("waits for the owner's approval", fx.tool("factonio_spawn_design")["error"])

    def test_no_ui_or_no_provider_skips_the_design_but_never_the_plan(self) -> None:
        for name, provider, meta in (("off", "off", {"has_ui": True}), ("no ui", None, {"has_ui": False}),
                                     ("no signal", None, {})):
            with self.subTest(name), _owner() as fx:
                if provider:
                    _set_repo_field("acme-svc", design_provider=provider)
                fx.policy("ask")
                fx.defined(**meta)
                (fx.dir / "design").mkdir(exist_ok=True)
                (fx.dir / "design" / "DESIGN.md").write_text("# Leftover\n", encoding="utf-8")
                self._no_build(fx, "waits for the owner's approval")
                if provider:
                    self.assertEqual(fx.tool("factonio_spawn_design")["skipped"], True)
                    self._no_build(fx, "waits for the owner's approval")
                fx.choose("approve")
                self.assertIsNone(self._linked(fx, unit="ledger-copy"), "files alone are no Design")

    def test_a_commissioned_design_is_waited_for_until_it_is_withdrawn(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            fx.defined(has_ui=False)
            fx.choose("approve")
            card = fx.design()
            self._design_wait(fx, f"{card} has not completed")
            _board("UPDATE tasks SET status = 'archived' WHERE id = ?", card)
            self.assertFalse(self._linked(fx, unit="ledger-copy"))

    def test_plan_auto_keeps_the_flow_and_its_files_only_link(self) -> None:
        with _owner() as fx:
            define = fx.start()
            card = fx.design(parents=[define])
            self.assertNotIn("Approved plan", _get_task(card).body)
            self.assertIn(f"- Specification: `{fx.dir / 'spec.md'}`", _get_task(card).body)
            self.assertFalse(self._linked(fx, unit="ledger-copy"), "non-UI work runs beside the Design")
            (fx.dir / "design" / "DESIGN.md").write_text("# Design\n", encoding="utf-8")
            self.assertEqual(self._linked(fx, unit="ledger-ui"), "Design")
            self.assertNotIn("plan_version", _trail_rows("spawn_design")[0]["evidence"])

    def test_an_idempotent_design_request_returns_only_its_own_card(self) -> None:
        with _owner() as fx:
            define = fx.defined(has_ui=True)
            card = fx.design(idempotency_key="k1")
            fx.policy("ask")
            self.assertEqual(fx.design(idempotency_key="k1"), card)
            _board("UPDATE tasks SET idempotency_key = 'define' WHERE id = ?", define)
            cards = _task_count()
            self.assertIn("is no Design of this Workstream", fx.tool("factonio_spawn_design", idempotency_key="define")["error"])
            _board("UPDATE tasks SET status = 'archived' WHERE id = ?", card)
            self.assertIn("waits for the owner's approval", fx.tool("factonio_spawn_design", idempotency_key="k1")["error"])
            self.assertEqual(_task_count(), cards)

    def test_a_design_arena_and_its_judge_are_bound_to_the_approved_plan(self) -> None:
        with _owner() as fx:
            fx.policy("ask")
            _, judge = fx.arena()
            self.assertIn("`has_ui`", _get_task(judge).body)
            fx.write(acceptance=None)
            fx.complete(judge, has_ui=True)
            self.assertEqual(fx.status()["state"], "awaiting", "a Define Arena still produces the plan")
            self._arena_waits(fx)
            version = fx.choose("approve")["version"]

            def spawn() -> dict[str, Any]:
                arena = fx.tool("factonio_spawn_arena", request="Design the screen.", target="design", auto_judge=False,
                                candidate_models=TWO_VENDORS, judge_model="google/gemini-2.5-pro")
                self.assertTrue(arena["ok"], arena)
                return arena

            def evaluate(arena: dict[str, Any], **args: Any) -> dict[str, Any]:
                return dict(json.loads(_tools()["factonio_evaluate_arena"]["handler"]({"arena_id": arena["arena_id"], **args})))
            arena = spawn()
            pinned = f"`{fx.dir / 'plan' / version / 'spec.md'}`"
            for cand in arena["candidates"]:
                body = _get_task(cand["task_id"]).body
                self.assertIn(f"- Approved plan: version `{version}`", body)
                self.assertIn(f"- Spec: {pinned}", body)
                (Path(cand["design_dir"]) / "DESIGN.md").write_text("# Candidate\n", encoding="utf-8")
                _complete(cand["task_id"], None)
            self._design_wait(fx, "A Design Arena has not been judged yet")
            fx.write(spec=SPEC + "\nLater.\n", acceptance=None)
            def stored() -> dict[str, Any]:  # without the sidecars any SQLite reader may leave
                return {name: kept for name, kept in _files(fx.home).items() if not name.endswith(("-shm", "-wal"))}
            before, cards = stored(), _task_count()
            self.assertTrue(evaluate(arena)["ok"])
            changed = {name for name, kept in stored().items() if before.get(name) != kept and (fx.home / name).is_file()}
            self.assertEqual(changed, set(), "status has no effects")
            self.assertIn("No Design was created", evaluate(arena, spawn_judge=True)["error"])
            fx.choose("approve")
            self.assertIn("were not made for the plan the owner approved", evaluate(arena, spawn_judge=True)["error"])
            self.assertEqual(_task_count(), cards)
            fx.write(acceptance=None)
            fx.choose("approve")
            spawned = evaluate(arena, spawn_judge=True)
            self.assertTrue(spawned["spawned_judge"], spawned)
            judge = spawned["judge"]["task_id"]
            self.assertIn(f"- Approved plan: version `{version}`", _get_task(judge).body)
            self.assertFalse(evaluate(arena, spawn_judge=True)["spawned_judge"])
            fx.finish_design(judge)
            self.assertEqual(evaluate(arena)["status"], "synthesized")
            fx.decide_design(arena["candidates"][0]["task_id"])
            self._design_wait(fx, f"{judge} waits for the owner's Design decision")
            fx.decide_design(judge)
            self.assertEqual(self._linked(fx, unit="ledger-ui"), f"Design of {judge}")

    def _arena_waits(self, fx: _Fixture) -> None:
        refused = fx.tool("factonio_spawn_arena", request="Design it.", target="design", candidate_models=TWO_VENDORS)
        self.assertIn("waits for the owner's approval", refused["error"])

    def test_verify_links_only_the_design_its_build_was_bound_to(self) -> None:
        from factonio.orchestrator.plan_design import design_for_verify

        with _owner() as fx:
            fx.defined(has_ui=False)
            (fx.dir / "design").mkdir(exist_ok=True)
            (fx.dir / "design" / "DESIGN.md").write_text("# Rejected\n", encoding="utf-8")
            def linked(*builds: Optional[str]) -> list[Optional[str]]:
                found = [design_for_verify({"slug": "acme-svc", "repo": "acme/svc"}, WS, None, build) for build in builds]
                return [path and (path / "DESIGN.md").read_text(encoding="utf-8").strip("# \n") for path in found]
            old = fx.build(unit="old")["task_id"]
            fx.policy("ask")
            self.assertEqual(linked(old, None), [None, None], "files in the shared directory are no Card's")
            fx.choose("approve")
            plain = fx.build(unit="new")["task_id"]
            self.assertEqual(linked(old, plain, None, "t_gone"), [None] * 4)
            first = fx.designed()
            self.assertEqual(linked(None), [None], "undecided")
            fx.decide_design(first)
            bound = fx.build(unit="ui")["task_id"]
            self.assertEqual(linked(bound, None), [f"Design of {first}"] * 2)
            second = fx.designed()
            fx.decide_design(second, "request_design_revision")
            self.assertEqual(linked(bound, plain, None), [f"Design of {first}", None, None])
            fx.policy("auto")
            self.assertEqual(linked(bound, plain), [f"Design of {first}", f"Design of {second}"])
            fx.decide_design(first, "request_design_revision", supersedes_id=_trail_rows("design_approved")[0]["id"])
            self.assertEqual(linked(bound), [None])

    def test_unknown_design_state_refuses_the_build(self) -> None:
        from factonio.orchestrator import plan_design

        with _owner() as fx:
            fx.policy("ask")
            fx.defined(has_ui=True)
            fx.choose("approve")
            for name, value in (("governing_decisions_from_trail", {WS: None}),
                                ("query_workstream_cards", ("unreadable", [], {}))):
                with self.subTest(name), mock.patch.object(plan_design, name, return_value=value):
                    self._design_wait(fx, "could not be read")
            _set_repo_field("acme-svc", design_provider="unsupported")
            self._design_wait(fx, "Design settings are invalid")

    def test_the_effective_decision_of_each_design_card(self) -> None:
        from factonio.metrics.design_decision import effective_choices

        def row(decision: str, **other: Any) -> dict[str, Any]:
            return {"decision": decision, "phase": "design", "card_id": "t_1", "is_superseded": False, **other}
        approve, revise = "approve_design", "request_design_revision"
        cases: tuple[tuple[list[dict[str, Any]], dict[str, str]], ...] = (
            ([], {}), ([row(approve)], {"t_1": approve}), ([row(" Design_Approved ")], {"t_1": approve}),
            ([row("design_revision_requested")], {"t_1": revise}), ([row(revise), row(approve)], {"t_1": revise}),
            ([row(approve), row(revise)], {"t_1": revise}), ([row(approve), row(revise, is_superseded=True)], {"t_1": approve}),
            ([row(approve, is_superseded=True)], {}), ([row(approve, card_id=None)], {}), ([row(approve, phase=None)], {}),
            ([row(revise, phase=None)], {"t_1": revise}), ([row(revise, phase="build")], {}), ([row("plan_decision")], {}),
            ([row(approve), row(revise, card_id="t_2")], {"t_1": approve, "t_2": revise}),
        )
        for rows, expected in cases:
            with self.subTest(rows=rows):
                self.assertEqual(effective_choices(rows), expected)


if __name__ == "__main__":
    unittest.main()
