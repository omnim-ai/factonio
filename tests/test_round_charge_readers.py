"""Unit `round-budget` regression selection `round_charge_readers`: every stored reader serves the one indexed Unit
history (`summarize_unit_retries` over batched, consistent reads): Cards, v2 list/detail and status lines, metrics,
Insights, the watchdog and admission agree; unreadable evidence stays unknown and never frees or exhausts a Retry."""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.projections.workstream_actions import retry_reason  # noqa: E402
from factonio.verification.panel import next_retry_number, summarize_unit_retries  # noqa: E402
from tests.test_findings_ledger import REPO, WS, _board, _register, _seed, card  # noqa: E402

SHA1 = "1" * 40
AT = {"repo": REPO, "pr_number": 1, "head_sha": SHA1}


def run(verdict: Optional[str] = None, *, at: Optional[float] = None, **meta: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"outcome": "completed",
                           "metadata": json.dumps({**({"verdict": verdict} if verdict else {}), **meta})}
    return {**out, "ended_at": at} if at is not None else out


def built(**meta: Any) -> dict[str, Any]:
    return run(repo=REPO, pr_number=1, head_sha=SHA1, **meta)


def linked(cid: str, kind: str, n: int, parents: list[str], **kw: Any) -> dict[str, Any]:
    return {**card(cid, kind, n, **kw), "parents": parents}


def _units(only: str = WS) -> list[dict[str, Any]]:
    from factonio.projections.workstreams import load_scope

    return [u for detail, _ in load_scope(only=only).views for u in detail["units"]]


def _card_units() -> dict[str, Any]:
    from factonio import metrics

    return metrics.thread_cards(_board(), workstream=WS)["workstreams"][WS]["units"]


class TestRoundChargeReadersAgree(unittest.TestCase):
    """t_9ef186e5#7, #11; t_fd46f876#2, #3: one Unit history on every stored surface."""

    def test_a_late_check_linked_to_build_one_stays_in_its_round_on_every_surface(self):
        from factonio.metrics.kpi import compute_metrics

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            _seed([card("t_b1", "build", 0), card("t_b2", "build", 10), linked("t_v1", "code", 15, ["t_b1"]),
                   card("t_b3", "build", 30)],
                  {"t_b1": [built()], "t_b2": [built()], "t_b3": [built()],
                   "t_v1": [run("reject", repo=REPO, pr_number=1, head_sha=SHA1)]})
            [unit] = _units()
            self.assertIsNone(unit["retry_summary"])  # zero used: no Retry is served
            self.assertEqual((_card_units()["u1"]["retries"], _card_units()["u1"]["card_count"]), (0, 3))
            self.assertEqual(compute_metrics(_board(), range_key="all", workstream=WS)["rework"]["total_retries"], 0)

    def test_unreadable_receipt_history_is_unknown_never_a_free_retry(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            _seed([card("t_b1", "build", 0), card("t_b2", "build", 10)], {"t_b1": [built()], "t_b2": [built()]})
            trail.trail_db_path().write_bytes(b"not a database" * 100)
            units = _card_units()
            self.assertNotIn("u1", units)  # unknown: no retries_remaining=1, no budget_exhausted=false

    def test_a_targetless_follow_up_with_the_same_stamp_reserves_that_units_one_retry(self):
        # a targetless, unlinked repair, stamped for the Change's Repository or naming none, queued or running
        for stamped, status in ((f"- Repository: `{REPO}`\n", "ready"), ("", "ready"), ("", "running")):
            with self.subTest(stamped=bool(stamped), status=status), isolated_hermes_home() as home:
                self._assert_reserved(home, stamped, status)

    def _assert_reserved(self, home: Any, stamped: str, status: str) -> None:
        _register(home, max_retries=3)
        state, mark = ("running", "running") if status == "running" else ("queued", "pending")
        _seed([card("t_b1", "build", 0), linked("t_v1", "code", 1, ["t_b1"]),
               card("t_b2", "build", 10, status=status, header=stamped)],
              {"t_b1": [built()], "t_v1": [run("reject", **{"repo": REPO, "pr_number": 1, "head_sha": SHA1})]})
        from factonio.projections.workstreams import load_scope

        [(detail, _)] = load_scope(only=WS).views
        [unit] = detail["units"]  # one stamped Unit: Round 2, one charge, two ordered marks (t_327e0840#1)
        self.assertEqual((unit["key"], unit["title"], unit["status_line"], unit["retry_summary"]),
                         ("pr:acme/svc#1", "t_b1", f"Retry 1 of 3 is {state}",
                          {"used": 1, "limit": 3, "rounds": ["fail", mark], "reruns": 0}))
        sign = next(a for a in unit["actions"] if a["kind"] == "countersign")  # the rejection is retired
        self.assertEqual((sign["enabled"], sign["disabled_reason"], sign["pins"]["change_id"],
                          detail["needs_you_count"]), (False, f"Retry 1 of 3 is {state}", 1, 0))  # (t_327e0840#2)
        self.assertEqual((_card_units()["u1"]["retries"], _card_units()["u1"]["card_count"]), (1, 2))  # one reservation

    def test_two_unit_stamps_on_one_change_keep_independent_histories(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            cards, runs = [], {}
            for i in range(4):
                cards += [card(f"t_a{i}", "build", 10 * i), linked(f"t_av{i}", "code", 10 * i + 1, [f"t_a{i}"])]
                runs |= {f"t_a{i}": [built()], f"t_av{i}": [run("reject", repo=REPO, pr_number=1, head_sha=SHA1)]}
            cards.append(card("t_c0", "build", 50, unit="u2", status="ready"))
            runs["t_c0"] = []
            _seed(cards, runs)
            by_title = {u["title"]: u for u in _units()}
            self.assertEqual(set(by_title), {"t_a0", "t_c0"})  # two Units on one Change, each identifiable
            self.assertEqual(by_title["t_a0"]["retry_summary"]["used"], 3)
            self.assertIsNone(by_title["t_c0"]["retry_summary"])  # its first Build: no Retry,
            self.assertIsNone(by_title["t_c0"]["retry_limit"])  # and no Retry-limit step
            self.assertEqual(_card_units()["u2"]["card_ids"], ["t_c0"])


class TestRoundChargeUnitIdentity(unittest.TestCase):
    """t_327e0840#1, #3; t_87f987d5#1; t_d1eef530#7: the stamp, never the Change, decides the charge."""

    def _seeded(self, repair: dict[str, Any], repair_runs: list[dict[str, Any]], checks: Any = None) -> dict[str, Any]:
        from factonio.projections.workstreams import load_scope

        pins = f"- Pull Request: `{REPO}#1`\n- Expected HEAD SHA: `{SHA1}`\n"
        cards = [card("t_b1", "build", 0), linked("t_v1", "code", 1, ["t_b1"], header=pins), *(checks or ()), repair]
        runs = {"t_b1": [built()], "t_v1": [run("reject" if checks is None else "pass", **AT)], "t_b2": repair_runs}
        _seed(cards, {**runs, **{c["id"]: c.pop("_runs") for c in checks or ()}})
        [(detail, _)] = load_scope(only=WS).views
        return detail

    def test_a_repair_on_another_change_or_branch_announces_its_one_retry_on_every_surface(self):
        for name, target, parents in (("another PR", {"pr_number": 2}, ["t_v1"]), ("unlinked", {"pr_number": 2}, []),
                                      ("a branch", {"pr_number": None, "branch": "fix", "base_branch": "main"}, ["t_v1"]),
                                      ("a new head", {"head_sha": "2" * 40}, ["t_v1"])):
            with self.subTest(name), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                meta = {k: v for k, v in {**AT, "head_sha": "2" * 40, **target}.items() if v is not None}
                detail = self._seeded(linked("t_b2", "build", 10, parents, status="running"), [run(**meta)])
                [unit] = detail["units"]  # the stamp's one Unit, whatever its repair targets
                self.assertEqual((unit["status_line"], unit["change"]["change_id"], detail["needs_you_count"]),
                                 ("Retry 1 of 3 is running", 1, 0))  # the Change under review until the repair stops
                self.assertEqual(unit["retry_summary"],
                                 {"used": 1, "limit": 3, "rounds": ["fail", "running"], "reruns": 0})
                self.assertEqual([[c["id"] for c in r["cards"]] for r in unit["rounds"]], [["t_b1", "t_v1"], ["t_b2"]])
                self.assertEqual(_card_units()["u1"]["retries"], 1)

    def test_a_required_specialist_repair_keeps_its_retry_whatever_its_head(self):
        role = "- Specialist reviewer: `sec` (role=`required`, policy=`none`, brief=`" + "a" * 64 + "`)\n"
        for head in (SHA1, "2" * 40):
            with self.subTest(head=head[:1]), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                spec = {**linked("t_s1", "code", 2, ["t_b1"], header=f"- Pull Request: `{REPO}#1`\n"
                                 f"- Expected HEAD SHA: `{SHA1}`\n{role}"),
                        "skills": json.dumps(["factonio:verify-specialist"]), "title": "[verify:specialist] sec",
                        "_runs": [run("reject", **AT, reviewer_id="sec", reason="r", findings=["f"])]}
                detail = self._seeded(linked("t_b2", "build", 10, ["t_s1"], status="running"),
                                      [run(**{**AT, "head_sha": head})], checks=[spec])
                [unit] = detail["units"]
                self.assertEqual((unit["status_line"], unit["retry_summary"]["used"]), ("Retry 1 of 3 is running", 1))

    def test_a_receipt_on_a_shared_change_reaches_only_the_unit_whose_build_preceded_it(self):
        from tests.test_v2_retry_history import T0, _card, _detail, _pr, _receipt

        cards = [_card("t_a", "build", "done", T0, pr=_pr(), unit="u1"),
                 _card("t_x", "build", "done", T0 + 30, pr=_pr(), unit="u2")]
        fail, ok = _receipt(T0 + 10, "fail", decision="dA"), _receipt(T0 + 40, "pass", decision="dB")
        units = {u["title"]: u for u in _detail(cards, receipts=[fail, ok], meta={"mechanical_verifications": [ok]})
                 ["units"]}
        self.assertEqual({t: [r["mechanical"]["state"] for r in u["rounds"]] for t, u in units.items()},
                         {"t_a": ["fail"], "t_x": ["pass"]})  # u2's pass never replaces u1's only failure


class TestRoundChargeUnitFold(unittest.TestCase):
    """t_d1eef530#7: v2 serves one Unit per stamp across its Changes; a settled Change or another Repository never
    hides live work, and every owner action stays pinned to the Change it signs."""

    def _view(self, *cards: Any, **kw: Any) -> list[dict[str, Any]]:
        from tests.test_v2_rejection_retirement import _view

        return _view(list(cards), **kw)[0]["units"]

    def test_a_finished_repair_on_a_new_change_moves_the_unit_to_it_with_its_whole_history(self):
        from tests.test_v2_rejection_retirement import HEAD8, T0, _gate, _rejected, _retry

        pr8 = {"repo": "acme/api", "number": 8, "head_sha": HEAD8}
        for status, change in (("running", 7), ("done", 8)):
            with self.subTest(status):
                [unit] = self._view(*_rejected(), _retry(status, pr=pr8), gates=[_gate(7), _gate(8, HEAD8)])
                self.assertEqual((unit["change"]["change_id"], len(unit["rounds"]), unit["retry_summary"]["used"]),
                                 (change, 2, 1))
        fresh = [c for c in _rejected(number=8, at=T0 + 200, prefix="t_n", head=HEAD8)]
        [unit] = self._view(*_rejected(), *fresh, gates=[_gate(7), _gate(8, HEAD8)])
        [sign] = [a for a in unit["actions"] if a["kind"] == "countersign"]
        self.assertEqual((sign["enabled"], sign["pins"]["change_id"]), (True, 8))  # pinned to the actual Change

    def test_new_work_after_a_settled_change_and_another_repository_are_served_beside_it(self):
        from tests.test_v2_rejection_retirement import _gate, _rejected, _retry

        for state in ("merged", "closed"):
            with self.subTest(state):
                units = self._view(*_rejected(), _retry("ready"), gates=[{**_gate(7), "state": state}])
                self.assertEqual({u["key"]: u["change"] and u["change"]["state"] for u in units},
                                 {"pr:acme/api#7": state, "card:t_r": None})
        units = self._view(*_rejected(), _retry("ready", repo_stamp="acme/other"))
        self.assertEqual({u["key"] for u in units}, {"pr:acme/api#7", "card:t_r"})

    def test_an_unstamped_build_beside_a_stamped_one_on_one_change_is_its_own_unit(self):
        from tests.test_v2_rejection_retirement import SHA, _rejected, _retry

        pr7 = {"repo": "acme/api", "number": 7, "head_sha": SHA}
        units = self._view(*_rejected(), _retry("ready", unit=None, pr=pr7))
        self.assertEqual({u["key"]: len(u["rounds"]) for u in units}, {"pr:acme/api#7": 1, "pr:acme/api#7~": 1})

    def test_a_failed_receipt_stays_in_the_round_of_its_own_change(self):
        from tests.test_v2_retry_history import T0, _card, _detail, _receipt

        pr2 = {"repo": "acme/api", "number": 9, "head_sha": "9" * 40}
        from tests.test_v2_retry_history import _pr

        cards = [_card("t_a", "build", "done", T0, pr=_pr(), unit="u1"),
                 _card("t_b", "build", "done", T0 + 30, pr=pr2, unit="u1")]
        [unit] = _detail(cards, receipts=[_receipt(T0 + 10, "fail", decision="dA")])["units"]
        self.assertEqual([r["mechanical"] and r["mechanical"]["state"] for r in unit["rounds"]], ["fail", None])


class TestRoundChargeStatusAndNumbering(unittest.TestCase):
    """t_fd46f876#1; t_9ef186e5#9: the status sentence and Retry number come from the charge, not the round."""

    def test_the_status_sentence_names_the_charge_and_whether_it_runs(self):
        self.assertEqual(retry_reason(1, 3, running=False), "Retry 1 of 3 is queued")
        self.assertEqual(retry_reason(1, 3), "Retry 1 of 3 is running")
        self.assertEqual(retry_reason(None, 3), "A follow-up Build is running")  # an uncharged repeat is no Retry
        self.assertEqual(retry_reason(2, None, running=False), "Retry 2 is queued")

    def test_a_pending_repair_reads_its_charge_never_its_round(self):
        from factonio.projections import workstream_units as wu
        from factonio.projections.workstream_actions import pending_reason

        for verdict, status, charged, want in (("reject", "ready", ["t_b2"], "Retry 1 of 3 is queued"),
                                               ("reject", "running", ["t_b2"], "Retry 1 of 3 is running"),
                                               ("inconclusive", "running", [], "A follow-up Build is running")):
            with self.subTest(verdict=verdict, status=status):
                cards = [{**card("t_b1", "build", 0), "phase": "build"}, linked("t_v1", "code", 1, ["t_b1"]),
                         linked("t_v2", "behavior", 2, ["t_b1"]),
                         {**card("t_b2", "build", 10, status=status), "phase": "build"}]
                runs = {"t_v1": [run(verdict)], "t_v2": [run(verdict)]}  # two rejecting lanes: still one charge
                entry = summarize_unit_retries(cards, runs, implicit_unit=True)["by_unit"]["u1"]
                self.assertEqual(entry["charged_ids"], charged)
                facts = wu.WorkstreamFacts.__new__(wu.WorkstreamFacts)
                object.__setattr__(facts, "meta", {"max_retries": 3})
                object.__setattr__(facts, "unit_budgets", {cid: entry for cid in entry["card_ids"]})
                self.assertEqual(pending_reason(cards, facts), want)

    def test_same_second_permutations_number_the_next_repair_alike(self):
        cards = [{**card(cid, kind, 0), "seq": i} for i, (cid, kind) in enumerate(
            (("b1", "build"), ("v1", "code"), ("b2", "build"), ("v2", "code")))]
        runs = {"v1": [run("reject")], "v2": [run("reject")]}
        for order in (cards, list(reversed(cards))):
            with self.subTest(newest_first=order is not cards):
                used = summarize_unit_retries(order, runs, implicit_unit=True)["by_unit"]["u1"]["retries"]
                self.assertEqual((used, next_retry_number(order, runs, [], workstream=WS, unit="u1", at=100)), (1, 2))


class TestRoundChargeFailClosed(unittest.TestCase):
    """t_9ef186e5#10, #16: the watchdog reads one batch and never turns unknown evidence into exhaustion."""

    def _blocked(self, n: int) -> list[Any]:
        from hermes_cli.kanban_db_connect import connect_closing

        rows = []
        with connect_closing(db_path=_board()) as conn:
            for i in range(n):
                ws = f"{WS}-{i}"
                conn.execute("INSERT INTO tasks (id, title, body, assignee, status, tenant, skills, created_at, "
                             "consecutive_failures) VALUES (?, '[build] b', ?, 'factonio', 'blocked', ?, ?, ?, 9)",
                             (f"t_w{i}", card("x", "build", 0)["body"], ws, card("x", "build", 0)["skills"], 100))
                rows.append({"id": f"t_w{i}", "title": "[build] b", "body": card("x", "build", 0)["body"],
                             "status": "blocked", "skills": card("x", "build", 0)["skills"], "workstream": ws})
        return rows

    def test_eight_blocked_workstreams_read_one_batch_and_unknown_evidence_never_caps(self):
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio import trail
        from factonio.foundation import kanban_links
        from factonio.runtime import watchdog

        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            rows = self._blocked(8)
            with connect_closing(db_path=_board()) as conn, \
                    mock.patch.object(kanban_links, "attach_card_parents",
                                      wraps=kanban_links.attach_card_parents) as links, \
                    mock.patch.object(watchdog, "read_linked_workstreams",
                                      wraps=watchdog.read_linked_workstreams) as reads:
                budgets = watchdog._blocked_unit_retries(_board(), conn, rows, "factonio", 1)
                self.assertEqual((links.call_count, reads.call_count), (1, 1))
                self.assertEqual({b[0] for b in budgets.values()}, {0})
                self.assertEqual([r for r in rows if watchdog._retry_cap_reason(9, budgets[r["id"]], 1)], [])
                trail.trail_db_path().write_bytes(b"not a database" * 100)
                budgets = watchdog._blocked_unit_retries(_board(), conn, rows, "factonio", 1)
            self.assertEqual({b[0] for b in budgets.values()}, {None})
            self.assertEqual([r for r in rows if watchdog._retry_cap_reason(9, budgets[r["id"]], 1)], [])
            self.assertEqual(watchdog._retry_cap_reason(0, (1, 1), 1), "Blocked after 0 consecutive failures, "
                                                                         "1 Unit retries (cap 1)")  # real exhaustion
        # t_d1eef530#9: an unknown limit caps only what was counted; a Unit with no charged Retry never.
        self.assertIsNone(watchdog._retry_cap_reason(4, (0, None), None))
        self.assertIn("Retry limit unknown", watchdog._retry_cap_reason(4, (1, None), None) or "")
        self.assertIn("Retry limit unknown", watchdog._retry_cap_reason(4, None, None) or "")


class TestRoundChargeStoreReads(unittest.TestCase):
    """t_d1eef530#10, #11, #13: one committed state, one batched read per relation, and an incompatible history is
    unknown."""

    def test_a_commit_during_the_watchdog_scan_never_invents_a_cap(self):
        from factonio.runtime import watchdog

        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            _seed([card("t_b1", "build", 0), linked("t_v1", "code", 2, ["t_b1"]), card("t_b2", "build", 10, status="blocked")],
                  {"t_b1": [built()], "t_v1": [run("pass", **AT)], "t_b2": [built()]})
            real, inside = watchdog._load_watched_cards, []

            def scan() -> list[str]:
                found = watchdog.scan_stuck_cards(_board(), now=200, max_retries=1, triage=False)
                return [f["kind"] for f in found if f["kind"] == "retry_cap_reached"]

            def commit_meanwhile(conn: sqlite3.Connection, *args: Any) -> Any:
                out = real(conn, *args)
                inside.append(conn.in_transaction)
                with sqlite3.connect(_board(), timeout=5) as db:
                    db.execute("UPDATE tasks SET status='done' WHERE id='t_b2'")
                    db.execute("UPDATE task_runs SET metadata=? WHERE task_id='t_v1'", (run("reject", **AT)["metadata"],))
                return out

            before = scan()
            with mock.patch.object(watchdog, "_load_watched_cards", commit_meanwhile):
                during = scan()
            self.assertEqual((before, during, scan(), inside), ([], [], [], [True]))

    def _relation_reads(self, units: int, read: Any) -> tuple[dict[str, int], set[bool]]:
        counts, open_tx = {"task_links": 0, "task_runs": 0}, set()
        connect = sqlite3.connect
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            cards = [c for i in range(units) for c in (card(f"t_{i}_b", "build", 10 * i, unit=f"u{i}"), linked(
                f"t_{i}_v", "code", 10 * i + 1, [f"t_{i}_b"], unit=f"u{i}"))]
            _seed(cards, {c["id"]: [run("reject", **AT) if c["id"].endswith("v") else built()] for c in cards})

            def spy(*args: Any, **kw: Any) -> sqlite3.Connection:
                conn = connect(*args, **kw)

                def trace(sql: str) -> None:
                    for name in counts:
                        if f"FROM {name}" in sql:
                            counts[name] += 1
                            open_tx.add(conn.in_transaction)
                conn.set_trace_callback(trace)
                return conn

            with mock.patch.object(sqlite3, "connect", spy):
                read()
        return counts, open_tx

    def test_metrics_v2_and_admission_read_each_relation_once_in_one_transaction_whatever_the_unit_count(self):
        from factonio.metrics.kpi import compute_metrics
        from factonio.projections.workstreams import load_scope

        from factonio.orchestrator.guards import guard_closed_workstream, linked_cards

        readers = {"metrics": lambda: compute_metrics(_board(), range_key="all"), "v2": lambda: load_scope(only=WS),
                   "admission": lambda: linked_cards(None, guard_closed_workstream(WS, None, True)[1])}
        for name, read in readers.items():
            for units in (4, 8):
                with self.subTest(name, units=units):
                    counts, open_tx = self._relation_reads(units, read)
                    self.assertEqual((counts["task_links"], open_tx), (1, {True}))
                    if name != "v2":
                        self.assertEqual(counts["task_runs"], 1)

    def test_a_history_without_a_public_column_is_unknown_on_every_reader(self):
        from factonio import trail
        from factonio.metrics.kpi import compute_metrics
        from factonio.projections import insights

        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            _seed([card("t_b1", "build", 0), card("t_b2", "build", 10)], {"t_b1": [built()], "t_b2": [built()]})
            trail.log_decision("mechanical_verify", workstream=WS, repo_slug=REPO, phase="verify", card_id="t_b1",
                               evidence={**AT, "unit": "u1", "status": "fail", "target_mode": "pr"}, result="fail", why="t")
            with sqlite3.connect(trail.trail_db_path()) as db:
                db.execute("ALTER TABLE decisions RENAME COLUMN supersedes_id TO broken")
            self.assertNotIn("u1", _card_units())
            self.assertIsNone(compute_metrics(_board(), range_key="all", workstream=WS)["rework"]["total_retries"])
            with self.assertRaises(sqlite3.Error):
                insights._read_trail([WS], False)


class TestRoundChargeScale(unittest.TestCase):
    """t_9ef186e5#12, #13, #14: one charge pass per scope over one consistent snapshot."""

    def test_insights_charges_the_whole_scope_once_however_many_units(self):
        from factonio.metrics import kpi
        from factonio.projections.insights import _unit_facts

        for n in (4, 8):
            builds = [card(f"t_{i}", "build", i, unit=f"u{i}") for i in range(n)]
            runs = {b["id"]: [run()] for b in builds}
            with self.subTest(units=n), mock.patch.object(kpi, "summarize_unit_retries",
                                                          wraps=kpi.summarize_unit_retries) as spy:
                self.assertEqual(len(_unit_facts(builds, runs, (builds, runs, []))), n)
                self.assertEqual(spy.call_count, 1)

    def test_a_served_budget_index_is_never_recounted_per_unit(self):
        from factonio.projections import workstream_units as wu

        facts = wu.WorkstreamFacts.__new__(wu.WorkstreamFacts)
        object.__setattr__(facts, "unit_budgets", {"t_b1": {"retries": 0, "card_ids": ["t_b1"]}})
        with mock.patch.object(wu, "summarize_unit_retries") as spy:
            self.assertEqual(facts.budgets["t_b1"]["retries"], 0)
        spy.assert_not_called()

    def test_an_unstamped_charged_build_counts_its_retry_in_metrics_and_insights(self):
        import time

        from factonio import trail
        from factonio.metrics.kpi import compute_metrics
        from factonio.projections import insights
        from factonio.projections.watermark import StoreUnavailableError

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            _seed([card("t_b1", "build", 0, unit=None), linked("t_v1", "code", 1, ["t_b1"], unit=None),
                   card("t_b2", "build", 10, unit=None)], {"t_b1": [built()], "t_v1": [run("reject")], "t_b2": [built()]})
            rework = compute_metrics(_board(), range_key="all", workstream=WS)["rework"]  # t_d1eef530#8
            self.assertEqual((rework["avg_executions_per_unit"], rework["total_retries"]), (1.5, 1))
            now = int(time.time() * 1000)
            tiles = {t["key"]: t for t in insights.insights("all", None, now)["tiles"]}
            self.assertEqual((tiles["avg_retries"]["numerator"], tiles["avg_retries"]["denominator"]), (1, 2))
            trail.trail_db_path().write_bytes(b"not a database" * 100)
            with self.assertRaises(StoreUnavailableError):  # t_d1eef530#12: unreadable history is never zero
                insights.insights("all", None, now + 1)

    def test_metrics_read_the_cohort_and_its_history_in_one_snapshot(self):
        from factonio.metrics import kpi

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            _seed([card("t_b1", "build", 0)], {"t_b1": [built()]})
            real = kpi.metric_tasks

            def commit_meanwhile(conn: sqlite3.Connection, **kw: Any) -> Any:
                out = real(conn, **kw)  # the cohort is read; the history is still to come
                _seed([linked("t_v1", "code", 1, ["t_b1"]), card("t_b2", "build", 10)],
                      {"t_v1": [run("reject")], "t_b2": [built()]})
                return out

            with mock.patch.object(kpi, "metric_tasks", side_effect=commit_meanwhile):
                during = kpi.compute_metrics(_board(), range_key="all", workstream=WS)["rework"]
            after = kpi.compute_metrics(_board(), range_key="all", workstream=WS)["rework"]
        self.assertEqual((during["avg_executions_per_unit"], during["total_retries"]), (1.0, 0))
        self.assertEqual((after["avg_executions_per_unit"], after["total_retries"]), (2.0, 1))


if __name__ == "__main__":
    unittest.main()
