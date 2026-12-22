"""`early_assessment` regressions of the one Retry authority (Unit 4, `d_3f5cfb4575f2`): exact terms, spend, holds,
provenance and served choices over persisted boards, through the public interfaces only. `tests.test_verify_reports`
loads them beside `tests.retry_repeat_evidence_cases`, and each case writes one safe fixture summary line per step.

The module runs unchanged on the failed candidate ``5aa875aa`` as the red control: it uses only fixtures and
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
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import recurrence as rec  # noqa: E402
from tests import test_retry_limit as trl  # noqa: E402
from tests.retry_repeat_evidence_cases import (  # noqa: E402
    GHE, GOVERNING, LANES, MODES, _bound, _effects, _metadata, _owner_step, _record_sql, _restore, _summary, _update, _via,
)
from tests.test_findings_ledger import REPO, SHA1, SHA2, SHA3, _register, _seed, card, run  # noqa: E402
from tests.test_orchestrator_unit_guards import _tools  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    DIAGNOSIS, LINKED, REOPENED, SCOPE, _cards, _complete, _db, _full_fix, _rows, _spawn, amendment_card, item,
    prior_header, repeat_board, repeat_round, supersede, target_stamp,
)

WS = trl.WS
CHOICES = sorted(("complete_fix", "different_approach", "spec_conflict", "verification_problem"))


def _decide(aid: str, choice: str) -> tuple[int, str]:
    """The owner CLI on this isolated board."""
    return trl.TestOwnerDecision()._decide(aid, choice, "--confirm")


def _early(lane: str = "code", prs: Any = (7, 7), *, answer: Optional[str] = None, second: Any = REOPENED) -> str:
    """The done assessment of a repeat (``second``: how round 2 links it) with budget left, answered with ``answer`` when
    given. Its Card id."""
    repeat_board(second, lane=lane, prs=prs)
    aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
    _complete(aid, {**_full_fix(aid), **DIAGNOSIS})
    if answer is not None:
        code, out = _decide(aid, answer)
        assert code == 0, out
    return aid


def _rejected(build: str, name: str, header: str = "", *, lane: str = "code", head: str = SHA3,
              **meta: Any) -> None:
    """Complete ``build`` on PR #7 at ``head`` and reject it with an independent Verify Card ``name``."""
    _complete(build, {"pr_number": 7, "repo": REPO, "head_sha": head})
    report = meta or {"findings": [dict(trl.UNRELATED)], "prior_findings": []}
    _seed([{**card(name, lane, 0, header=target_stamp(7, head, 2) + (_bound(header) or prior_header(linkable=None))),
            "created_at": 4_000_000_000, "parents": (build,)}],
          {name: [run(verdict="reject", head_sha=head, **report)]})


@contextlib.contextmanager
def _changed(card_id: str, edit: Callable[[dict[str, Any]], Any]) -> Iterator[None]:
    """The newest run of ``card_id`` with edited metadata (a string is stored as it is), then restored."""
    original = _metadata(card_id)
    new = edit(json.loads(original[-1]))
    _restore(card_id, [*original[:-1], new if isinstance(new, str) else json.dumps(new)])
    try:
        yield
    finally:
        _restore(card_id, original)


def rec_inventory(result: dict[str, Any], why: str) -> str:
    """The ``## Fix Inventory`` section a Build granted for ``result`` carries."""
    from factonio.verification.retry_assessment import render_fix_inventory

    return render_fix_inventory(result["inventory"], why).strip()


def _without(field: str) -> Callable[[dict[str, Any]], Any]:
    return lambda meta: {k: v for k, v in meta.items() if k != field}


RESULT_DAMAGE: dict[str, Callable[[dict[str, Any]], Any]] = {
    "diagnosis": _without("diagnosis"), "recurrence": _without("recurrence"), "disproof": _without("disproof"),
    "truncated": lambda _meta: "{"}


class _Case(unittest.TestCase):
    def step(self, *, builds: int, decisions: int, assessments: int = 1, ok: bool = False, **facts: Any
             ) -> dict[str, Any]:
        """One Build request: its summary line and the exact persisted effects after it."""
        out, effects = _spawn(_tools()), _effects()
        limit = out.get("retry_limit") or {}
        _summary(**facts, ok=out.get("ok"), trigger=limit.get("trigger"), awaiting=limit.get("awaiting"),
                 assessment=limit.get("assessment_task_id"), used=[limit.get("retries_used"), limit.get("max_retries")],
                 **effects)
        self.assertIs(out.get("ok"), ok, out)
        self.assertEqual((effects["spawn_build"], effects["decisions"], effects["spawn_assessment"]),
                         (builds, decisions, assessments), out)
        return out

    def governing_damage_after_the_answer(self, second: Any) -> None:
        """Each governing run damaged between the answer and its Build, then restored; ``second``: the link type."""
        for lane, prs, damaged in itertools.product(LANES, MODES, GOVERNING):
            facts = {"lane": lane, "via": _via(second), "local": prs[0] is None, "damaged": damaged}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                _early(lane, prs, answer="complete_fix", second=second)
                self.assertEqual({r["via"] for r in _rows("spawn_assessment")[0]["evidence"]["repeats"]},
                                 {"related_prior" if second is LINKED else "reported_open"})
                with _changed(damaged, lambda _meta: "{"):
                    self.step(builds=0, decisions=1, phase="answered_damaged", **facts)
                    self.assertEqual(_owner_step()[2], [])
                self.step(builds=1, decisions=1, ok=True, phase="answered_restored", **facts)


class TestEarlyAssessmentExactGrant(_Case):
    """An answer grants exactly the run and result it approved, once, and only while that proof can be read."""

    def test_early_assessment_governing_damage_after_the_answer_spends_nothing_until_restored(self):
        self.governing_damage_after_the_answer(REOPENED)

    def test_early_assessment_a_spent_repair_is_never_refunded_by_a_damaged_result(self):
        for lane, (name, edit) in itertools.product(LANES, RESULT_DAMAGE.items()):
            facts = {"lane": lane, "damaged": name, "max_retries": 9}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early(lane, answer="complete_fix")
                build = self.step(builds=1, decisions=1, ok=True, phase="granted", **facts)["task_id"]
                _rejected(build, "t_v3", lane=lane)
                with _changed(aid, edit):
                    self.step(builds=1, decisions=1, phase="spent_damaged", **facts)
                out = self.step(builds=1, decisions=1, assessments=2, phase="spent_restored", **facts)
                self.assertEqual((out["retry_limit"]["trigger"], out["retry_limit"]["awaiting"]),
                                 ("retry_limit", "assessment"))

    def test_early_assessment_an_answer_never_transfers_to_another_result(self):
        other = [item("t_v1#1", fix="ANOTHER REPAIR")]
        for lane, how in itertools.product(LANES, ("same run, inventory only", "another valid run")):
            facts = {"lane": lane, "replaced": how}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early(lane, answer="complete_fix")
                result = json.loads(_metadata(aid)[-1])
                if how.startswith("same run"):
                    with _changed(aid, lambda meta: {**meta, "inventory": other}):
                        self.step(builds=0, decisions=1, phase="replaced", **facts)
                else:
                    _complete(aid, {**result, "inventory": other})
                    self.step(builds=0, decisions=1, phase="replaced", **facts)
                    self.assertEqual(_owner_step()[2], [])
                    with contextlib.closing(_db()) as conn, conn:
                        conn.execute("DELETE FROM task_runs WHERE id = (SELECT max(id) FROM task_runs WHERE task_id = ?)",
                                     (aid,))
                    self.step(builds=0, decisions=1, phase="newer_run_lost", **facts)  # its completion is still recorded
                    newest = "(SELECT id FROM decisions WHERE decision = 'complete_assessment' ORDER BY rowid DESC LIMIT 1)"
                    gone = _record_sql(f"SELECT rowid, * FROM decisions WHERE id = {newest}")[0]
                    _record_sql("DELETE FROM decisions WHERE id = ?", gone[1])
                    self.step(builds=0, decisions=1, phase="newer_run_and_record_lost", **facts)  # its claim still says so
                    _record_sql("DELETE FROM decision_idempotency WHERE decision_id = ?", gone[1])  # it never completed
                build = self.step(builds=1, decisions=1, ok=True, phase="restored", **facts)["task_id"]
                body, [decision] = _cards()[build]["body"], _rows("retry_limit_decision")
                approved = rec_inventory(result, decision["why"])
                stamped, original = f"- Retry decision: `{decision['id']}`" in body, approved in body
                _summary(phase="granted_build", stamped_with_the_answer=stamped, approved_inventory=original,
                         replacement_inventory="ANOTHER REPAIR" in body, **facts)
                self.assertEqual((stamped, original, "ANOTHER REPAIR" in body), (True, True, False))

    def test_early_assessment_an_owners_wait_reports_the_trigger_that_opened_its_episode(self):
        for cap, (choice, awaiting) in itertools.product((9, 1), (
                ("verification_problem", "none"), ("different_approach", "amendment"), ("spec_conflict", "amendment"))):
            facts = {"choice": choice, "max_retries": cap}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=cap)
                _early(answer=choice)
                limit = self.step(builds=0, decisions=1, phase="owner_wait", **facts)["retry_limit"]
                self.assertEqual((limit["trigger"], limit["awaiting"]),
                                 ("repeated_defect" if cap == 9 else "retry_limit", awaiting))

    def test_early_assessment_a_fresh_budget_counts_its_own_builds_not_the_units_lifetime(self):
        from factonio.repos import update_repo

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            _early(answer="different_approach")
            decision = str(_rows("retry_limit_decision")[0]["id"])
            _seed([amendment_card(decision, "approach", status="done")], {"t_am": [run()]})
            update_repo(REPO, max_retries=1)
            build = self.step(builds=1, decisions=1, ok=True, phase="first_fresh_build")["task_id"]
            _rejected(build, "t_v3", prior_header(), findings=[], prior_findings=[trl.OPEN_F1])
            limit = self.step(builds=1, decisions=1, assessments=2, phase="fresh_repeat")["retry_limit"]
            self.assertEqual((limit["trigger"], limit["retries_used"], limit["max_retries"]), ("repeated_defect", 0, 1))
            self.assertIn("- Retry assessment: retries 0 of 1", _cards()[limit["assessment_task_id"]]["body"])


class TestEarlyAssessmentDurableHold(_Case):
    """A hold keeps its Card, original trigger and stop counts whatever the cap, the links or its display say."""

    def test_early_assessment_either_opening_survives_a_cap_change_and_a_dropped_link(self):
        from factonio.repos import update_repo

        for lane, (first, then) in itertools.product(LANES, ((9, 1), (1, 9))):
            trigger = "repeated_defect" if first == 9 else "retry_limit"
            facts = {"lane": lane, "cap": [first, then], "opened": trigger}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=first)
                repeat_board(LINKED, lane=lane)
                aid = self.step(builds=0, decisions=0, phase="opened", **facts)["retry_limit"]["assessment_task_id"]
                update_repo(REPO, max_retries=then)
                linked = self.step(builds=0, decisions=0, phase="cap_changed", **facts)["retry_limit"]
                supersede(lane, (7, 7), "related_prior", "rerun")
                dropped = self.step(builds=0, decisions=0, phase="link_dropped", **facts)["retry_limit"]
                for limit in (linked, dropped):
                    self.assertEqual((limit["assessment_task_id"], limit["trigger"], limit["awaiting"]),
                                     (aid, trigger, "assessment"))
                _complete(aid, _full_fix(aid))  # without a diagnosis: owed only by the early one
                self.step(builds=0, decisions=0, phase="answerable", **facts)
                self.assertEqual(_owner_step()[2], [] if first == 9 else CHOICES)

    def test_early_assessment_stop_counts_come_from_the_creation_record(self):
        from factonio.repos import update_repo
        from tests.test_v2_retry_limit import _Api

        line = "- Retry assessment: retries 1 of 9"
        for case, shown in (("intact", "1 of 9"), ("line absent", "1 of 9"), ("line altered", None), ("legacy", None)):
            legacy = case == "legacy"  # only a Card from before early assessments may lack recorded counts
            with self.subTest(case=case), isolated_hermes_home() as home:
                _register(home, max_retries=1 if legacy else 9)
                aid = _early()
                if legacy:
                    trl.original_contract(aid)
                body = _cards()[aid]["body"].replace("retries 1 of 1", "retries 1 of 9")
                self.assertIn(line, body)
                if case != "intact":
                    _update(aid, body=body.replace(line, "- Retry assessment: retries 7 of 12" if case == "line altered"
                                                   else "- Note: none", 1))
                if case == "legacy":
                    _record_sql("UPDATE decisions SET evidence_json = json_remove(evidence_json, '$.retries_used', "
                                "'$.max_retries') WHERE card_id = ?", aid)
                update_repo(REPO, max_retries=5)
                items, label = _Api().inbox(), (_Api().unit()["retry_limit"] or {}).get("label")
                why, choices = " ".join(str(i["intervention"]["why"]) for i in items), _owner_step()[2]
                _summary(case="stop_counts", variation=case, why=why, label=label, enabled=choices, **_effects())
                self.assertNotIn("Retry limit of 12", why)  # never the contradicting display line
                if shown:
                    self.assertIn("Retry limit of 9 Retries", why)
                elif case == "legacy":
                    self.assertIn("an unrecorded number of Retries", why)
                else:
                    self.assertEqual((items, label), ([], "Its proof cannot be read"))
                self.assertEqual(choices, [] if case == "line altered" else CHOICES)


class TestEarlyAssessmentProvenance(_Case):
    """Only actual, unambiguous parents and one agreeing target per round prove a repeat."""

    def test_early_assessment_each_report_needs_its_own_build_as_its_one_build_parent(self):
        own = {"t_v1": "t_b1", "t_v2": "t_b2"}
        parents = {"correct": lambda v: (own[v],), "missing": lambda _v: (), "foreign": lambda _v: ("t_x",),
                   "both": lambda _v: ("t_b1", "t_b2"), "own and foreign": lambda v: (own[v], "t_x")}
        for lane, report, (name, of) in itertools.product(LANES, own, parents.items()):
            facts = {"lane": lane, "report": report, "parents": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED, lane=lane)
                _seed([card("t_x", "build", 1, unit="u2")], {"t_x": [run(pr_number=8, repo=REPO, head_sha=SHA3)]})
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("DELETE FROM task_links WHERE child_id = ?", (report,))
                    conn.executemany("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
                                     [(p, report) for p in of(report)])
                stops = name == "correct"
                self.step(builds=0 if stops else 1, decisions=0, assessments=int(stops), ok=not stops, **facts)

    def test_early_assessment_a_passing_panel_member_on_another_target_proves_no_repeat(self):
        targets = {"agreeing": (REPO, 7, SHA2), "another number": (REPO, 8, SHA2), "another revision": (REPO, 7, SHA3),
                   "another repository": ("other/repo", 7, SHA2)}
        for lane, (name, (repo, number, head)) in itertools.product(LANES, targets.items()):
            facts = {"lane": lane, "passing_member": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED, lane=lane, header=prior_header() + trl.PANEL.format("r2", "openai"))
                stamp = target_stamp(number, head, 1).replace(REPO, repo)
                _seed([{**card("t_v2b", lane, 3, header=stamp + prior_header() + trl.PANEL.format("r2", "anthropic")),
                        "parents": ("t_b2",)}],
                      {"t_v2b": [run("pass", [], prior_findings=[trl.FIXED_F1], head_sha=head)]})
                out, effects = _spawn(_tools()), _effects()
                trigger = (out.get("retry_limit") or {}).get("trigger")
                _summary(**facts, ok=out.get("ok"), trigger=trigger, **effects)
                stops = name == "agreeing"
                self.assertEqual((trigger, effects["spawn_assessment"]), ("repeated_defect", 1) if stops else (None, 0), out)

    def test_early_assessment_only_the_completing_run_supplies_a_rounds_target(self):
        """Which Build attempt names the matching Change: only its valid completion proves the repeat."""
        url = f"https://github.com/{REPO}/pull/7"
        sources = ("valid completion despite a stale conflicting attempt", "earlier attempt only", "quoted example only")
        for lane, build, source in itertools.product(LANES, ("t_b1", "t_b2"), sources):
            facts = {"lane": lane, "round": 1 if build == "t_b1" else 2, "target_from": source}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED, lane=lane)
                good = json.loads(_metadata(build)[-1])
                if source.startswith("valid"):
                    _metadata(build, json.dumps({**good, "pr_number": 8}))
                    _complete(build, good)
                elif source.startswith("earlier"):
                    _complete(build, {"notes": "finished"})
                else:
                    _metadata(build, json.dumps({"notes": f"for example {url} at {good['head_sha']}",
                                                 "evidence": {"published_pr": url, "head_sha": good["head_sha"]}}))
                stops = source.startswith("valid")
                self.step(builds=0 if stops else 1, decisions=0, assessments=int(stops), ok=not stops, **facts)

    def test_early_assessment_the_card_shows_the_completing_change_and_only_its_corrections(self):
        old = {"finding_ids": ["t_v1#1"], "scope": "OLD SCOPE", "proof": "OLD PROOF"}
        new = {"finding_ids": ["t_v1#1"], "scope": "NEW SCOPE", "proof": "NEW PROOF"}
        url = f"https://{GHE}/{REPO}/pull/7"
        for lane, final in itertools.product(LANES, ("with corrections", "without corrections")):
            facts = {"lane": lane, "final": final}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9, forge="github", host=GHE)
                repeat_board(REOPENED, lane=lane)
                _metadata("t_b2", json.dumps({"repo": REPO, "pr_number": 6, "head_sha": SHA1, "corrections": [old]}))
                _complete("t_b2", {"published_pr": url, "head_sha": SHA2,
                                   **({"corrections": [new]} if final == "with corrections" else {})})
                aid = self.step(builds=0, decisions=0, **facts)["retry_limit"]["assessment_task_id"]
                body = _cards()[aid]["body"]
                self.assertIn(f"GH_HOST={GHE} gh pr diff 7 --repo {REPO}", body)
                self.assertNotIn("gh pr diff 6", body)
                self.assertNotIn("OLD", body)
                self.assertEqual("NEW PROOF" in body, final == "with corrections")
                self.assertEqual("no correction report recorded" in body, final == "without corrections")
                _summary(case="assessor_evidence", completing_target_shown=f"GH_HOST={GHE} gh pr diff 7 --repo {REPO}" in body,
                         completing_target_from="URL only", obsolete_target_shown="gh pr diff 6" in body,
                         current_proof_shown="NEW PROOF" in body, obsolete_proof_shown="OLD" in body,
                         absence_stated="no correction report recorded" in body, **facts)

    def test_early_assessment_reading_the_rounds_does_not_grow_with_the_number_of_findings(self):
        """1, 32 and 128 reopened ids of one source: every link found, the same records selected and decoded once."""
        work = {}
        for n in (1, 32, 128):
            ids = [f"t_v1#{i}" for i in range(1, n + 1)]
            stamp = prior_header(" ".join(f"`{i}`=code/blocking" for i in ids))
            tasks, runs = repeat_round({**REOPENED, "prior_findings": [{**trl.OPEN_F1, "id": i} for i in ids]}, header=stamp)
            runs["t_v1"] = [{**run("reject", [dict(trl.F1) for _ in ids], head_sha=SHA1), "id": 11}]
            with mock.patch.object(rec, "governing_members", wraps=rec.governing_members) as select, \
                    mock.patch.object(rec, "parse_json_object_or_none", wraps=rec.parse_json_object_or_none) as decode:
                out = rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE)
            self.assertEqual({link["earlier"]["id"] for link in out.links}, set(ids))
            work[n] = (select.call_count, decode.call_count)
            _summary(case="scaling", ids=n, links=len(out.links), selections=select.call_count, decoded=decode.call_count)
            runs["t_v1"] = [{**runs["t_v1"][0], "metadata": "{"}]
            self.assertEqual(rec.repeat_evidence(tasks, runs, unit="u1", scope=SCOPE).unreadable, ("t_v1",))
        self.assertEqual((work[32], work[128]), (work[1], work[1]))


class TestEarlyAssessmentServedChoices(_Case):
    """The served choices, the `POST /retry-decision` answer to them and what each one persisted."""

    def _post(self, aid: str, choice: str = "complete_fix", **changed: Any) -> int:
        from tests.test_v2_retry_limit import SLUG, _Api, _run_id

        body = {"repo": SLUG, "workstream": WS, "unit": "u1", "assessment_card_id": aid, "expected_run_id": _run_id(aid),
                "choice": choice, "confirmed": True, **changed}
        api = _Api()
        api.unit()  # the owner confirms what the dashboard served
        return int(api.post(body).status_code)

    @staticmethod
    def _served_run() -> Optional[int]:
        """The one assessment run every enabled choice is pinned to (``None``: no choice)."""
        from tests.test_v2_retry_limit import _Api

        pins = {a["pins"]["expected_run_id"] for a in _Api().unit()["actions"]
                if a["kind"] == "record_retry_decision" and not a.get("disabled_reason")}
        assert len(pins) <= 1, pins
        return next(iter(pins), None)

    def _restored(self, state: str, aid: str, run_id: int) -> None:
        step, pin = _owner_step(), self._served_run()
        _summary(case="served_choice", state=f"restored after {state}", step=step[0], assessment=step[1], enabled=step[2],
                 served_pin=pin, same_card_and_run=(step[1], pin) == (aid, run_id), **_effects())
        self.assertEqual((step, pin), (("owner_decision", aid, CHOICES), run_id))  # the same decision again

    def _answer(self, want: int, state: str, aid: str, choice: str = "complete_fix", *, enabled: bool, **changed: Any
                ) -> None:
        from tests.test_v2_retry_limit import _run_id

        before, served, pin = _effects(), _owner_step(), self._served_run()
        status, after = self._post(aid, choice, **changed), _effects()
        _summary(case="served_choice", state=state, choice=choice, step=served[0], assessment=served[1], enabled=served[2],
                 run=_run_id(aid), served_pin=pin, status=status, decisions=[before["decisions"], after["decisions"]],
                 builds=[before["spawn_build"], after["spawn_build"]])
        self.assertEqual((status, choice in served[2]), (want, enabled), state)
        self.assertEqual((served[1], pin), (aid, _run_id(aid) if served[2] else None))
        written = int(want == 201)
        self.assertEqual(after, {**before, "decisions": before["decisions"] + written})  # a choice is not itself a Build

    def test_early_assessment_every_post_answer_matches_the_served_choice_and_its_writes(self):
        from tests.test_v2_retry_limit import _run_id

        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _early()
            run_id = _run_id(aid)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                self._answer(403, "worker", aid, enabled=True)
            self._answer(422, "not confirmed", aid, enabled=True, confirmed=False)
            self._answer(409, "another run", aid, enabled=True, expected_run_id=999_999)
            for name, edit in RESULT_DAMAGE.items():
                with _changed(aid, edit):
                    self._answer(422, f"result without {name}", aid, enabled=False)
                self._restored(f"result without {name}", aid, run_id)
            for damaged in GOVERNING:
                with _changed(damaged, lambda _meta: "{"):
                    self._answer(503, f"governing {damaged} unreadable", aid, enabled=False)
                self._restored(f"governing {damaged} unreadable", aid, run_id)
            with _changed(aid, lambda meta: {**meta, "inventory": []}):
                self._answer(422, "incomplete inventory", aid, enabled=False)
            self._answer(201, "eligible owner", aid, enabled=True)
            self._answer(409, "decided once", aid, enabled=False)
            self.step(builds=1, decisions=1, ok=True, case="served_choice", state="following request")

    def test_early_assessment_every_read_surface_states_the_same_episode(self):
        from tests.test_v2_retry_limit import API, _Api

        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _early()
            for damaged in (None, "t_v1"):
                with _changed("t_v1", lambda meta, _damaged=damaged: meta if _damaged is None else "{"):
                    api = _Api()
                    unit, listed = api.unit(), api.summary_unit()
                    items = [i for i in api.client.get(f"{API}/v2/inbox?scope=global").json()["items"]
                             if i["kind"] == "retry_limit_decision"]
                    acts = [a for a in unit["actions"] if a["kind"] == "record_retry_decision" and a["enabled"]]
                    [created] = _rows("spawn_assessment")
                    _summary(case="read_surfaces", damaged=damaged, label=unit["retry_limit"]["label"], items=len(items),
                             enabled=len(acts), trail=[created["evidence"][k] for k in ("trigger", "retries_used", "max_retries")],
                             **_effects())
                    self.assertEqual(listed["retry_limit"]["state"], unit["retry_limit"]["state"])
                    self.assertEqual(unit["retry_limit"]["assessment"]["card"]["id"], aid)
                    self.assertEqual((len(acts), len(items)), (4, 1) if damaged is None else (0, 0))
                    for entry in items:
                        found = api.client.get(f"{API}/v2/inbox/{entry['id']}")
                        self.assertEqual(found.status_code, 200, found.text)
                        served = found.json().get("item", found.json())
                        self.assertEqual([a["pins"] for a in entry["actions"]], [a["pins"] for a in acts])
                        self.assertEqual([a["pins"] for a in served["actions"]], [a["pins"] for a in acts])
                        self.assertIn("after 1 Retry;", served["intervention"]["why"])
                        self.assertIn("Retry limit of 9 Retries", served["intervention"]["why"])
                    self.assertEqual((_effects()["decisions"], _effects()["spawn_assessment"]), (0, 1))  # reads write nothing

    def test_early_assessment_a_fact_changed_before_the_locked_append_records_nothing(self):
        from factonio.orchestrator import retry_limit

        for changed, want in (("t_b1", 503), ("assessment", 409)):
            with self.subTest(changed=changed), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early()
                real, original = retry_limit.log_decision_once, {}

                def damage_then_append(*args: Any, _changed: str = changed, _aid: str = aid, _real: Any = real,
                                       _original: dict[str, Any] = original, **kwargs: Any) -> Any:
                    target = _aid if _changed == "assessment" else _changed
                    if target not in _original:
                        _original[target] = _metadata(target)
                        _metadata(target, "{" if _changed != "assessment" else json.dumps(
                            {**json.loads(_original[target][-1]), "why": "edited", "recommendation": "edited"}))
                    return _real(*args, **kwargs)
                with mock.patch.object(retry_limit, "log_decision_once", side_effect=damage_then_append):
                    status = self._post(aid)
                _summary(case="locked_recheck", changed=changed, status=status, **_effects())
                self.assertEqual((status, _effects()["decisions"]), (want, 0))
                for target, runs in original.items():
                    _restore(target, runs)
                self.assertEqual((self._post(aid), _effects()["decisions"]), (201, 1))


def _cases() -> tuple[type, ...]:
    return (TestEarlyAssessmentExactGrant, TestEarlyAssessmentDurableHold, TestEarlyAssessmentProvenance,
            TestEarlyAssessmentServedChoices)


if __name__ == "__main__":
    unittest.main()
