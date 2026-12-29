"""A reported acceptance failure at the Retry limit: one independent check, then at most one ordinary assessment.

Real disposable stores, the registered tools and Hermes's own `kanban_complete` dispatch. Only the forge CLI and Mechanical
Verification are faked. `Checker` plays the checking worker: it knows its Card body alone, clones the revision that names,
runs the artifact and hands over what it saw.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from functools import partial
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._gate_retry_fixtures import ADVICE, DIRTY, ELSEWHERE, FAILED, GateCase, pull
from tests._harness_fixtures import _commit_all, _git, _write
from tests._repo_fixtures import _set_repo_field
from tests.test_findings_ledger import REPO, WS, _bodies
from tests.test_non_code_findings import CODE, PANEL
from tests.test_retry_limit import _complete, _db, _rows

from factonio.verification import use_cases as ra

FAULT = os.environ.get("FACTONIO_TEST_RETRY_FAULT", "")
ZIP = {"criterion": "The release ZIP includes NOTICE.txt at its root.", "input": "List the release ZIP entries",
       "expected": "NOTICE.txt present", "observed": "Only README.md and release.txt"}
RETRY = {"criterion": "After a publication that failed before it sent anything, a retry creates the change and pushes nothing.",
         "input": "Publish an already pushed change while the store fails, then publish it again. History one: the intent was never "
                  "saved. History two: the intent was saved but its acknowledgement was lost. Neither first call sent anything.",
         "expected": "The retry sends create only, in both histories",
         "observed": "The retry sends push and then create, in both histories"}

# A synthetic publisher with a documented fixture storage interface. The variants differ only in what a retry sends.
PUBLISHER = '''"""usage: publish.py STORE_DIR SENT_LOG [module:Class]   (the fixture storage, default storage:FileStorage)"""
import importlib, pathlib, sys
folder, sent = map(pathlib.Path, sys.argv[1:3])
module, name = (sys.argv[3:] or ["storage:FileStorage"])[0].split(":")
store = getattr(importlib.import_module(module), name)(folder)
retried = (folder / "attempt").exists()
(folder / "attempt").touch()
try:
    store.save("intent")
except OSError as exc:
    sys.exit(f"refused before sending: {exc}")
with sent.open("a") as log:
    log.write(%s + "create\\n")
'''
STORAGE = '''class FileStorage:
    """save(text) keeps one intent below the store directory; raise OSError when it could not."""
    def __init__(self, folder): self.path = folder / "intent.txt"
    def save(self, text): self.path.write_text(text)
'''
FAULTY, CONFORMING = PUBLISHER % '("push\\n" if retried else "")', PUBLISHER % '""'
HARNESS_DOC = ("# Verify\n\nRun `python3 publish.py STORE_DIR SENT_LOG module:Class`. The last argument names a fixture storage: "
               "any importable class like `storage.FileStorage`.\n")
# The checker's own scratch storage: fail before or after the intent is on disk, once, and say that it fired.
SCRATCH = '''import pathlib, storage
class _Once(storage.FileStorage):
    def save(self, text):
        fired = pathlib.Path(__file__).with_name("fired")
        if fired.exists(): return super().save(text)
        if self.after: super().save(text)
        fired.write_text(str(self.path.exists()))
        raise OSError("storage fault")
class Before(_Once): after = False
class After(_Once): after = True
'''


def contract(criterion: str) -> str:
    return (f"## Goals and acceptance criteria\n\n- [ ] {criterion}\n\n## Non-goals\n\n- Signing.\n\n"
            "## Verification commands\n\n- See the README.\n")


class Checker:
    """The checking worker. Everything it uses comes from its Card body and what the checkout publishes."""

    def __init__(self, body: str, scratch: Path) -> None:
        self.body, self.scratch = body, scratch
        self.claim = {k: json.loads(v) for k, v in re.findall(r"^- (criterion|input|expected|observed): (\".*\")$", body, re.MULTILINE)}
        command = re.search(r"```sh\n(.+?)\n```", body, re.DOTALL)
        path = re.search(r"^- Acceptance Contract: `([^`]+)`", body, re.MULTILINE)
        assert command is not None and path is not None
        subprocess.run(["sh", "-ec", command[1]], cwd=scratch, check=True, capture_output=True)
        self.app, self.contract = scratch / "app", Path(path[1]).read_bytes()
        self.head = self.git("rev-parse", "HEAD")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.app, check=True, capture_output=True, text=True).stdout.strip()

    def result(self, failed: bool, observed: str, evidence: list[dict[str, str]], **extra: Any) -> dict[str, Any]:
        promised = f"- [ ] {self.claim['criterion']}\n" in self.contract.decode()
        return {"phase": "acceptance-check", "outcome": "reproduced" if failed else "not_reproduced", "head_sha": self.head,
                "contract_sha256": hashlib.sha256(self.contract).hexdigest(), "criterion_applies": promised,
                "expectation_follows": promised, "same_failure": failed, "clean_checkout": not self.git("status", "--porcelain"),
                "observed": observed, "evidence": evidence, "fault": None, "not_confirmed": [], **extra}

    def check_zip(self) -> dict[str, Any]:
        self.git("archive", "--format=zip", "-o", str(self.scratch / "out.zip"), "HEAD")
        with zipfile.ZipFile(self.scratch / "out.zip") as release:
            names = sorted(release.namelist())
        return self.result("NOTICE.txt" not in names, "The archive lists " + ", ".join(names),
                           [{"action": "Built the ZIP of the head and listed it", "result": ", ".join(names)}])

    def publish(self, name: str, storage: Optional[str]) -> dict[str, Any]:
        """Two calls of the published command on a fresh store, through the checker's own storage when named."""
        base = self.scratch / name
        (base / "store").mkdir(parents=True)
        (base / "scratch_storage.py").write_text(SCRATCH)
        sent, seen = base / "sent.log", []
        for _ in range(2):
            before = sent.read_text() if sent.exists() else ""
            done = subprocess.run([sys.executable, "-B", str(self.app / "publish.py"), str(base / "store"), str(sent),
                                   *([f"scratch_storage:{storage}"] if storage else [])], capture_output=True, text=True, check=False,
                                  env={**os.environ, "PYTHONPATH": f"{base}{os.pathsep}{self.app}"})
            seen.append((done.returncode, (sent.read_text() if sent.exists() else "")[len(before):].split()))
        fired = base / "fired"
        return {"first": seen[0], "retry": seen[1], "fired": fired.read_text() if fired.exists() else None}

    def check_retry(self, *variants: str) -> dict[str, Any]:
        assert "module:Class" in (self.app / ".factonio" / "verify.md").read_text()  # how it learned of the interface
        runs, control = {v: self.publish(v, v) for v in variants}, self.publish("control", None)
        if any(r["fired"] != str(v == "After") or r["first"] != (1, []) for v, r in runs.items()) or control["first"] != (0, ["create"]):
            return self.result(False, "The storage fault could not be shown to have fired", [], outcome="inconclusive")
        sent = {v: " then ".join(r["retry"][1]) for v, r in runs.items()}
        failed = all(text != "create" for text in sent.values())
        names = {"Before": "intent never saved", "After": "acknowledgement lost after the save"}
        return self.result(
            failed, "; ".join(f"{names[v]}: the retry sent {text}" for v, text in sent.items()),
            [{"action": f"Published twice, {names[v]}", "result": f"first call sent nothing, retry sent {text}"} for v, text in sent.items()],
            fault={"fired": "The scratch storage raised once per history and recorded whether the intent was on disk",
                   "initial_call": "Exit 1 and an empty send log", "after_retry": "; ".join(sent.values()),
                   "without_fault": "The first call sent " + " then ".join(control["first"][1])},
            not_confirmed=[names[v] for v in names if v not in variants])


class AcceptanceCase(GateCase):
    @contextlib.contextmanager
    def world(self, claim: dict[str, str] = ZIP, files: Optional[dict[str, str]] = None, *, unit: Optional[str] = "u1",
              limit: int = 1, inherited: bool = False) -> Iterator[Any]:
        """A Unit that spent its Retry and passed a high-rigor panel with one advisory open, on a real Git revision."""
        from factonio.config.config import acceptance_file_path, spec_file_path
        from factonio.entrypoints import agent_tools
        from hermes_cli import plugins

        manager = plugins.PluginManager()
        manager._discovered = True  # Factonio's hook alone, no plugin discovery
        ctx = plugins.PluginContext(plugins.PluginManifest(name="factonio"), manager)
        ctx.register_hook("pre_tool_call", agent_tools.make_pre_tool_call_hook(ctx))
        with self.factory(max_retries=limit) as home, self.github(pull()) as self.forge, tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(plugins, "get_plugin_manager", return_value=manager):
            self.home, self.scratch, self.slug = home, Path(tmp), unit
            repo = home / "dev" / "svc"
            _git(repo, "init", "-q")
            _write(repo, "README.md", "Sample\n")
            _commit_all(repo, "initial")
            _git(repo, "checkout", "-qb", "feat/x")
            for name, text in (files or {"release.txt": "x\n"}).items():
                _write(repo, name, text)
            old = _commit_all(repo, "first")
            self.spec, self.acceptance = spec_file_path(WS), acceptance_file_path(WS)
            self.spec.write_text("# Release\n\n" + contract(claim["criterion"]), encoding="utf-8")
            self.acceptance.write_text(contract(claim["criterion"]), encoding="utf-8")
            self.forge.prs[7] = pull(head_sha=old)
            first = self.verify(self.build(head=old, unit=unit), head_sha=old, unit=unit)
            self.report(first["code"], "reject", [CODE, *([ADVICE] if inherited else [])], head_sha=old)
            self.report(first["behavior"], head_sha=old)
            _write(repo, "CHANGES.md", "repair\n")
            self.head = _commit_all(repo, "repair")
            self.forge.prs[7] = pull(head_sha=self.head)
            self.newest = self.build(head=self.head, unit=unit)
            self.fixed = [{"id": first["code"] + "#1", "status": "fixed", "evidence": "checked again"}]
            self.inherited = [{"id": first["code"] + "#2", "status": "open", "evidence": "still there"}] if inherited else []
            self.lanes = self.review()
            self.sent = {"change_id": 7, "head_sha": self.head, "behavior_card_id": self.lanes["behavior"], **claim}
            yield home

    def review(self) -> dict[str, str]:
        lanes = self.verify(self.newest, head_sha=self.head, unit=self.slug, rigor="high", panel_models=PANEL)
        for lane, card in lanes.items():
            own = lane == "code" and not self.inherited
            self.report(card, findings=[ADVICE] if own else [], head_sha=self.head,
                        prior_findings=[*self.fixed, *self.inherited] if lane.startswith("code") else [])
        return dict(lanes)

    def submit(self, **changes: Any) -> dict[str, Any]:
        return self.ask(acceptance_failure={**self.sent, **changes}, unit=self.slug)

    def pending(self, **changes: Any) -> str:
        out = self.submit(**changes)
        self.assertEqual((out["ok"], "retry_limit" in out), (False, False), out)
        self.assertIn("validation_task_id", out)
        return str(out["validation_task_id"])

    def checker(self, card: str) -> Checker:
        folder = self.scratch / f"{card}-{len(list(self.scratch.iterdir()))}"
        folder.mkdir()
        return Checker(_bodies()[card], folder)

    def hand_over(self, card: str, metadata: dict[str, Any]) -> dict[str, Any]:
        """Claim the Card as the dispatcher does and complete it as its worker, through Hermes's own tool dispatch."""
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing
        from tools.calls import handle_function_call

        with connect_closing() as conn:
            task = kanban_db.get_task(conn, card)
            if task.status != "running":
                self.assertIsNotNone(kanban_db.claim_task(conn, card))
            run = kanban_db.get_task(conn, card).current_run_id
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card, "HERMES_KANBAN_RUN_ID": str(run)}):
            return dict(json.loads(handle_function_call("kanban_complete", {"summary": "checked", "metadata": metadata})))

    def confirmed(self) -> str:
        card = self.pending()
        out = self.hand_over(card, self.checker(card).check_zip())
        self.assertTrue(out.get("ok"), out)
        return card

    def assessed(self) -> str:
        """The body of the one assessment Card the report now leads to."""
        card = self.submit()["retry_limit"]["assessment_task_id"]
        return _bodies()[card]

    def stops(self, needle: str, **changes: Any) -> str:
        """The report is refused and leaves the board, the Trail and the Unit's budget as they were."""
        before = self.everything()
        out = self.submit(**changes)
        self.assertEqual((out["ok"], {"retry_limit", "validation_task_id", "task_id"} & out.keys()), (False, set()), out)
        self.assertIn(needle, out["error"])
        self.assertEqual(self.everything(), before)
        return str(out["error"])

    def everything(self) -> tuple[Any, ...]:
        with contextlib.closing(_db()) as conn:
            cards = conn.execute("SELECT id, status, body, branch_name FROM tasks ORDER BY id").fetchall()
            runs = conn.execute("SELECT id, task_id, outcome, metadata FROM task_runs ORDER BY id").fetchall()
        return [tuple(c) for c in cards], [tuple(r) for r in runs], self.trail()

    def trail(self) -> list[str]:
        from factonio import trail
        return sorted(r["id"] for r in trail.query_decisions(workstream=WS, limit=500))

    def set_round(self, change: Any) -> None:
        """Rewrite the newest round's stored receipt, as an older version or damage would have left it."""
        from factonio.config.config import get_root_hermes_home_path
        import sqlite3

        row = _rows("spawn_verify")[0]
        evidence = json.loads(json.dumps(row["evidence"]))
        change(evidence)
        path = get_root_hermes_home_path() / "plugin-data" / "factonio" / "trail.db"
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("DROP TRIGGER IF EXISTS trg_decisions_no_update")  # in this disposable store only
            conn.execute("UPDATE decisions SET evidence_json = ? WHERE id = ?", (json.dumps(evidence), row["id"]))

    def before_versions(self) -> None:
        """Make the newest round one from before contract versions: no assignment, and a Behavior Card without a digest."""
        self.set_round(lambda ev: [ev.pop(k, None) for k in ("behavior_assignment", "acceptance_contract")])
        body = re.sub(r"^- Acceptance Contract(?: SHA-256)?: .*\n", "", _bodies()[self.lanes["behavior"]], flags=re.MULTILINE)
        self.edit("UPDATE tasks SET body = ? WHERE id = ?", body, self.lanes["behavior"])


# Real failures that differ only in symbols, the case of a key or a separator. A value of symbols alone is not blank.
DISTINCT = (("[]", "{}"), ("?!", "!?"), ("Returns []", "Returns {}"), ("Returns the key userId", "Returns the key userid"), ("Prints 1,000", "Prints 1.000"))
GATE = "factonio.foundation.store_kanban._require_card_creation"  # the last step before the creating transaction
TOPICS = ("Payment receipts", "Receipts for deferred payments", "Delivery of deferred invoices", "Merge Gate display", "Example app", "Use case import",
          "Receipts for example orders")
OWN_SECTIONS = ("Acceptance criteria", "Release packaging", "All Units", "Unit `u1`", "Unit `u1`: release packaging", "Unit 1: u1", "Unit u1",
                "Unit 1 (`u1`)", "Unit 1 — Some title (`u1`)", *TOPICS, "`u1`", "Unit `u1` — release", "Units u1 and u2", "Units `u2`, `u1`", "Units of measure", "Price per unit - rounding", "http2 and utf-8")
OTHER_SECTIONS = ("Use cases", "Edge use cases", "Use cases and examples", "Use cases for refunds", "Examples", "Worked example", "Examples of receipts",
                  "2. Examples: receipts", "**Example**", "Deferred", "Deferred criteria",
                  "Deferred to the Merge Gate", "Acceptance criteria (deferred)", "Merge Gate criteria", "Merge Gate acceptance criteria", "Unit `u2`",
                  "Unit u2", "Unit u2: release packaging", "Unit 2: u2", "Unit 2", "Unit 2 `u2`", "Unit 2 `u2` (note)", "Unit: billing", "`u2`", "`u2` — release", "Units u2 and u3",
                  *(f"Unit {name}{rest}" for name in ("billing", "`billing`", "u2") for rest in ("", ": release", " — release", " - release", " (release)")))
# With a plan of `alpha` and `omega`: assigned to both, and not to be resolved as a whole.
SHARED = ("Unit `alpha` and Unit `omega`", "Unit `omega` and Unit `alpha`", "Unit 1 (`alpha`) and Unit 2 (`omega`)", "Unit 2 (`omega`) and Unit 1 (`alpha`)",
          "Units 1 and 2", "Units 2 and 1")
UNRESOLVED = ("Units 1 and 7", "Unit 1 `missing`", "Units `alpha` and `missing`", "Unit `alpha` and Unit `missing`", "Units alpha and missing",
              "Unit 1 (`omega`) and Unit 2 (`alpha`)")
GOOD = {"change_id": 7, "head_sha": "a" * 40, "behavior_card_id": "t_beh", **ZIP}


class TestEvidence(AcceptanceCase):
    def test_a_report_is_read_strictly_and_never_echoed(self):
        self.assertEqual(ra.parse_report({**GOOD, "head_sha": "A" * 40}).head_sha, "a" * 40)
        cases: list[Any] = [None, [], "x", {}, {**GOOD, "command": "SECRET"}, *({k: v for k, v in GOOD.items() if k != gone} for gone in GOOD)]
        bad: dict[str, tuple[Any, ...]] = {
            "change_id": (True, 0, -1, "7", 7.0, None), "head_sha": ("a" * 39, "main", None, 7), "behavior_card_id": ("x", "", None, "t_a b"),
            **{k: (None, "", " \t", 7, ["SECRET"], "SECRET\0", "SECRET\x1b[0m", "SECRET" * 400, "\ud800 SECRET", "\u3000\xa0", "\u200b")
               for k in ("criterion", "input", "expected", "observed")}}
        cases += [{**GOOD, k: v} for k, values in bad.items() for v in values]
        cases += [{**GOOD, "criterion": "SECRET\nline"}, {**GOOD, "observed": " NOTICE.txt   present\n"},
                  {**GOOD, "observed": GOOD["expected"]}]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ra.AcceptanceRefused) as caught:
                ra.parse_report(case)
            self.assertNotIn("SECRET", str(caught.exception))
        for expected, observed in (("n < 5", "n > 5"), ("exit 0", "exit 1"), ("one push", "one push, one create"), *DISTINCT):
            ra.parse_report({**GOOD, "expected": expected, "observed": observed})

    def found(self, goals: str, unit: Optional[str] = "u1", text: str = "It greets.", units: Any = (), plan: Any = ()) -> bool:
        document = f"## Goals and acceptance criteria\n\n{goals}\n\n## Non-goals\n\n- [ ] Later.\n"
        with contextlib.suppress(ra.AcceptanceRefused):
            ra.find_criterion(document.encode(), text, unit, frozenset(units), dict(plan))
            return True
        return False

    def test_only_one_plain_checkbox_of_this_unit_counts(self):
        found = self.found
        for goals in ("- [ ] It greets.", "- [x] It greets.\n- [ ] Other.", "### Acceptance criteria\n\n- [ ] It greets.",
                      "* [ ] It greets.", *(f"### {title}\n\n- [ ] It greets." for title in OWN_SECTIONS),
                      "### Unit u1\n\n#### Packaging\n\n- [ ] It greets.", "### Unit `u2`\n\n- [ ] Other.\n\n### Packaging\n\n- [ ] It greets."):
            self.assertTrue(found(goals), goals)
        for goals in ("- [ ] It greets. Twice.", "- It greets.", "- [ ] It greets.\n- [ ] It greets.", "```\n- [ ] It greets.\n```",
                      "<!--\n- [ ] It greets.\n-->", "> - [ ] It greets.", "- a\n  - [ ] It greets.", "- [ ] It greets.\n  Unless late.",
                      "- [ ] It greets.\n  - only here", *(f"### {title}\n\n- [ ] It greets." for title in OTHER_SECTIONS),
                      *(f"### {title}\n\n#### Acceptance criteria\n\n- [ ] It greets." for title in OTHER_SECTIONS),
                      *(f"### Unit `u1`\n\n#### {title}\n\n- [ ] It greets." for title in OTHER_SECTIONS)):
            self.assertFalse(found(goals), goals)
        for label in ("Unit `u2`: ", "Unit u2: ", "`u2`: ", "Unit 2: u2: ", "**Unit u2:** ", "Unit billing — ", "For Unit `u2`, ", "`forge_checks`: ", "Deferred: ", "Example: "):
            for unit in ("u1", None):
                self.assertFalse(found(f"- [ ] {label}it greets.", unit, f"{label}it greets."), (label, unit))
        for text in ("Unit u1: it greets.", "`u1`: it greets.", "Unit 1: u1: it greets.", "It shows the unit price: 5.",
                     "All Units greet.", "It shows two examples: a and b.", "`NOTICE.txt`: listed.", "It lists deferred examples."):
            self.assertTrue(found(f"- [ ] {text}", text=text), text)
        for title, applies in (("Release packaging", True), ("All Units", True), ("Unit `u1`", False), ("Unit 1", False)):
            self.assertEqual(found(f"### {title}\n\n- [ ] It greets.", None), applies, title)
        self.assertFalse(found("### Unit u2: x\n\n- [ ] It greets.", "unit"))
        self.assertFalse(found("- [ ] It greets.", text="Later."))

    def test_a_known_unit_is_matched_as_an_identifier_never_as_a_word(self):
        found = self.found
        for title in ("Unit 2 `u2`", "Unit 2 `u2` (note)", "Landing Page `[u2]`", "Landing page (u2)", "Unit u2 packaging", "u2", "u2: packaging"):
            for goals, text in ((f"### {title}\n\n- [ ] It greets.", "It greets."), (f"- [ ] {title}: it greets.", f"{title}: it greets.")):
                self.assertEqual([found(goals, unit, text, ("u1", "u2")) for unit in ("u1", "u2", None)], [False, True, False], goals)
        for title in ("The u2 page", "Unit `u1` before `u2`", "Unit 1 (`u1`)", "Unit 1 — Some title (`u1`)", "Packaging", "Receipt of packaging"):
            self.assertTrue(found(f"### {title}\n\n- [ ] It greets.", units=("u1", "u2", "packaging")), title)
        self.assertTrue(found("- [ ] It calls `u2` once.", text="It calls `u2` once.", units=("u1", "u2")))

    def test_a_unit_number_means_its_place_in_the_plan_never_a_name(self):
        plans = {("2", "land"): {
                    "Unit 2": "land", "Unit 2: release": "land", "Unit 2 `land`": "land", "Unit 2: land": "land", "Unit `2`": "2", "`2`": "2",
                    "Unit `2`: release": "2", "Unit 1": "2", "Unit 1 `2`": "2", "Unit 1: 2": "2", "Unit 1 2": "2", "Units 1 and 2": "2 land",
                    "Units 1, 2": "2 land", "Units `2` and `land`": "2 land", "Release for Unit 2": "land", "Unit 2. Release": "land",
                    "Unit 2 `2`": "", "Unit 2: 2": "", "2": "", "Unit 1 `land`": "", "Unit 1: land": "", "Unit 3": "", "Unit 3 `land`": "",
                    "Unit 2 deferred": "", "Unit 2 examples": "", "Unit 2: Merge Gate criteria": "", "Release packaging": "2 land", "Price per unit 5": "2 land"},
                 ("u1", "u2"): {"Unit 1": "u1", "Unit 1 release": "u1", "Unit 2": "u2", "Unit 1: u1": "u1", "Unit 2 `u1`": "", "Unit 1: `u1` before `u2`": "u1",
                                "Units 1 and 2": "u1 u2", "Unit 7: u1": ""}}
        for units, titles in plans.items():
            plan = {str(n): unit for n, unit in enumerate(units, 1)}
            for title, applies in titles.items():
                for goals, text in ((f"### {title}\n\n- [ ] It greets.", "It greets."), (f"- [ ] {title}: it greets.", f"{title}: it greets.")):
                    with self.subTest(goals=goals):
                        self.assertEqual([u for u in units if self.found(goals, u, text, units, plan)], applies.split())
                        self.assertEqual(self.found(goals, None, text, units, plan), title in ("Release packaging", "Price per unit 5"))
        for title, applies in (("Unit 2", False), ("Release for Unit 2", False), ("Unit `2`", True), ("Unit 2: `2`", True)):  # no plan, so no number is known
            self.assertEqual(self.found(f"### {title}\n\n- [ ] It greets.", "2", units=("2", "land")), applies, title)

    def test_a_numbered_heading_is_resolved_by_the_reviewed_plan_through_the_tool(self):
        dag = "\n## Task DAG\n\n1. `2`: Package (depends on: none)\n2. `land`: Land (depends on: `2`)\n"
        for title, applies in (("Unit 2", ("land",)), ("Unit 2 `land`", ("land",)), ("Unit `2`", ("2",)), ("Unit 2 `2`", ())):
            for unit in ("2", "land"):
                with self.subTest(title=title, unit=unit):
                    self.assertEqual(self.started(title, dag, unit=unit), unit in applies)

    def test_only_whole_assignment_or_a_pinned_older_round_proves_the_contract(self):
        sha, spec = "1" * 64, "2" * 64
        whole = {"state": "assigned", "card_id": "t_b", "source": "acceptance_document", "sha256": sha}
        body, old = f"## Card\n- Acceptance Contract SHA-256: `{sha}` (x)\n\n## Rest\n", {"state": "version_not_recorded"}
        self.assertEqual(ra.contract_proof(whole, spec, "t_b", body), (ra.ASSIGNED, "acceptance_document", sha))
        self.assertEqual(ra.contract_proof(old, spec, "t_b", "## Card\n"), (ra.REVIEWED_GOALS, None, spec))
        damaged = ra.assignment_history({"behavior_assignment": None, "verify_behavior_task_id": "t_b"}, lambda _: True)
        refused = [(whole, spec, "t_other", body), (whole, spec, "t_b", "## Card\n"), ({"state": "unavailable"}, spec, "t_b", body),
                   (damaged, spec, "t_b", "## Card\n"), (old, spec, "t_b", body), (old, None, "t_b", "## Card\n"), (None, spec, "t_b", "## Card\n")]
        for case in refused:
            with self.subTest(case=case), self.assertRaises(ra.AcceptanceRefused):
                ra.contract_proof(*case)

    def test_a_result_must_be_whole_public_and_about_this_revision(self):
        good = {"outcome": "reproduced", "head_sha": "a" * 40, "contract_sha256": "c" * 64, "criterion_applies": True,
                "expectation_follows": True, "same_failure": True, "clean_checkout": True, "observed": "Two entries only",
                "evidence": [{"action": "listed", "result": "two"}], "fault": None, "not_confirmed": []}

        def failures(hidden: Any = frozenset({"secret-case.md"}), expected: str = "NOTICE.txt present", **changes: Any) -> list[str]:
            meta = {k: v for k, v in {**good, **changes}.items() if v is not ...}
            return ra.result_failures(meta, head_sha="a" * 40, contract_sha256="c" * 64, expected=expected, hidden=hidden)

        fault = {k: "seen" for k in ra.FAULT_FIELDS}
        for changes in ({}, {"fault": fault}, {"outcome": "not_reproduced", "same_failure": False},
                        {"outcome": "inconclusive", "head_sha": ..., "evidence": [], "criterion_applies": False}):
            self.assertEqual(failures(**changes), [], changes)
        for changes in ({"outcome": "pass"}, {"outcome": ...}, *({k: ...} for k in good if k != "outcome"), {"head_sha": "b" * 40},
                        {"contract_sha256": "d" * 64}, {"evidence": []}, {"evidence": ["ran it"]}, {"evidence": [{"action": "a"}]},
                        {"evidence": good["evidence"] * 13}, {"fault": {**fault, "fired": " "}}, {"fault": {"fired": "yes"}}, {"fault": "fired"},
                        {"observed": "NOTICE.txt present"}, {"observed": "NOTICE.txt\t present "}, {"observed": "see /home/me/x"}, {"observed": "secret-case.md failed"},
                        {"not_confirmed": [7]}, {"clean_checkout": 1},
                        *({k: False} for k in ("criterion_applies", "expectation_follows", "same_failure", "clean_checkout"))):
            self.assertTrue(failures(**changes), changes)
        for result, blank in (("{}", False), ("[]", False), ("", True), (" \t", True), ("\u200b", True)):
            self.assertEqual(bool(failures(evidence=[{"action": "ran", "result": result}], observed=result)), blank, repr(result))
        for expected, observed in DISTINCT:
            self.assertEqual(failures(expected=expected, observed=observed), [], observed)
            self.assertTrue(failures(expected=expected, observed=expected.replace(" ", "  ")), expected)
        self.assertTrue(failures(None))
        self.assertTrue(failures(outcome="not_reproduced", same_failure=False, criterion_applies=False))
        self.assertNotIn("/home/me", " ".join(failures(observed="see /home/me/x")))

    def test_every_unproved_prerequisite_refuses_and_only_a_proven_failure_is_assessed(self):
        good = ra.Standing(True, None, False, True, True, True, True)
        self.assertIsNone(ra.standing_refusal(good))
        for field, value in {"limit_reached": False, "decision_reason": "x", "repeated": True, "advice_only": False, "same_change": False,
                             "same_check": False, "base_known": False}.items():
            self.assertIsNotNone(ra.standing_refusal(good._replace(**{field: value})), field)
        result = ra.CheckedResult("reproduced", "a" * 40, "c" * 64, True, True, True, True, "x", [], None, [])
        done = ra.CheckState("t_c", "done", True, True, True, result, 3)
        self.assertEqual([ra.check_route(None), ra.check_route(done), ra.check_route(done._replace(status="archived"))],
                         ["issue", "assess", "assess"])
        for status in ("ready", "running", "blocked"):
            self.assertEqual(ra.check_route(done._replace(status=status, finished=False)), "wait")
        for changes in ({"issued": False}, {"current": False}, {"result": None}, {"run_id": None}, {"finished": False},
                        {"finished": False, "status": "archived"}):
            with self.subTest(changes=changes), self.assertRaises(ra.AcceptanceRefused):
                ra.check_route(done._replace(**changes))
        for outcome, needle in ((ra.NOT_REPRODUCED, "observed the promised behavior"), (ra.INCONCLUSIVE, "was inconclusive")):
            check = done._replace(result=result._replace(outcome=outcome))
            self.assertEqual(ra.check_route(check), "unconfirmed")
            self.assertIn(needle, str(ra.unconfirmed(check)))

    def test_private_text_and_a_wrong_criterion_start_nothing(self):
        with self.world():
            hidden = self.home / "plugin-data" / "factonio" / "runs" / WS / "holdout"
            hidden.mkdir(parents=True, exist_ok=True)
            (hidden / "zebra-case.md").write_text("private")
            for text in ("see holdout/x", "the zebra-case.md scenario", "in /home/me/app", "at https://x.example/a", "token=abcdef123456"):
                said = self.stops("restricted name", observed=text)
                self.assertEqual((text in said, "observed holds a path" in said, "in plain words" in said, "criterion holds" in said),
                                 (False, True, True, False), said)
            with mock.patch("factonio.orchestrator.finding_retry.restricted_scenario_names", return_value=None):
                self.assertNotIn("plain words", self.stops("restricted names cannot be read"))
            self.stops("unambiguous public Goals checkbox", criterion="The release ZIP includes NOTICE.txt")

    def test_a_criterion_the_barrier_withholds_is_called_unsupported_not_reworded(self):
        with self.world({**ZIP, "criterion": "The `/status` page lists NOTICE.txt."}):
            said = self.stops("rewording cannot help")
            self.assertEqual(("criterion holds" in said, "not supported here" in said, "/status" in said, "plain words" in said),
                             (True, True, False, False))

    def test_a_failure_in_case_brackets_or_separators_passes_both_handoffs(self):
        for expected, observed in DISTINCT:
            with self.subTest(expected=expected), self.world():
                self.stops("must describe different results", expected=expected, observed=expected.replace(" ", " \t"))
                self.sent |= {"expected": expected, "observed": observed}
                card = self.pending()
                result = self.checker(card).check_zip()
                self.assertIn("nothing was reproduced", json.dumps(self.hand_over(card, {**result, "observed": expected})))
                self.assertTrue(self.hand_over(card, {**result, "observed": observed})["ok"])
                self.assertIn(json.dumps(observed), self.assessed())

    def started(self, title: str, rest: str = "", **world: Any) -> bool:
        """Whether the report starts its check when only the heading above the one criterion (and what follows it) differs."""
        def under(criterion: str, real: Any = contract) -> str:
            return str(real(criterion)).replace("- [ ] ", f"### {title}\n\n- [ ] ", 1) + rest
        with mock.patch(f"{__name__}.contract", under), self.world(**world):
            if "validation_task_id" in (first := self.submit()):
                self.assertEqual((self.submit(), len(_rows(ra.CHECK_DECISION)), len(_rows("spawn_assessment"))), (first, 1, 0))
                return True
            self.stops("unambiguous public Goals checkbox")
            return False

    def test_a_heading_scopes_by_the_reviewed_units_through_the_tool(self):
        dag = "\n## Task DAG\n\n1. `u1`: Package (depends on: none)\n2. `u2`: Land (depends on: 1)\n"
        for title, applies in (("Release packaging", ("u1", "u2")), ("Unit 1 (`u1`)", ("u1",)), ("Unit 1 — Some title (`u1`)", ("u1",)),
                               ("Unit 2 `u2`", ("u2",)), ("Unit 2 `u2` (note)", ("u2",)), ("Landing Page `[u2]`", ("u2",)), ("Unit `x`", ())):
            for unit in ("u1", "u2"):
                with self.subTest(title=title, unit=unit):
                    self.assertEqual(self.started(title, dag, unit=unit), unit in applies)

    def test_only_the_opening_assignment_of_a_heading_owns_it_through_the_tool(self):
        dag = "\n## Task DAG\n\n1. `alpha`: Contract (depends on: none)\n2. `omega`: Trail UI (depends on: 1)\n"
        for title, owners in (("Unit 2 — Trail UI (depends on Unit 1 contract)", "omega"), ("Unit 2 — Trail UI, after Unit 1", "omega"),
                              ("Unit 2: Trail UI (needs Unit 1)", "omega"), ("Unit 2: Trail UI (needs `alpha`)", "omega"),
                              ("Unit `omega` — Trail UI (depends on Unit `alpha` contract)", "omega"), ("Units 1 and 2", "alpha omega"),
                              ("Unit 1 `omega`", "")):
            for unit in ("alpha", "omega"):
                with self.subTest(title=title, unit=unit):
                    self.assertEqual(self.started(title, dag, unit=unit), unit in owners.split())

    def test_a_mention_in_a_title_or_promise_assigns_and_excludes_nothing_through_the_tool(self):
        dag = "\n## Task DAG\n\n1. `u1`: Package (depends on: none)\n2. `u2`: Land (depends on: 1)\n"
        for title, criterion, starts in (
                ("Unit 1: status", "A running assessment gives its Unit state and activity running.", True),
                ("Unit 1: status", "A running assessment gives its Unit `state` and `activity` running.", True),
                ("Status rail", "Unit summaries (list items) carry a badge: it is visible.", True),
                ("Unit conversion", "Five miles convert to about eight kilometres.", True),
                ("Jobs", "A `queued` job shows its reason: the text is visible.", True),
                ("Jobs", "A `deferred` job shows its reason: the text is visible.", True),
                ("Docs", "The glossary (`Merge Gate` entry) lists the categories: conflicts and threads.", True),
                ("Unit 1: sync", "Sync the mirror under the safety rules of Unit 2. A failed sync reports: merged.", True),
                ("Unit `u2`", "The ZIP lists NOTICE.txt.", False), ("Packaging", "Unit `u2`: the ZIP lists NOTICE.txt.", False),
                ("Jobs", "Deferred: the text is visible.", False), ("Jobs", "Example: the text is visible.", False),
                ("Jobs", "Merge Gate: the text is visible.", False), ("Use cases", "The text is visible.", False)):
            with self.subTest(title=title, criterion=criterion):
                self.assertEqual(self.started(title, dag, claim={**ZIP, "criterion": criterion}), starts)

    def test_a_mention_is_read_alike_in_any_punctuation(self):
        units, plan = ("alpha", "omega"), {"1": "alpha", "2": "omega"}
        headings = {"Unit 2 Trail UI for Unit 1": "omega", "Unit 2 — Trail UI, after `alpha`": "omega", "Unit 2, after Unit 1": "omega",
                    "`omega` — Trail UI (needs `alpha`)": "omega", "Unit 2 (`omega`) — after `alpha`": "omega", "Units 1 & 2 — shared": "alpha omega",
                    "Unit 1 (`omega`)": "", "Unit 1: omega": "", "Unit `x`": "", "Unit `x`: release": "", "Trail UI (Unit `x`)": "", "Trail UI (Unit 7)": "",
                    "Trail UI (Unit 2)": "omega", "Release packaging for Unit 2": "omega", "Unit 1 — examples of `omega`": "", "Examples for Unit 1": "",
                    **dict.fromkeys(("Unit conversion: metric", "Unit `state` field", "`state`", "Trail UI (needs Unit 1)", "Status of `deferred` jobs",
                                     "Glossary (`Merge Gate` entry)"), "alpha omega")}
        labels = {"Unit 2 — it lands (needs Unit 1).": "omega", "Unit 1: it needs Unit 2: yes.": "alpha", "**Unit 2:** it lands.": "omega",
                  "For Unit 2, it lands.": "omega", "Unit 1 `omega`: it lands.": "", "Unit `state`: running.": "", "Unit 1: deferred: it lands.": "",
                  **dict.fromkeys(("**Deferred:** it lands.", "`Deferred` — it lands.", "(deferred) it lands.", "Signing (deferred): it lands."), ""),
                  **dict.fromkeys(("A **deferred** job shows its reason - it is visible.", "A (deferred) job shows its reason — it is visible.",
                                   "The glossary (Merge Gate) lists: conflicts.", "It follows the rules of Unit 2: a failed sync reports merged.",
                                   "It follows the rules of Unit `omega` — a failed sync reports merged.", "It calls `omega`: once.",
                                   "Unit `state` shows running: yes.", "`state`: running."), "alpha omega")}
        for text, owners in (*((f"### {title}\n\n- [ ] It greets.", who) for title, who in headings.items()), *((f"- [ ] {label}", who) for label, who in labels.items())):
            with self.subTest(text=text):
                self.assertEqual([u for u in units if self.found(text, u, text.rpartition("- [ ] ")[2], units, plan)], owners.split())

    def test_a_shared_assignment_starts_one_check_for_each_owner_and_an_unresolved_one_none_through_the_tool(self):
        dag = "\n## Task DAG\n\n1. `alpha`: Contract (depends on: none)\n2. `omega`: Trail UI (depends on: 1)\n"
        for assigned, owners in (*((text, "alpha omega") for text in SHARED), *((text, "") for text in UNRESOLVED), ("Unit 2 (needs Unit 1)", "omega")):
            for unit in ("alpha", "omega"):
                with self.subTest(assigned=assigned, unit=unit):
                    self.assertEqual(self.started(assigned, dag, unit=unit), unit in owners.split())
        for assigned, starts in ((SHARED[0], True), (SHARED[3], True), (UNRESOLVED[0], False), (UNRESOLVED[-1], False)):
            with self.subTest(label=assigned):
                claim = {**ZIP, "criterion": f"{assigned}: the ZIP lists NOTICE.txt."}
                self.assertEqual(self.started("Packaging", dag, claim=claim, unit="omega"), starts)

    def test_an_assignment_is_read_whole_and_ends_at_the_description(self):
        units, plan = ("alpha", "omega", "gamma"), {"1": "alpha", "2": "omega", "3": "gamma"}
        cases = {
            "alpha omega": (*SHARED, "Unit 1 and Unit 2", "Units `alpha`, `omega`", "Unit alpha and Unit omega", "Unit 1: alpha and Unit 2: omega",
                            "Units 1 `alpha`, 2 `omega`", "Units 1 and 2 (`alpha` and `omega`)", "Unit 1 (package) and Unit 2 (land)", "Unit 1 and `omega`",
                            "Units 1–2", "Trail UI (Unit 1 and Unit 2)", "Release for Units 1 and 2", "`alpha` and Unit `omega`", "Unit 1 `alpha` and `omega`"),
            "alpha omega gamma": ("Units 1, 2, and 3", "Unit 1, Unit 2, and Unit 3", "Units 1–3", "Unit conversion, metric", "alpha and friends",
                                  "Unit `state` and `activity` fields", "Unit `state` deferred", "Price for unit 5"),
            "": (*UNRESOLVED, "Units 7 and 1", "Unit 1 and Unit 7", "Units 1–7", "Unit 1 (`missing`)", "Unit 1: `missing`", "Units `missing` and `alpha`",
                 "Unit 1 and Unit missing", "Units 1 and missing release", "Unit 1: omega and Unit 2: alpha", "Units 1 and 2 (`omega`, `alpha`)",
                 "Unit 1 (`alpha`, `omega`)", "Unit 1 (`alpha`) and Unit 2 (`missing`)", "Unit `alpha` (Unit 2)", "Trail UI (Units 1 and 7)",
                 "Trail UI (Unit 1 `missing`)", "Release for Units 1 and 7", "`alpha` and `missing`", "Unit 1 and Unit 2 deferred", "Unit 1 (`alpha`): examples"),
            "omega": ("Unit 2, after Unit 1", "Unit 2 and later work", "Unit 2 and unit tests", "Unit 2 `state` field", "Unit 2 — `doctor`", "Unit 2, `config` cleanup",
                      "Unit 2: alpha and friends", "Unit 2 `omega` (needs `alpha`)", "Unit 2 — trail and Unit 1 contract", "Unit `omega` (Unit 2)", "Price for unit 5 (`omega`)")}
        for owners, texts in cases.items():
            for text in texts:
                for goals, criterion in ((f"### {text}\n\n- [ ] It greets.", "It greets."), (f"- [ ] {text}: it greets.", f"{text}: it greets.")):
                    with self.subTest(goals=goals):
                        self.assertEqual([u for u in units if self.found(goals, u, criterion, units, plan)], owners.split())
        for text in ("Unit 1 (`alpha`) and Unit 2 (`other`)", "Unit `other` and Unit `alpha`"):  # without a plan another Unit may be unknown
            self.assertEqual([self.found(f"### {text}\n\n- [ ] It greets.", u, units=units) for u in units], [True, False, False], text)

    def test_a_criterion_that_the_checker_cannot_apply_is_never_assessed(self):
        with self.world({**ZIP, "criterion": "The ZIP follows the rules of Unit 2. It lists: NOTICE.txt."}):
            card = self.pending()
            result = {**self.checker(card).check_zip(), "criterion_applies": False}
            self.assertIn("criterion_applies", json.dumps(self.hand_over(card, result)))
            self.assertTrue(self.hand_over(card, {**result, "outcome": "inconclusive"})["ok"])
            self.stops("inconclusive")
            self.assertEqual(_rows("spawn_assessment"), [])

    def test_a_unit_named_like_an_excluded_section_is_a_unit_through_the_tool(self):
        own = {"define-use-cases": ("Unit 1 `define-use-cases`", "Unit `define-use-cases`", "Unit define-use-cases: packaging",
                                    "Unit 1 `define-use-cases` (amended scope)"),
               "worked-examples": ("Unit `worked-examples`",), "examples": ("Unit `examples`", "Unit examples: packaging")}
        other = ("Unit 2 `define-cards`", "Use cases", "Worked example", "Edge use cases", "Unit `{0}`: Examples", "Unit `{0}`: examples", "Unit {0} examples")
        for slug, titles in own.items():
            dag = f"\n## Task DAG\n\n1. `{slug}`: Package (depends on: none)\n2. `define-cards`: Land (depends on: 1)\n"
            for title in (*titles, *(other if slug == "define-use-cases" else other[-3:]), *(("examples", "Unit examples: examples") if slug == "examples" else ())):
                with self.subTest(slug=slug, title=title):
                    self.assertEqual(self.started(title.format(slug), dag, unit=slug), title in titles)
            self.assertFalse(self.found(f"### {titles[0]}\n\n- [ ] It greets.", "define-cards", units=(slug, "define-cards")))
            for nested, applies in (("Examples", False), ("examples", False), ("Packaging", True)):
                self.assertEqual(self.found(f"### {titles[0]}\n\n#### {nested}\n\n- [ ] It greets.", slug, units=(slug,)), applies, nested)
            self.assertTrue(self.found(f"- [ ] Unit `{slug}`: it greets.", slug, f"Unit `{slug}`: it greets."))

    def test_an_excluded_word_in_a_topic_excludes_nothing_through_the_tool(self):
        receipt = {"criterion": "The customer receipt displays the transaction amount.", "input": "Open the receipt after checkout",
                   "expected": "The amount is visible", "observed": "The amount is blank"}
        for title, starts in (*((topic, True) for topic in TOPICS[:3]), ("Deferred criteria", False), ("Use cases", False), ("Worked example", False),
                              ("Edge use cases", False), ("Example app", True), ("Unit `u2`", False)):
            with self.subTest(title=title):
                self.assertEqual(self.started(title, claim=receipt), starts)

    def test_a_unit_with_cards_is_known_without_a_task_dag(self):
        def under(criterion: str, real: Any = contract) -> str:
            return str(real(criterion)).replace("- [ ] ", "### Landing Page `[u2]`\n\n- [ ] ", 1)
        with mock.patch(f"{__name__}.contract", under), self.world():
            self.build(unit="u2")
            self.stops("unambiguous public Goals checkbox")

    def test_a_conforming_artifact_with_the_same_allegation_is_not_confirmed(self):
        with self.world(files={"NOTICE.txt": "n\n"}):
            card = self.pending()
            result = self.checker(card).check_zip()
            self.assertEqual(result["outcome"], "not_reproduced")
            blocked = self.hand_over(card, {**result, "outcome": "reproduced"})  # agreeing with the reporter is not enough
            self.assertIn("same_failure", json.dumps(blocked))
            self.assertTrue(self.hand_over(card, result)["ok"])
            self.stops("not confirmed")

    def test_an_inconclusive_check_is_not_confirmed(self):
        with self.world():
            card = self.pending()
            self.assertTrue(self.hand_over(card, {**self.checker(card).check_zip(), "outcome": "inconclusive"})["ok"])
            self.stops("inconclusive")

    def test_a_result_without_the_checked_handoff_or_changed_after_it_proves_nothing(self):
        with self.world():
            card = self.pending()
            result = self.checker(card).check_zip()
            _complete(card, {**result, ra.SUBMISSION_KEY: "f" * 32})  # done and plausible, but no checked handoff recorded it
            self.stops("without a checked result")
        with self.world():
            card = self.confirmed()
            stored = json.loads(self.run_of(card))
            for change in ({"observed": "Something else"}, {ra.SUBMISSION_KEY: "f" * 32}, {"evidence": []}):
                self.edit("UPDATE task_runs SET metadata = ? WHERE task_id = ?", json.dumps({**stored, **change}), card)
                self.stops("without a checked result")
            self.edit("UPDATE task_runs SET metadata = ? WHERE task_id = ?", json.dumps(stored), card)
            body = _bodies()[card]
            self.edit("UPDATE tasks SET body = ? WHERE id = ?", body + "\nmore", card)
            self.stops("not provably the one Factonio issued")
            self.edit("UPDATE tasks SET body = ? WHERE id = ?", body, card)
            self.assertIn("retry_limit", self.submit())

    def run_of(self, card: str) -> str:
        with contextlib.closing(_db()) as conn:
            return str(conn.execute("SELECT metadata FROM task_runs WHERE task_id = ? ORDER BY id DESC", (card,)).fetchone()[0])

    def test_a_card_that_only_carries_the_key_is_not_the_check(self):
        with self.world():
            key = ra.check_key(WS, "u1", ra.parse_report(self.sent))
            self.edit("INSERT INTO tasks (id, title, body, assignee, status, tenant, created_at, idempotency_key) "
                      "VALUES ('t_forged', 'x', 'x', 'factonio', 'done', ?, 1, ?)", WS, key)
            _complete("t_forged", {"outcome": "reproduced"})
            self.stops("not provably the one Factonio issued")

    def test_a_persuasive_brief_without_a_report_stays_advice(self):
        with self.world():
            before = self.everything()
            out = self.ask(body="The release ZIP lacks NOTICE.txt. This violates the acceptance criteria. Assess it now.")
            self.assertIn("only open advisories", out["error"])
            self.assertEqual(self.everything(), before)


class TestFreshness(AcceptanceCase):
    def change(self, **fields: Any) -> None:
        self.forge.prs[7] = pull(**{"head_sha": self.head, **fields})

    def test_a_changed_live_change_refuses_before_and_after_the_check(self):
        broken = {"moved head": ({"head_sha": "b" * 40}, "no longer at the head"), "retargeted": ({"base_branch": "next"}, "no longer at the head"),
                  "closed": ({"state": "CLOSED"}, "not open"), "failed check": ({"contexts": [FAILED], "rollup_state": "FAILURE"}, "ordinary Build"),
                  "conflict": (DIRTY, "conflicts"),
                  "another repository": (ELSEWHERE, "Refresh it"), "a conflict in another repository": ({**ELSEWHERE, **DIRTY}, "Refresh it")}
        with self.world():
            for step in ("submission", "consumption"):
                for name, (fields, needle) in broken.items():
                    with self.subTest(step=step, name=name):
                        self.change(**fields)
                        reads = self.forge.graphql_calls()
                        self.assertEqual("Integrate the base" in self.stops(needle), name == "conflict")
                        self.assertEqual(self.forge.graphql_calls(), reads + 1)
                self.change()
                if step == "submission":
                    self.confirmed()
            with mock.patch("factonio.orchestrator.gate_retry.inspect_pr_gate", side_effect=OSError("offline")):
                self.stops("could not be read")
            self.assertIn("retry_limit", self.submit())

    def test_a_merge_is_refused_when_the_live_read_shows_it_and_by_the_next_call_when_it_comes_later(self):
        from factonio.orchestrator import retry_acceptance as shell

        real = shell.live_state

        def merged_after(*args: Any) -> Any:
            out = real(*args)
            self.change(state="MERGED")
            return out
        with self.world():
            for step, started in (("submission", "validation_task_id"), ("consumption", "retry_limit")):
                with self.subTest(step=step):
                    self.change(state="MERGED")
                    self.stops("not open")
                    self.change()
                    with mock.patch.object(shell, "live_state", merged_after):
                        out = self.submit()
                    self.assertIn(started, out)
                    self.stops("not open")
                    self.change()
                    if step == "submission":
                        card = out["validation_task_id"]
                        self.assertTrue(self.hand_over(card, self.checker(card).check_zip())["ok"])

    def test_a_moved_tip_of_the_same_base_changes_nothing_and_the_reviewed_base_is_kept(self):
        with self.world():
            self.confirmed()
            self.change(baseRefOid="d" * 40)
            card = self.submit()["retry_limit"]["assessment_task_id"]
            self.assertIn(f'- reviewed base: "main at {"c" * 40}"', _bodies()[card])

    def test_a_newer_review_or_a_rerun_check_retires_the_old_report(self):
        with self.world():
            check = self.confirmed()
            _complete(self.lanes["code2"], {"verdict": "pass", "findings": [], "head_sha": self.head, "prior_findings": self.fixed})
            self.assertIn("changed since", self.stops(check))
            self.lanes = self.review()
            self.stops("not the Behavior Check of the Unit's newest review")

    def test_the_promise_must_still_be_the_reviewed_one(self):
        with self.world():
            self.confirmed()
            for path in (self.spec, self.acceptance):
                kept = path.read_bytes()
                path.write_bytes(kept + b"\nAn edit.\n")
                self.stops("run a fresh Verify")
                path.write_bytes(kept)
            self.assertIn("retry_limit", self.submit())

    def test_a_restored_budget_refuses_at_both_steps(self):
        with self.world():
            _set_repo_field("acme-svc", max_retries=2)
            self.stops("not proven spent")
            _set_repo_field("acme-svc", max_retries=1)
            self.confirmed()
            _set_repo_field("acme-svc", max_retries=2)
            self.stops("not proven spent")
            _set_repo_field("acme-svc", max_retries=1)
            self.assertIn("retry_limit", self.submit())

    def test_a_record_that_changes_during_the_live_read_starts_nothing(self):
        from factonio.orchestrator import retry_acceptance as shell

        with self.world():
            real = shell.live_state

            def slow(*args: Any) -> Any:
                self.edit("UPDATE tasks SET body = body || ' ' WHERE id = ?", self.newest)
                return real(*args)
            cards = len(_bodies())
            with mock.patch.object(shell, "live_state", slow):
                self.assertIn("changed while this request was handled", self.submit()["error"])
            self.assertEqual((len(_bodies()), _rows(ra.CHECK_DECISION)), (cards, []))

    def test_a_panel_from_before_contract_versions_counts_by_its_pinned_specification(self):
        with self.world(inherited=True):
            self.before_versions()
            card = self.pending()
            self.assertNotIn(str(self.acceptance), _bodies()[card])
            checker = self.checker(card)
            self.assertEqual(checker.contract.decode().split("\n## ")[1:], [])  # the Goals alone
            self.assertTrue(self.hand_over(card, checker.check_zip())["ok"])
            before = _rows("spawn_verify")[0]["evidence"]
            assessment = self.assessed()
            pinned = hashlib.sha256(self.spec.read_bytes()).hexdigest()
            self.assertIn(f'- contract: "reviewed Specification Goals, sha256 {pinned}"', assessment)
            self.assertNotIn(ra.ASSIGNED, assessment)
            self.assertEqual(_rows("spawn_verify")[0]["evidence"], before)

    def test_missing_or_damaged_older_proof_is_never_replaced_by_todays_text(self):
        def drop_pins(ev: dict[str, Any]) -> None:
            ev.pop("review_pins")

        def damage(ev: dict[str, Any]) -> None:
            ev["behavior_assignment"]["sha256"] = "0" * 64

        with self.world():
            self.before_versions()
            kept = self.spec.read_bytes()
            self.spec.write_bytes(kept + b"\nAn edit outside the Goals.\n")
            self.stops("run a fresh Verify")
            self.spec.write_bytes(kept)
            self.set_round(drop_pins)
            self.stops("do not prove which acceptance contract")
        with self.world():
            self.set_round(damage)
            self.stops("do not prove which acceptance contract")
        with self.world():
            stored = next((self.acceptance.parent / "acceptance-versions").iterdir())
            stored.chmod(0o600)
            stored.write_bytes(b"other")
            self.stops("do not prove which acceptance contract")


class TestRouting(AcceptanceCase):
    @contextlib.contextmanager
    def fault(self) -> Iterator[list[str]]:
        """The sensitivity fault, in this process alone: the confirmed route falls back to the advisory refusal."""
        from factonio.orchestrator import retry_acceptance as shell, retry_limit

        fired: list[str] = []

        def advisory_first(workstream: str, board: Any, repo: Any, unit: Any, context: Any, runs: Any, *_: Any) -> Any:
            fired.append(FAULT)
            return retry_limit._refuse_advisory_only(workstream, board, unit, context, runs, str)
        with mock.patch.object(shell, "limit_reached", advisory_first) if FAULT == "advisory-first" else contextlib.nullcontext():
            yield fired

    def test_confirmed_failure(self):
        with self.world(), self.fault() as fired:
            review = {i: _bodies()[i] for i in self.lanes.values()}
            check, unit = self.confirmed(), self.unit()
            cards, builds, _ = self.state()
            out = self.submit()
            found = len(_rows("spawn_assessment"))
            self.assertEqual(found, 1, f"{FAULT or 'intact'} (fault ran {len(fired)} times): expected one assessment, found {found}")
            limit = out["retry_limit"]
            card = limit["assessment_task_id"]
            self.assertEqual(limit, {"unit": "u1", "retries_used": 1, "max_retries": 1, "decision_id": None, "awaiting": "assessment",
                                     "assessment_task_id": card})
            self.assertEqual((self.state(), self.unit()), ((cards | {card}, builds, 1), unit))
            self.assertEqual({i: _bodies()[i] for i in review}, review)
            again = self.everything()
            self.assertEqual(self.submit(), out)  # a replay through the public tool, whatever driver sends it
            self.assertEqual(self.everything(), again)

            body, link = _bodies()[card], _rows("spawn_assessment")[0]["evidence"]["acceptance_failure"]
            section = body.split("\n## Findings Ledger\n", 1)[1].split(ra.CONFIRMED_HEADING, 1)[1]
            for text in (self.head, self.newest, _rows("spawn_verify")[0]["id"], f"{REPO}#7", f"Card {check}, run {link['check_run_id']}",
                         "assigned Acceptance Contract", *ZIP.values(), "The archive lists CHANGES.md, README.md, release.txt"):
                self.assertIn(text, section)
            reported, seen = section.split("#### Reported by the driver")[1].split("#### Independently observed")
            self.assertEqual((ZIP["observed"] in reported, ZIP["observed"] in seen, "The archive lists" in reported), (True, False, False))
            self.assertEqual((link["check_card_id"], link["reference"]), (check, f"{check}#1"))
            self.assertIn(f"{self.lanes['code']}#1", body)  # the advisory stays listed as one

            from factonio.verification.retry_assessment import assessment_handoff_failures, ledger_open_code_ids, required_inventory_ids
            judged = {"outcome": "complete_fix", "why": "w", "recommendation": "r", "inventory": [
                {"finding_ids": [link["reference"]], "location": "release", "violation": "v", "fix": "f"}]}
            self.assertEqual((ledger_open_code_ids(body), required_inventory_ids(body)), ([], [link["reference"]]))
            self.assertEqual(assessment_handoff_failures(judged, required_inventory_ids(body)), [])
            self.assertTrue(self.hand_over(card, judged)["ok"])
            self.assertEqual(self.submit()["retry_limit"], {**limit, "awaiting": "owner_decision"})
            self.assertEqual((self.state(), self.unit()), ((cards | {card}, builds, 1), unit))
            self.assertIn("only open advisories", self.ask()["error"])  # the ordinary request learns nothing from it

    def test_one_more_build_always_owes_the_confirmed_failure(self):
        from factonio.orchestrator.retry_limit import read_board, record_retry_decision, registered_repo
        from factonio.orchestrator.retry_review import review_retry_terms
        from factonio.projections.retry_limit import RetryInputs, assessments_after
        from factonio.verification.retry_assessment import FIX_INVENTORY_HEADING, decision_binding_failures
        from factonio.verification.review_correction import parse_mandatory_findings
        from tests.test_v2_retry_limit import _Api, _mode, _run_id

        def judged(*ids: str, outcome: str = "complete_fix") -> dict[str, Any]:
            return {"outcome": outcome, "why": "w", "recommendation": "r", "inventory": [
                {"finding_ids": [i], "location": "release", "violation": f"broken {i}", "fix": "f"} for i in ids]}

        def decide(choice: str) -> dict[str, Any]:
            return record_retry_decision(REPO, WS, "u1", card, choice, "w", actor="cli")

        def served() -> tuple[Any, ...]:
            view, (tasks, runs) = api.unit()["retry_limit"], read_board(WS, None)
            step = assessments_after(RetryInputs(None, 1, tasks, tasks, runs, {card: "retry-assessment:u1:t_b"}, None, None))
            return step["t_b"][-1][1], view["label"], [i["finding_ids"] for i in view["assessment"]["inventory"]]
        api = _Api()
        with self.world():
            _mode("feature")
            ref, card = f"{self.confirmed()}#1", self.submit()["retry_limit"]["assessment_task_id"]
            advice, unusable = f"{self.lanes['code']}#1", ("warn", "Finished without a usable result", [])
            wrong: tuple[tuple[str, ...], ...] = ((), (advice,), ("t_other#1",), (ref.replace("#1", "#2"),), (ref.split("#")[0],))
            for ids in wrong:
                with self.subTest(handoff=ids):
                    self.assertIn("BLOCKED", json.dumps(self.hand_over(card, judged(*ids))))
            for ids in wrong:
                with self.subTest(stored=ids):
                    _complete(card, judged(*ids))  # as an older version, or a store edit, would have left it
                    with self.assertRaisesRegex(ValueError, "holds no valid outcome"):
                        decide("complete_fix")
                    self.assertEqual(served(), unusable)
            _complete(card, judged(advice, outcome="different_approach"))  # another outcome owes no such reference
            self.assertEqual(served(), ("pass", "Recommends a different approach", []))
            with self.assertRaisesRegex(ValueError, re.escape(ref)):
                decide("complete_fix")
            terms = review_retry_terms(REPO, WS, "u1", card, "different_approach", _run_id(card))["evidence"]["terms_digest"]
            body = _bodies()[card]
            self.edit("UPDATE tasks SET body = replace(body, ?, ?) WHERE id = ?", f'- reference: "{ref}"', '- reference: "t_other#1"', card)
            self.assertNotEqual(review_retry_terms(REPO, WS, "u1", card, "different_approach", _run_id(card))["evidence"]["terms_digest"], terms)
            self.edit("UPDATE tasks SET body = ? WHERE id = ?", body, card)

            _complete(card, judged(advice, ref))
            self.assertEqual(served(), ("pass", "Recommends one more Build", [[advice], [ref]]))
            decide("complete_fix")
            tasks, runs = read_board(WS, None)
            row, repo = _rows("retry_limit_decision")[0], registered_repo(REPO)
            for ids, failures in (((advice, ref), []), ((advice,), [f"inventory finding_ids miss required ids: {ref}"])):  # read again later
                later = {**runs, card: [{**runs[card][-1], "metadata": json.dumps(judged(*ids))}]}
                self.assertEqual(decision_binding_failures(row, repo=repo, workstream=WS, unit="u1", tasks=tasks, runs=later), failures)
            live = mock.Mock(head_sha=self.head, base_branch="main", state="open")
            with mock.patch("factonio.orchestrator.retry_pins.inspect_forge_change_identity", return_value=live):
                build = self.ask()
            self.assertIs(build["ok"], True, build)
            body = _bodies()[build["task_id"]]
            fixes = body.split(f"\n{FIX_INVENTORY_HEADING}\n", 1)[1].split("\n## ", 1)[0]
            self.assertIn(f"- `{ref}` at release: broken {ref}\n  - fix: f", fixes)
            self.assertEqual(parse_mandatory_findings(body), [])  # it is no finding of the review
            self.assertNotIn(ref, body.split("\n## Findings Ledger\n", 1)[1])

    def test_an_unreadable_reference_can_be_covered_by_no_inventory(self):
        section = f"## Card\n\n{ra.CONFIRMED_HEADING}\nGenerated.\n"
        for body, ids in ((None, []), ("## Card\n", []), (section + '- reference: "t_c#1"\n', ["t_c#1"]), (section, [""]),
                          ((section + '- reference: "t_c#1"\n').replace("\n", "\r\n"), ["t_c#1"]), (section + '- reference: "x"\n', [""])):
            self.assertEqual(ra.confirmed_references(body), ids, body)

    def test_the_checking_card_can_be_dispatched_and_shows_no_review(self):
        with self.world():
            check = self.pending()
            with contextlib.closing(_db()) as conn:
                row = conn.execute("SELECT status, assignee, skills, workspace_kind, branch_name, body FROM tasks WHERE id = ?",
                                   (check,)).fetchone()
            self.assertEqual((row[0], row[1], json.loads(row[2] or "[]"), row[3], row[4]), ("ready", "factonio", [], "scratch", None))
            for private in (*self.lanes.values(), self.newest, ADVICE["issue"], "advisor", "/holdout"):
                self.assertNotIn(private, row[5])
            self.assertEqual(self.pending(), check)
            [logged] = _rows(ra.CHECK_DECISION)
            self.assertEqual((logged["card_id"], logged["evidence"]["head_sha"]), (check, self.head))
            self.assertNotIn(ZIP["observed"], json.dumps(logged))

    def test_a_retry_failure_behind_a_storage_fault_needs_the_faulty_artifact(self):
        for source, outcome in ((FAULTY, "reproduced"), (CONFORMING, "not_reproduced")):
            files = {"publish.py": source, "storage.py": STORAGE, ".factonio/verify.md": HARNESS_DOC}
            with self.subTest(outcome=outcome), self.world(RETRY, files):
                card = self.pending()
                result = self.checker(card).check_retry("Before", "After")
                self.assertEqual((result["outcome"], result["clean_checkout"]), (outcome, True), result)
                self.assertTrue(self.hand_over(card, result)["ok"])
                if outcome == "not_reproduced":
                    self.stops("not confirmed")
                    continue
                body = self.assessed()
                seen = body.split("#### Independently observed\n", 1)[1].split("\n#### ", 1)[0]
                for text in ("intent never saved: the retry sent push then create", "acknowledgement lost after the save: the retry sent push "
                             "then create", "Exit 1 and an empty send log", "The first call sent create"):
                    self.assertIn(text, seen)
                self.assertEqual((body.count(ra.CONFIRMED_HEADING), len(_rows("spawn_assessment"))), (1, 1))

    def test_an_untested_history_is_named_as_not_confirmed(self):
        with self.world(RETRY, {"publish.py": FAULTY, "storage.py": STORAGE, ".factonio/verify.md": HARNESS_DOC}):
            card = self.pending()
            self.assertTrue(self.hand_over(card, self.checker(card).check_retry("Before"))["ok"])
            body = self.assessed()
            seen, left = body.split("#### Independently observed\n", 1)[1].split("#### Reported but not independently confirmed\n")
            self.assertEqual(("acknowledgement lost" in seen, "acknowledgement lost" in left), (False, True))
            self.assertIn(json.dumps(RETRY["input"]), body)  # both reported histories reach the one assessor

    def test_concurrent_requests_share_one_check_and_one_assessment(self):
        def race() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            threads = [threading.Thread(target=lambda: out.append(self.submit())) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            return out
        with self.world():
            [check] = {o["validation_task_id"] for o in race()}
            self.assertTrue(self.hand_over(check, self.checker(check).check_zip())["ok"])
            self.assertEqual(len({o["retry_limit"]["assessment_task_id"] for o in race()}), 1)
            self.assertEqual((len(_rows(ra.CHECK_DECISION)), len(_rows("spawn_assessment"))), (1, 1))

    def test_an_interrupted_request_is_finished_not_repeated(self):
        from factonio.orchestrator import retry_acceptance as shell

        with self.world():
            with mock.patch.object(shell, "log_decision_once", side_effect=OSError("disk")):
                self.assertIn("repeat the request", self.submit()["error"])
            cards = set(_bodies())
            check = self.pending()
            self.assertEqual((set(_bodies()), len(_rows(ra.CHECK_DECISION))), (cards, 1))
            self.assertTrue(self.hand_over(check, self.checker(check).check_zip())["ok"])
            with mock.patch("factonio.orchestrator.retry_limit.record_transition"), \
                    mock.patch.object(shell, "log_decision_once", side_effect=OSError("disk")):
                self.assertIn("repeat the request", self.submit()["error"])
            card = self.submit()["retry_limit"]["assessment_task_id"]
            self.assertEqual((set(_bodies()), len(_rows("spawn_assessment"))), (cards | {card}, 1))

    def unrecorded(self) -> str:
        """The one checking Card of a request whose Trail write failed after that Card was committed."""
        from factonio.orchestrator import retry_acceptance as shell

        before = set(_bodies())
        with mock.patch.object(shell, "log_decision_once", side_effect=OSError("disk")):
            self.assertIn("repeat the request", self.submit()["error"])
        [check] = set(_bodies()) - before
        self.assertEqual(_rows(ra.CHECK_DECISION), [])
        return check

    def test_a_check_that_finished_unrecorded_is_recorded_before_its_result_counts(self):
        from factonio.orchestrator import retry_acceptance as shell

        for files, outcome in ((None, "reproduced"), ({"NOTICE.txt": "n\n"}, "not_reproduced"), (None, "inconclusive")):
            with self.subTest(outcome=outcome), self.world(files=files):
                check = self.unrecorded()
                self.assertTrue(self.hand_over(check, {**self.checker(check).check_zip(), "outcome": outcome})["ok"])
                with mock.patch.object(shell, "log_decision_once", side_effect=OSError("disk")):
                    self.stops("repeat the request")  # still unwritable: no assessment either
                cards, first = set(_bodies()), self.submit()
                [logged] = _rows(ra.CHECK_DECISION)
                report, issued = ra.parse_report(self.sent), shell._read_record(WS, check, ra.ISSUED)
                self.assertEqual((logged["card_id"], logged["evidence"]["idempotency_key"], logged["evidence"]["binding_sha256"]),
                                 (check, ra.check_key(WS, "u1", report), ra.digest(issued["binding"])))
                assessments = [r["card_id"] for r in _rows("spawn_assessment")]
                self.assertEqual(set(_bodies()) - cards, set(assessments))
                if outcome == "reproduced":
                    self.assertEqual(assessments, [first["retry_limit"]["assessment_task_id"]])
                    order = [r["decision"] for r in shell.query_decisions_in_append_order(
                        (ra.CHECK_DECISION, "spawn_assessment"), workstream=WS)]
                    self.assertEqual(order, [ra.CHECK_DECISION, "spawn_assessment"])
                else:
                    self.assertEqual((assessments, "not confirmed" in first["error"]), ([], True), first)
                after = self.everything()
                self.assertEqual((self.submit(), self.everything()), (first, after))

    def test_an_unrecorded_check_that_is_not_proven_stays_unrecorded(self):
        with self.world():
            check = self.unrecorded()
            result = self.checker(check).check_zip()
            body = _bodies()[check]
            self.edit("UPDATE tasks SET body = ? WHERE id = ?", body + "\nmore", check)
            self.stops("not provably the one Factonio issued")
            self.edit("UPDATE tasks SET body = ? WHERE id = ?", body, check)
            self.assertTrue(self.hand_over(check, result)["ok"])
            self.edit("UPDATE task_runs SET metadata = replace(metadata, 'The archive lists', 'Edited') WHERE task_id = ?", check)
            self.stops("without a checked result")
            self.edit("UPDATE task_runs SET metadata = replace(metadata, 'Edited', 'The archive lists') WHERE task_id = ?", check)
            _complete(self.lanes["code2"], {"verdict": "pass", "findings": [], "head_sha": self.head, "prior_findings": self.fixed})
            self.stops("changed since")

    def raced(self, target: str, change: Any, *, after: bool = True) -> dict[str, Any]:
        """One submission with ``change`` committed around the first matching call of ``target``: it is refused, and right
        after it, before any other request, no Card or spawn row exists that was not there before."""
        module, name = target.rsplit(".", 1)
        real, fired = getattr(importlib.import_module(module), name), list[bool]()

        def around(*args: Any, **kwargs: Any) -> Any:
            out = real(*args, **kwargs) if after else None
            if not fired and (name != GATE.rsplit(".", 1)[1] or kwargs.get("card") is not None):  # the creation, no preflight
                fired.append(True)
                change()
            return out if after else real(*args, **kwargs)
        before = set(_bodies()), len(_rows(ra.CHECK_DECISION)), len(_rows("spawn_assessment"))
        with mock.patch(target, around):
            out = self.submit()
        self.assertEqual((set(_bodies()), len(_rows(ra.CHECK_DECISION)), len(_rows("spawn_assessment"))), before, out)
        self.assertEqual((fired, out["ok"], {"validation_task_id", "retry_limit"} & out.keys()), ([True], False, set()), out)
        return out

    def rerun(self) -> None:
        """The second Code Check passes again, with the same Verdict, in a newer run."""
        _complete(self.lanes["code2"], {"verdict": "pass", "findings": [], "head_sha": self.head, "prior_findings": self.fixed})

    def undo_rerun(self) -> None:
        self.edit("DELETE FROM task_runs WHERE id = (SELECT MAX(id) FROM task_runs WHERE task_id = ?)", self.lanes["code2"])

    def test_a_review_that_changes_before_the_check_commits_starts_none(self):
        shell = "factonio.orchestrator.retry_acceptance."
        for target, after in ((shell + "_check_state", True), (shell + "store_contract", True), (GATE, True), (shell + "create_workstream_task", False)):
            with self.subTest(target=target), self.world():
                self.raced(target, self.rerun, after=after)
                check = self.pending()  # the rolled-back key is free, and the report now rests on the newer run
                self.assertEqual((self.pending(), len(_rows(ra.CHECK_DECISION))), (check, 1))
                self.assertTrue(self.hand_over(check, self.checker(check).check_zip())["ok"])
                first = self.submit()
                self.assertEqual((self.submit(), len(_rows("spawn_assessment"))), (first, 1))

    def test_a_review_or_check_that_changes_before_the_assessment_commits_starts_none(self):
        shell, create = "factonio.orchestrator.retry_acceptance.", "factonio.orchestrator.retry_limit.create_workstream_task"
        for target, after in ((shell + "_check_state", True), (shell + "log_decision_once", True), (GATE, True), (create, False)):
            with self.subTest(target=target), self.world():
                check = self.confirmed()
                self.raced(target, self.rerun, after=after)
                self.stops("changed since")
                self.undo_rerun()
                self.raced(target, partial(_complete, check, {"outcome": "inconclusive"}), after=after)
                self.stops("without a checked result")
                self.edit("DELETE FROM task_runs WHERE id = (SELECT MAX(id) FROM task_runs WHERE task_id = ?)", check)
                unit, first = self.unit(), self.submit()
                self.assertEqual((self.submit(), self.unit(), len(_rows("spawn_assessment"))), (first, unit, 1))

    def test_what_else_a_report_rests_on_is_checked_at_both_commits(self):
        def ends_the_build() -> None:
            _complete(self.newest, {"repo": REPO, "pr_number": 7, "head_sha": self.head, "published_pr": f"https://github.com/{REPO}/pull/7"})
        changes = {"budget": lambda: _set_repo_field("acme-svc", max_retries=2), "still spent": lambda: _set_repo_field("acme-svc", max_retries=0),
                   "contract": lambda: self.acceptance.write_text("other"), "Build run": ends_the_build}
        for name, change in changes.items():
            for create in ("retry_acceptance", "retry_limit"):
                with self.subTest(name=name, create=create), self.world():
                    if create == "retry_limit":
                        self.confirmed()
                    self.raced(f"factonio.orchestrator.{create}.create_workstream_task", change, after=False)

    def test_nothing_is_recorded_between_the_last_check_and_the_commit(self):
        from factonio import trail
        from factonio.orchestrator import retry_acceptance as shell

        with self.world():
            real, refused = shell._require_own_assessment, list[str]()

            def last(*args: Any) -> None:
                real(*args)
                with contextlib.closing(_db()) as board:
                    board.execute("PRAGMA busy_timeout = 50")
                    with self.assertRaisesRegex(Exception, "locked"):
                        board.execute("UPDATE tasks SET status = status")
                with self.assertRaisesRegex(Exception, "locked"), trail.best_effort(0.1):
                    trail.log_decision("note", workstream=WS, why="late")
                refused.append("both")
            with mock.patch.object(shell, "_require_own_assessment", last):
                self.pending()
            self.assertEqual(refused, ["both"])
            trail.log_decision("note", workstream=WS, why="later")  # and released with the commit

    def test_archived_cards_are_restored_never_replaced(self):
        with self.world():
            check = self.pending()
            self.edit("UPDATE tasks SET status = 'archived' WHERE id = ?", check)
            self.stops("restore it to Ready")
            self.edit("UPDATE tasks SET status = 'ready' WHERE id = ?", check)
            self.assertTrue(self.hand_over(check, self.checker(check).check_zip())["ok"])
            card = self.submit()["retry_limit"]["assessment_task_id"]
            self.edit("UPDATE tasks SET status = 'archived' WHERE id IN (?, ?)", check, card)
            self.stops("restore it to Ready")
            self.edit("DELETE FROM tasks WHERE id = ?", check)
            self.stops("missing or not the only one")

    def test_another_report_never_joins_an_assessment_it_is_not_in(self):
        with self.world():
            self.confirmed()
            card = self.submit()["retry_limit"]["assessment_task_id"]
            self.stops("without this confirmed failure", observed="The archive is empty")
            self.edit("UPDATE tasks SET body = replace(body, ?, ?) WHERE id = ?", ZIP["observed"], "Edited", card)
            self.stops("without this confirmed failure")

    def test_the_request_never_falls_through_to_a_build(self):
        with self.world():
            before = self.everything()
            extras: list[dict[str, Any]] = [{"idempotency_key": "k"}, {"retry_finding_ids": [f"{self.lanes['code']}#1"]}, {"base_branch": "main"},
                                            {"parents": []}, {"seed_branch": "x"}, {"allow_closed_workstream": False}, {"command": "SECRET"}]
            for extra in extras:
                out = self.ask(acceptance_failure=self.sent, **extra)
                self.assertEqual((out["ok"], "takes only" in out["error"], "SECRET" in out["error"]), (False, True, False), out)
            handler = self.tools["factonio_spawn_build"]["handler"]
            for value in (None, {}, "x"):
                out = json.loads(handler({"repo": REPO, "workstream": WS, "title": "t", "body": "b", "unit": "u1", "acceptance_failure": value}))
                self.assertIn("acceptance_failure", out["error"])
            self.assertEqual(self.everything(), before)
        schema = self.tools["factonio_spawn_build"]["schema"]["parameters"]["properties"]["acceptance_failure"]
        self.assertEqual((schema["additionalProperties"], tuple(schema["required"])), (False, ra.AcceptanceReport._fields))

    def test_a_retry_that_is_left_or_a_paused_workstream_refuses(self):
        with self.world(limit=3):
            self.stops("while a Retry is left")
        with self.world(), mock.patch("factonio.orchestrator.retry_acceptance.preflight_card_creation", side_effect=ValueError("paused")):
            self.stops("paused")

    def test_the_implicit_unit_is_supported(self):
        with self.world(unit=None):
            self.confirmed()
            body = self.assessed()
            self.assertIn('- reviewed Unit: "the implicit Unit"', body)


if __name__ == "__main__":
    unittest.main()
