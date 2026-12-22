"""`early_assessment` regressions of what one owner approval still authorizes after a record of it changes (Unit 4,
`d_3f5cfb4575f2`): its charged Build, approved result, terms, governing proof and allowance, over persisted boards
through the public interfaces only. `tests.test_verify_reports` loads them beside `tests.retry_authorization_cases`.

The module runs unchanged on the failed candidate ``f0a91688`` as the red control: it uses only fixtures and
interfaces that revision ships.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import sys
import unittest
from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import recurrence as rec  # noqa: E402
from tests import test_retry_limit as trl  # noqa: E402
from tests.retry_authorization_cases import CHOICES, WS, _Case, _changed, _early, _rejected  # noqa: E402
from tests.retry_repeat_evidence_cases import (  # noqa: E402
    LANES, _effects, _metadata, _owner_step, _record_sql, _summary, _update,
)
from tests.test_findings_ledger import REPO, SHA1, SHA2, SHA3, _register, _seed, card, run  # noqa: E402
from tests.test_orchestrator_unit_guards import _call_tool, _tools  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    DIAGNOSIS, REOPENED, _cards, _complete, _db, _full_fix, _rows, _run_cli, _spawn, amendment_card, item, prior_header,
    repeat_board, target_stamp,
)

OTHER_REPAIR = [item("t_v1#1", fix="ANOTHER REPAIR")]
DIRECTION = "Escape every joined path through the one shared helper."


@contextlib.contextmanager
def _run_as(card_id: str, **cols: Any) -> Iterator[None]:
    """The newest run of ``card_id`` with other stored columns, then restored."""
    with contextlib.closing(_db()) as conn, conn:
        row = dict(conn.execute("SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1", (card_id,)).fetchone())

    def put(values: dict[str, Any]) -> None:
        with contextlib.closing(_db()) as conn, conn:
            for col, value in values.items():
                conn.execute(f"UPDATE task_runs SET {col} = ? WHERE id = ?", (value, row["id"]))
    put(cols)
    try:
        yield
    finally:
        put({col: row[col] for col in cols})


@contextlib.contextmanager
def _body(card_id: str, edit: Callable[[str], str]) -> Iterator[None]:
    original = str(_cards()[card_id]["body"])
    changed = edit(original)
    assert changed != original
    _update(card_id, body=changed)
    try:
        yield
    finally:
        _update(card_id, body=original)


@contextlib.contextmanager
def _decision_row(edit: Callable[[dict[str, Any]], Any]) -> Iterator[None]:
    """The one stored owner decision with ``edit`` applied to its columns (``evidence`` decoded), then restored."""
    [row] = [dict(zip(("card_id", "actor", "why", "evidence_json"), r, strict=True)) for r in _record_sql("SELECT card_id, actor, why, evidence_json FROM decisions "
                                         "WHERE decision = 'retry_limit_decision'")]

    def put(values: dict[str, Any]) -> None:
        _record_sql("UPDATE decisions SET card_id = ?, actor = ?, why = ?, evidence_json = ? "
                    "WHERE decision = 'retry_limit_decision'", *(values[k] for k in ("card_id", "actor", "why", "evidence_json")))
    new = {**row, "evidence": json.loads(row["evidence_json"])}
    edit(new)
    put({**new, "evidence_json": json.dumps(new["evidence"])})
    try:
        yield
    finally:
        put(row)


def _post(aid: str, choice: str = "complete_fix", **changed: Any) -> int:
    from tests.test_v2_retry_limit import SLUG, _Api, _run_id

    api = _Api()
    api.unit()  # the owner confirms what the dashboard served
    return int(api.post({"repo": SLUG, "workstream": WS, "unit": "u1", "assessment_card_id": aid,
                         "expected_run_id": _run_id(aid), "choice": choice, "confirmed": True, **changed}).status_code)


def _directed(*, mode: str = "quick", cap: int = 9) -> str:
    """A repeat answered ``different_approach`` with a typed reason in ``mode``. The decision id."""
    trl._mode(mode)
    repeat_board(REOPENED)
    aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
    _complete(aid, {"outcome": "different_approach", "why": "w", "recommendation": "Use a buffer", **DIAGNOSIS})
    code, out = _run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", aid,
                         "--choice", "different_approach", "--why", DIRECTION, "--confirm", "--json")
    assert code == 0, out
    return str(json.loads(out)["decision_id"])


class _Transitions(_Case):
    def frozen(self, aid: str, want: int, **facts: Any) -> None:
        """No choice is served, the owner's answer is refused with ``want`` and neither it nor a Build request writes."""
        before, served = _effects(), _owner_step()
        status = _post(aid)
        out, after = _spawn(_tools()), _effects()
        _summary(**facts, served=served, status=status, ok=out.get("ok"), before=before, after=after)
        self.assertEqual((served[2], status, out.get("ok"), after), ([], want, False, before), out)

    def answered_once(self, aid: str, **facts: Any) -> None:
        """The same assessment is offered, answered once and grants one Build."""
        self.assertEqual(_owner_step(), ("owner_decision", aid, CHOICES))
        status, effects = _post(aid), _effects()
        _summary(**facts, phase="restored_answer", assessment=aid, status=status, **effects)
        self.assertEqual((status, effects["decisions"], effects["spawn_build"]), (201, 1, 0))
        self.step(builds=1, decisions=1, ok=True, phase="restored_build", **facts)


class TestEarlyAssessmentChargedOnce(_Transitions):
    """One `complete_fix` is one Build, whatever is left of the record that charged it."""

    def test_early_assessment_a_damaged_charge_never_funds_a_second_build(self):
        line = "- Retry decision: `{}`\n"
        damage = {"line deleted": "", "line doubled": line * 2, "another decision": line.replace("{}", "d_ffffffffffff")}
        for lane, (name, text) in itertools.product(LANES, damage.items()):
            facts = {"lane": lane, "charge": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                _early(lane, answer="complete_fix")
                build = self.step(builds=1, decisions=1, ok=True, phase="granted", **facts)["task_id"]
                stamp = line.format(_rows("retry_limit_decision")[0]["id"])
                self.assertIn(stamp, _cards()[build]["body"])
                _rejected(build, "t_v3", lane=lane)
                new = text.replace("{}", str(_rows("retry_limit_decision")[0]["id"]))
                with _body(build, lambda b, _old=stamp, _new=new: b.replace(_old, _new, 1)):
                    self.step(builds=1, decisions=1, phase="charge_damaged", **facts)
                out = self.step(builds=1, decisions=1, assessments=2, phase="charge_restored", **facts)
                self.assertEqual(out["retry_limit"]["trigger"], "retry_limit")

    def test_early_assessment_a_spent_repair_still_shows_the_result_it_was_granted_for(self):
        from tests.test_v2_retry_limit import _Api

        for lane in LANES:
            with self.subTest(lane=lane), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early(lane, answer="complete_fix")
                self.step(builds=1, decisions=1, ok=True, phase="granted", lane=lane)
                before = _Api().unit()["retry_limit"]
                _complete(aid, {**json.loads(_metadata(aid)[-1]), "inventory": OTHER_REPAIR, "recommendation": "ANOTHER"})
                after = _Api().unit()["retry_limit"]
                shown = "ANOTHER" in json.dumps(after)
                _summary(case="spent_readback", lane=lane, replacement_shown=shown, same_step=after == before, **_effects())
                self.assertFalse(shown, after)
                self.assertEqual(after["assessment"]["inventory"], before["assessment"]["inventory"])
                self.assertNotEqual(before["assessment"]["inventory"], [])


class TestEarlyAssessmentApprovedTerms(_Transitions):
    """The answer keeps the run, result, effect and scope the owner was shown."""

    def test_early_assessment_a_tool_approval_records_only_the_result_that_was_approved(self):
        from factonio.entrypoints import agent_tools

        def rerun(aid: str) -> None:
            _complete(aid, {**json.loads(_metadata(aid)[-1]), "inventory": OTHER_REPAIR})

        def edited(aid: str) -> None:
            _metadata(aid, json.dumps({**json.loads(_metadata(aid)[-1]), "inventory": OTHER_REPAIR}))
        for name, change in {"unchanged": None, "inventory edited": edited, "replacement run": rerun}.items():
            with self.subTest(case=name), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=9)
                aid, tools = _early(), _tools()
                completed = _metadata(aid)[-1]
                stack.enter_context(mock.patch.object(agent_tools, "_PENDING_ESCALATIONS", {}))
                stack.enter_context(mock.patch.object(agent_tools, "_AUTHORIZED_ESCALATIONS", []))
                for attr in ("_approvals_off", "_yolo_active", "_interactive_human"):
                    stack.enter_context(mock.patch.object(agent_tools, attr, return_value=attr == "_interactive_human"))
                args = {"repo": REPO, "workstream": WS, "unit": "u1", "assessment_card_id": aid, "choice": "complete_fix",
                        "why": "owner says"}
                hook = agent_tools.make_pre_tool_call_hook(None)

                def approve(_hook: Any = hook, _args: Any = args) -> None:
                    prompt = _hook(tool_name="factonio_record_retry_decision", args=_args)
                    self.assertEqual(prompt["action"], "approve", prompt)
                    agent_tools.post_approval_response(pattern_key=f"plugin_rule:{prompt['rule_key']}", choice="once")
                approve()
                if change is not None:
                    change(aid)
                    out = _call_tool(tools, "factonio_record_retry_decision", **args)
                    _summary(case="approval_window", changed=name, recorded=out.get("ok"), **_effects())
                    self.assertIs(out["ok"], False, out)
                    self.assertEqual((_effects()["decisions"], _effects()["spawn_build"]), (0, 0))
                    if change is edited:  # no run completed with it, so a fresh prompt is refused too
                        self.assertEqual(hook(tool_name="factonio_record_retry_decision", args=args)["action"], "block")
                        _metadata(aid, completed)
                    approve()  # a fresh prompt over the completed result as it is now
                out = _call_tool(tools, "factonio_record_retry_decision", **args)
                self.assertIs(out["ok"], True, out)
                build = self.step(builds=1, decisions=1, ok=True, case="approval_window", changed=name)["task_id"]
                self.assertEqual("ANOTHER REPAIR" in _cards()[build]["body"], change is rerun)

    def test_early_assessment_an_incomplete_assessment_run_offers_records_and_spends_nothing(self):
        for lane, outcome in itertools.product(LANES, ("cancelled", "reclaimed", None)):
            facts = {"lane": lane, "assessment_run": outcome}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early(lane)
                with _run_as(aid, outcome=outcome):
                    self.frozen(aid, 422, phase="before_answer", **facts)
                self.answered_after(aid, **facts)
                with _run_as(aid, outcome=outcome):
                    self.step(builds=0, decisions=1, phase="after_answer", **facts)
                self.step(builds=1, decisions=1, ok=True, phase="after_answer_restored", **facts)

    def answered_after(self, aid: str, **facts: Any) -> None:
        status = _post(aid)
        _summary(**facts, phase="answered", assessment=aid, status=status, **_effects())
        self.assertEqual((status, _effects()["decisions"], _effects()["spawn_build"]), (201, 1, 0))

    def test_early_assessment_a_lost_ledger_never_empties_the_mandatory_inventory(self):
        from factonio.entrypoints.agent_tools_retry import assessment_handoff_directive

        unknown = {"outcome": "complete_fix", "why": "w", "recommendation": "r", "inventory": [item("t_unknown#1")], **DIAGNOSIS}
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _early()
            for name, edit in (("intact", None), ("lost", lambda b: b.split("## Findings Ledger", 1)[0])):
                with contextlib.ExitStack() as stack:
                    if edit is not None:
                        stack.enter_context(_body(aid, edit))
                    with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": aid}):
                        try:
                            blocked = assessment_handoff_directive({"metadata": unknown}) is not None
                        except ValueError:
                            blocked = True
                    _summary(case="mandatory_inventory", ledger=name, handoff_blocked=blocked)
                    self.assertTrue(blocked, name)
                    with _changed(aid, lambda _meta: unknown):
                        self.frozen(aid, 422 if edit is None else 503, case="mandatory_inventory", ledger=name)
            self.answered_once(aid, case="mandatory_inventory")

    def test_early_assessment_a_decision_never_loses_its_contract_or_moves_to_a_later_run(self):
        def stripped(row: dict[str, Any]) -> None:
            for pin in ("assessment_run_id", "result_sha256"):
                row["evidence"].pop(pin)

        def relabelled(row: dict[str, Any]) -> None:
            stripped(row)
            row["evidence"]["schema"] = 1

        def original(row: dict[str, Any]) -> None:
            row["evidence"] = {k: row["evidence"][k] for k in (
                "schema", "workstream", "unit", "assessment_card_id", "choice", "retries_used", "max_retries")} | {"schema": 1}
        edits = {"intact": lambda _row: None, "pins stripped": stripped, "relabelled": relabelled, "every term dropped": original}
        for lane, (name, edit) in itertools.product(LANES, edits.items()):
            facts = {"lane": lane, "record": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early(lane, answer="complete_fix")
                _complete(aid, {**json.loads(_metadata(aid)[-1]), "inventory": OTHER_REPAIR})
                with _decision_row(edit):
                    self.step(builds=0, decisions=1, phase="later_run", **facts)

    def test_early_assessment_every_stored_term_of_a_decision_must_agree(self):
        def term(key: str, value: Any) -> Callable[[dict[str, Any]], Any]:
            return lambda row: row["evidence"].update({key: value})
        edits: dict[str, Callable[[dict[str, Any]], Any]] = {
            "trigger": term("trigger", "retry_limit"), "another Card": lambda row: row.update(card_id="t_other"),
            "worker actor": lambda row: row.update(actor="worker"), "blank reason": lambda row: row.update(why="")}
        for lane, (name, edit) in itertools.product(LANES, edits.items()):
            facts = {"lane": lane, "contradiction": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                _early(lane, answer="complete_fix")
                with _decision_row(edit):
                    self.step(builds=0, decisions=1, phase="contradicted", **facts)
                self.step(builds=1, decisions=1, ok=True, phase="restored", **facts)

    def test_early_assessment_a_later_quick_mode_never_turns_an_assessed_answer_into_a_direction(self):
        for mode in ("feature", None):
            with self.subTest(mode=mode), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                if mode is not None:
                    trl._mode(mode)
                aid = _early()
                self.assertEqual(_post(aid, "different_approach"), 201)
                trl._mode("quick")
                out = self.step(builds=0, decisions=1, case="mode_changed", approved_in=mode)
                self.assertEqual(out["retry_limit"]["awaiting"], "amendment")
                self.assertEqual(_owner_step()[0], "amendment")
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            _directed()
            build = self.step(builds=1, decisions=1, ok=True, case="mode_changed", approved_in="quick")["task_id"]
            self.assertIn(f"Owner's direction: {DIRECTION}", _cards()[build]["body"])

    def test_early_assessment_a_foreign_decision_neither_grants_nor_takes_the_answer(self):
        from factonio import trail

        foreign = {"another Repository": ("other-unrelated", "u1"), "another Unit": ("acme-svc", "u2")}
        for name, (slug, unit) in foreign.items():
            with self.subTest(row=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early()
                trail.log_decision("retry_limit_decision", workstream=WS, repo_slug=slug, phase="build", card_id=aid, actor="cli",
                                   why="w", evidence={"schema": 1, "workstream": WS, "unit": unit, "assessment_card_id": aid,
                                                      "choice": "complete_fix"})
                self.step(builds=0, decisions=1, case="foreign_row", row=name)
                served = _owner_step()
                first, again = _post(aid), _post(aid)
                _summary(case="foreign_row", row=name, served=served, statuses=[first, again], **_effects())
                self.assertEqual((served, first, again), (("owner_decision", aid, CHOICES), 201, 409))
                self.step(builds=1, decisions=2, ok=True, case="foreign_row", row=name)


class TestEarlyAssessmentRecordedProof(_Transitions):
    """An episode rests on the very runs it was opened on, and on what governs its newest round now."""

    def test_early_assessment_a_changed_opening_run_freezes_the_answer_and_the_grant(self):
        def head(meta: dict[str, Any]) -> dict[str, Any]:
            return {**meta, "head_sha": SHA3}
        damage: dict[str, Callable[[], Any]] = {
            "Build head changed": lambda: _changed("t_b2", head), "rejection reclaimed": lambda: _run_as("t_v1", outcome="reclaimed"),
            "rejection emptied": lambda: _changed("t_v1", lambda _meta: {})}
        for lane, (name, damaged) in itertools.product(LANES, damage.items()):
            facts = {"lane": lane, "changed": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early(lane)
                with damaged():
                    self.frozen(aid, 503, phase="before_answer", **facts)
                self.assertEqual(_owner_step(), ("owner_decision", aid, CHOICES))
                self.assertEqual(_post(aid), 201)
                with damaged():
                    self.step(builds=0, decisions=1, phase="after_answer", **facts)
                self.step(builds=1, decisions=1, ok=True, phase="restored", **facts)

    def test_early_assessment_an_unreadable_newer_report_freezes_what_a_readable_one_does_not(self):
        for lane, readable in itertools.product(LANES, (True, False)):
            facts = {"lane": lane, "newer_report": "readable" if readable else "truncated"}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                _early(lane, answer="complete_fix")
                trl.supersede(lane, (7, 7), "related_prior", "rerun")
                if not readable:
                    with _run_as("t_v2", metadata="{"):
                        self.step(builds=0, decisions=1, phase="answered", **facts)
                self.step(builds=1, decisions=1, ok=True, phase="answered_readable", **facts)

    def test_early_assessment_a_shortened_evidence_list_hides_no_damage(self):
        for keep in (4, 1, 0):
            with self.subTest(kept=keep), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                _early(answer="complete_fix")

                def shorten(row: dict[str, Any], _keep: int = keep) -> None:
                    self.assertEqual(len(row["evidence"]["governing"]), 4)
                    row["evidence"]["governing"] = row["evidence"]["governing"][:_keep]
                with _changed("t_v1", lambda _meta: "{"), _decision_row(shorten):
                    self.step(builds=0, decisions=1, case="evidence_list", kept=keep)
                self.step(builds=1, decisions=1, ok=True, case="evidence_list", kept="restored")

    def test_early_assessment_the_newest_round_is_required_at_the_limit_without_any_repeat(self):
        independent = {"verdict": "reject", "findings": [dict(trl.UNRELATED)], "prior_findings": [trl.FIXED_F1]}
        for lane, damaged in itertools.product(LANES, ("t_b2", "t_v2")):
            facts = {"lane": lane, "damaged": damaged, "max_retries": 1, "repeat": False}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                repeat_board(independent, lane=lane)
                with _changed(damaged, lambda _meta: "{"):
                    self.step(builds=0, decisions=0, assessments=0, phase="before_assessment", **facts)
                limit = self.step(builds=0, decisions=0, phase="opened", **facts)["retry_limit"]
                aid = str(limit["assessment_task_id"])
                self.assertEqual(limit["trigger"], "retry_limit")
                _complete(aid, _full_fix(aid))  # an ordinary limit owes no diagnosis
                with _changed(damaged, lambda _meta: "{"):
                    self.frozen(aid, 503, phase="before_answer", **facts)
                self.assertEqual(_post(aid), 201)
                with _changed(damaged, lambda _meta: "{"):
                    self.step(builds=0, decisions=1, phase="after_answer", **facts)
                self.step(builds=1, decisions=1, ok=True, phase="restored", **facts)

    def test_early_assessment_equivalent_rejection_words_prove_the_same_repeat(self):
        for lane, verdict in itertools.product(LANES, ("reject", "fail", "block", "changes_requested")):
            with self.subTest(lane=lane, verdict=verdict), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board({**REOPENED, "verdict": verdict}, lane=lane)
                for vid in ("t_v1", "t_v2"):
                    _metadata(vid, json.dumps({**json.loads(_metadata(vid)[-1]), "verdict": verdict}))
                out = self.step(builds=0, decisions=0, lane=lane, verdict=verdict)
                self.assertEqual(out["retry_limit"]["trigger"], "repeated_defect")

    def test_early_assessment_an_unreadable_shared_source_refuses_every_link_at_once(self):
        """1, 32 and 128 reopened ids of one source, on an ordinary and a panel history: the same bounded work, and
        nothing is created or spent while that one source cannot be read."""
        work: dict[tuple[str, int], tuple[int, int]] = {}
        for shape, n in itertools.product(("ordinary", "panel"), (1, 32, 128)):
            facts = {"case": "shared_source", "history": shape, "ids": n}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                ids = [f"t_v1#{i}" for i in range(1, n + 1)]
                panel = [trl.PANEL.format("r2", v) if shape == "panel" else "" for v in ("openai", "anthropic")]
                stamp = prior_header(" ".join(f"`{i}`=code/blocking" for i in ids))
                repeat_board({**REOPENED, "prior_findings": [{**trl.OPEN_F1, "id": i} for i in ids]}, header=stamp + panel[0])
                _metadata("t_v1", json.dumps({**json.loads(_metadata("t_v1")[-1]), "findings": [dict(trl.F1) for _ in ids]}))
                if shape == "panel":
                    _seed([{**card("t_v2b", "code", 3, header=target_stamp(7, SHA2, 1) + stamp + panel[1]), "parents": ("t_b2",)}],
                          {"t_v2b": [run("pass", [], prior_findings=[{**trl.FIXED_F1, "id": i} for i in ids], head_sha=SHA2)]})

                def request(_facts: dict[str, Any] = facts, **more: Any) -> tuple[dict[str, Any], tuple[int, int]]:
                    with mock.patch.object(rec, "governing_members", wraps=rec.governing_members) as select, \
                            mock.patch.object(rec, "parse_json_object_or_none", wraps=rec.parse_json_object_or_none) as decode:
                        out = _spawn(_tools())
                    created = _rows("spawn_assessment")
                    _summary(**_facts, **more, ok=out.get("ok"), links=len(created[0]["evidence"]["repeats"]) if created else 0,
                             selections=select.call_count, decoded=decode.call_count, **_effects())
                    return out, (select.call_count, decode.call_count)
                with _changed("t_v1", lambda _meta: "{"):
                    out, _ = request(source="unreadable")
                    self.assertIs(out["ok"], False)
                    self.assertEqual([_effects()[k] for k in ("spawn_build", "spawn_assessment", "decisions")], [0, 0, 0])
                out, work[(shape, n)] = request(source="readable")
                self.assertEqual(out["retry_limit"]["trigger"], "repeated_defect")
                self.assertEqual(len(_rows("spawn_assessment")[0]["evidence"]["repeats"]), n)
        for shape in ("ordinary", "panel"):
            self.assertEqual({work[(shape, n)] for n in (32, 128)}, {work[(shape, 1)]}, shape)

    def test_early_assessment_no_section_repeats_a_name_another_report_restricts(self):
        name = "SYNTHETIC_CASE.md"
        for source in ("t_b1", "t_v1", "t_b2"):
            with self.subTest(restricted_by=source), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                correction = {"finding_ids": ["t_v1#1"], "scope": f"covered {name}", "proof": f"reran {name}"}
                repeat_board({**REOPENED, "prior_findings": [{**trl.OPEN_F1, "evidence": f"{name} still fails"}]},
                             corrections=[correction])
                _metadata(source, json.dumps({**json.loads(_metadata(source)[-1]), "notes": f"holdout/u1/{name}"}))
                aid = self.step(builds=0, decisions=0, case="restricted_name", by=source)["retry_limit"]["assessment_task_id"]
                shown = name.lower() in _cards()[aid]["body"].lower()
                _summary(case="restricted_name", by=source, shown=shown)
                self.assertFalse(shown)


class TestEarlyAssessmentAllowances(_Transitions):
    """A fresh allowance counts its own Builds, and a further directed Build needs a real new rejection."""

    def test_early_assessment_both_fresh_allowances_count_their_own_builds_beside_the_lifetime(self):
        from factonio.repos import update_repo

        for allowance in ("completed amendment", "quick direction"):
            facts = {"case": "fresh_allowance", "allowance": allowance, "cap": 1}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                if allowance == "quick direction":
                    decision = _directed()
                else:
                    decision = _directed(mode="feature")
                    _seed([amendment_card(decision, "approach", status="done")], {"t_am": [run()]})
                update_repo(REPO, max_retries=1)
                build = self.step(builds=1, decisions=1, ok=True, phase="first_build", **facts)["task_id"]
                body = _cards()[build]["body"]
                counted = (f"this is Build 1 under decision {decision}: 0 of 1 Retries used, 1 remaining "
                           "(Retry 2 over the Unit's lifetime).")
                _summary(**facts, phase="first_build_ledger", stamped=f"- Retry decision: `{decision}`" in body,
                         active=[0, 1], remaining=1, lifetime=2, shown=counted in body)
                self.assertIn(f"- Retry decision: `{decision}`", body)
                self.assertIn(counted, body)
                self.assertNotIn("Retry 2 of max_retries 1", body)
                _rejected(build, "t_v3", prior_header(), findings=[], prior_findings=[trl.OPEN_F1])
                limit = self.step(builds=1, decisions=1, assessments=2, phase="next_repeat", **facts)["retry_limit"]
                self.assertEqual((limit["trigger"], limit["retries_used"], limit["max_retries"]), ("repeated_defect", 0, 1))

    def test_early_assessment_only_a_real_new_rejection_funds_the_next_directed_build(self):
        def verify(build: str, **how: Any) -> None:
            verdict, head, outcome = how.get("verdict", "reject"), how.get("head", SHA3), how.get("outcome", "completed")
            _complete(build, {"pr_number": 7, "repo": REPO, "head_sha": SHA3})
            status = how.get("status", "done")
            runs = [] if status == "running" else [{**run(verdict, [dict(trl.UNRELATED)] if verdict == "reject" else [],
                                                              prior_findings=[], head_sha=head), "outcome": outcome}]
            _seed([{**card("t_v3", "code", 0, status=status, header=target_stamp(7, head, 2) + prior_header(linkable=None)),
                    "created_at": 4_000_000_000, "parents": how.get("parents", (build,))}], {"t_v3": runs})
            if how.get("archived_build"):
                _update(build, status="archived")
            if how.get("build_outcome"):
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("UPDATE task_runs SET outcome = ? WHERE task_id = ?", (how["build_outcome"], build))
        cases: dict[str, tuple[dict[str, Any], bool]] = {
            "matching rejection": ({}, True), "completed Build archived": ({"archived_build": True}, True),
            "interrupted Build archived": ({"archived_build": True, "build_outcome": "reclaimed"}, False),
            "reclaimed and archived": ({"outcome": "reclaimed", "status": "archived"}, False),
            "stale revision": ({"head": SHA1}, False), "no Build parent": ({"parents": ()}, False),
            "passing": ({"verdict": "pass"}, False), "unfinished": ({"status": "running"}, False)}
        for name, (how, funds) in cases.items():
            facts = {"case": "directed_next", "verify": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                _directed()
                verify(self.step(builds=1, decisions=1, ok=True, phase="first", **facts)["task_id"], **how)
                self.step(builds=2 if funds else 1, decisions=1, ok=funds, phase="next", **facts)


def _cases() -> tuple[type, ...]:
    return (TestEarlyAssessmentChargedOnce, TestEarlyAssessmentApprovedTerms, TestEarlyAssessmentRecordedProof,
            TestEarlyAssessmentAllowances)


if __name__ == "__main__":
    unittest.main()
