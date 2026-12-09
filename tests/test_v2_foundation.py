"""`/v2` foundation: canonical taxonomy, `ActionV2` builders, watermark / cursor codec / memo, and the read-only
`GET /v2/meta/taxonomy` and `GET /v2/events` change feed (ETag / 304 / long-poll / reset / 422 / 503)."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import sqlite3
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.projections import actions, memo, taxonomy, watermark  # noqa: E402

API = "/api/plugins/factonio"
LEGACY_PAIRS = {
    "pr_gate": "change_gate", "spawn_implement": "spawn_build", "deterministic_verify": "mechanical_verify",
    "merge_pr": "land_change", "publish_pr": "publish_change", "design_approved": "approve_design",
    "restack_pr": "restack_change", "close_pr": "close_change",
}


def _client() -> tuple[Any, Any]:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from dashboard import plugin_api

    app = FastAPI()
    app.include_router(plugin_api.router, prefix=API)
    return plugin_api, TestClient(app)


def _schemas() -> Any:
    from dashboard import plugin_api

    return plugin_api._schemas


@contextlib.contextmanager
def _kanban(home: Path) -> Iterator[sqlite3.Connection]:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(db_path=home / "kanban.db") as conn:
        yield conn
        conn.commit()


def _card(home: Path, task_id: str, workstream: str | None) -> None:
    with _kanban(home) as conn:
        conn.execute("INSERT INTO tasks (id, title, assignee, status, tenant, created_at) VALUES (?, ?, 'factonio', "
                     "'ready', ?, ?)", (task_id, f"[build] {task_id}", workstream, int(time.time())))
        conn.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES (?, 'created', ?)",
                     (task_id, int(time.time())))


def _event(home: Path, task_id: str, kind: str) -> None:
    with _kanban(home) as conn:
        conn.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES (?, ?, ?)",
                     (task_id, kind, int(time.time())))


def _decide(client: Any, workstream: str | None = "ws-a") -> None:
    body = {"decision": "note", "phase": "build", "why": "checkpoint", "confirmed": True}
    res = client.post(f"{API}/trail/decisions", json={**body, **({"workstream": workstream} if workstream else {})})
    assert res.status_code == 201, res.text


def _snapshot(home: Path) -> dict[str, bytes]:
    return {str(p.relative_to(home)): p.read_bytes() for p in sorted(home.rglob("*")) if p.is_file()}


# --- taxonomy (pure) ------------------------------------------------------------------------------------------


class TestTaxonomy(unittest.TestCase):
    def test_every_legacy_pair_resolves_to_one_canonical_entry(self):
        for legacy, canonical in LEGACY_PAIRS.items():
            with self.subTest(legacy=legacy):
                self.assertEqual(taxonomy.canonical_code(legacy), canonical)
                self.assertEqual(taxonomy.classify(legacy), taxonomy.classify(canonical))
                entry = next(t for t in taxonomy.DECISION_TYPES if t.code == canonical)
                self.assertIn(legacy, entry.aliases)
        self.assertEqual(taxonomy.canonical_code("design_revision_requested"), "request_design_revision")

    def test_codes_and_aliases_are_unique_disjoint_and_closed(self):
        codes = [t.code for t in taxonomy.DECISION_TYPES]
        aliases = [a for t in taxonomy.DECISION_TYPES for a in t.aliases]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertEqual(len(aliases), len(set(aliases)))
        self.assertEqual(set(codes) & set(aliases), set())
        categories = {c for c, _ in taxonomy.CATEGORIES}
        self.assertEqual(categories, {"human", "gate", "lifecycle", "verification", "audit", "system"})
        self.assertEqual(taxonomy.IMPORTANCES, ("routine", "key", "attention"))
        for t in taxonomy.DECISION_TYPES:
            with self.subTest(code=t.code):
                self.assertIn(t.category, categories)
                self.assertIn(t.importance, taxonomy.IMPORTANCES)
                self.assertTrue(t.label.strip() and t.label[0].isupper(), t.label)
                self.assertEqual(t.code, t.code.strip().lower())
        seeded = {"change_gate", "spawn_verify", "spawn_build", "mechanical_verify", "verify_panel_consensus",
                  "bootstrap_verify", "land_change", "harness_audit", "start_workstream", "workstream_completed",
                  "spawn_design", "countersign_rejection", "approve_design", "request_design_revision",
                  "escaped_regression", "archive_workstream", "publish_change", "restack_change", "close_change",
                  "note", "correction", "accept_risk"}
        self.assertEqual(seeded - set(codes), set())

    def test_a_duplicate_claim_fails_at_index_time(self):
        dup = (taxonomy.DecisionType("a", "A", "human", "key", ("b",)), taxonomy.DecisionType("b", "B", "human", "key"))
        with self.assertRaisesRegex(ValueError, "'b' is claimed by both 'a' and 'b'"):
            taxonomy._index(dup)
        with self.assertRaises(ValueError):
            taxonomy._index((taxonomy.DecisionType("a", "A", "human", "key"),) * 2)
        self.assertEqual(set(taxonomy._index(taxonomy.DECISION_TYPES)),
                         {c for t in taxonomy.DECISION_TYPES for c in (t.code, *t.aliases)})

    def test_registered_classification_and_normalization(self):
        C = taxonomy.Classification
        self.assertEqual(taxonomy.classify("change_gate"), C("change_gate", "Change gate check", "gate", "routine"))
        self.assertEqual(taxonomy.classify("  PR_Gate ", "human"), C("change_gate", "Change gate check", "gate",
                                                                    "routine"))
        self.assertEqual(taxonomy.classify("merge_pr"), C("land_change", "Change landed", "gate", "key"))
        self.assertEqual(taxonomy.classify("escaped_regression"),
                         C("escaped_regression", "Escaped regression", "audit", "attention"))
        self.assertEqual(taxonomy.classify("override_gate"), C("override_gate", "Gate override", "human", "attention"))
        self.assertEqual(taxonomy.canonical_code(" Custom_Code "), "custom_code")
        for bad in (None, 3, b"note"):
            with self.subTest(bad=bad), self.assertRaises(TypeError):
                taxonomy.classify(bad)  # type: ignore[arg-type]

    def test_unknown_codes_are_humanized_and_sorted_by_actor(self):
        C = taxonomy.Classification
        for actor in ("human", "cli", " Human "):
            with self.subTest(actor=actor):
                self.assertEqual(taxonomy.classify("pivot_scope", actor), C("pivot_scope", "Pivot scope", "human", "key"))
        for actor in (None, "orchestrator", "worker", "", 7):
            with self.subTest(actor=actor):
                self.assertEqual(taxonomy.classify("pivot_scope", actor),  # type: ignore[arg-type]
                                 C("pivot_scope", "Pivot scope", "system", "routine"))
        self.assertEqual(taxonomy.classify("override_retry_budget", "orchestrator"),
                         C("override_retry_budget", "Override retry budget", "human", "attention"))
        self.assertEqual(taxonomy.classify("", "human"), C("", "Unknown", "human", "key"))

    def test_decision_kind_evidence_governs_attention(self):
        C = taxonomy.Classification
        self.assertEqual(taxonomy.classify("weird", "orchestrator", {"decision_kind": "override"}),
                         C("weird", "Weird", "human", "attention"))
        self.assertEqual(taxonomy.classify("accept_risk", "human", {"decision_kind": "note"}),
                         C("accept_risk", "Risk accepted", "human", "key"))
        self.assertEqual(taxonomy.classify("override_x", "human", {"decision_kind": "correction"}),
                         C("override_x", "Override x", "human", "key"))
        self.assertEqual(taxonomy.classify("change_gate", "bot", {"decision_kind": "correction"}),
                         C("change_gate", "Change gate check", "human", "routine"))
        self.assertEqual(taxonomy.classify("note", "human", {"decision_kind": "note"}),
                         C("note", "Note", "human", "routine"))
        for evidence in (None, {}, {"decision_kind": "other"}, ["decision_kind"], {"kind": "override"}):
            with self.subTest(evidence=evidence):
                self.assertEqual(taxonomy.classify("change_gate", "bot", evidence),  # type: ignore[arg-type]
                                 C("change_gate", "Change gate check", "gate", "routine"))

    def test_humanize_and_results(self):
        self.assertEqual(taxonomy.humanize("dead_worker"), "Dead worker")
        self.assertEqual(taxonomy.humanize("__stop__the_line_"), "Stop the line")
        self.assertEqual(taxonomy.humanize(""), "Unknown")
        self.assertEqual(taxonomy.humanize("_"), "Unknown")
        self.assertEqual(taxonomy.classify_result("PASS "), ("Pass", "ok"))
        self.assertEqual(taxonomy.classify_result("reject"), ("Reject", "bad"))
        self.assertEqual(taxonomy.classify_result("inconclusive"), ("Inconclusive", "warn"))
        self.assertEqual(taxonomy.classify_result("spawned"), ("Spawned", "info"))
        self.assertEqual(taxonomy.classify_result("skipped"), ("Skipped", "muted"))
        self.assertEqual(taxonomy.classify_result("brand_new"), ("Brand new", "muted"))
        for empty in ("", "  ", None, 5):
            with self.subTest(empty=empty):
                self.assertEqual(taxonomy.classify_result(empty), ("No result", "muted"))
        self.assertEqual(set(dict(taxonomy.RESULTS).values()), set(taxonomy.TONES))
        self.assertEqual(taxonomy.TONES, ("ok", "bad", "warn", "info", "muted"))
        for code in ("pass", "reject", "fail", "inconclusive", "blocked", "ready", "spawned", "merged", "approved",
                     "refused", "escalated"):
            self.assertIn(code, dict(taxonomy.RESULTS))

    def test_payload_closed_lists_and_content_version(self):
        payload = taxonomy.taxonomy_payload()
        self.assertEqual(list(payload), ["version", "decision_types", "results", "categories", "stages",
                                         "workstream_statuses", "inbox_kinds"])

        def pairs(key: str) -> list[tuple[str, str]]:
            return [(e["code"], e["label"]) for e in payload[key]]

        self.assertEqual(pairs("stages"), [
            ("define_design", "Define/Design"), ("build", "Build"), ("mechanical_verification", "Mechanical Verification"),
            ("ai_verification", "AI Verification"), ("merge_gate", "Merge Gate")])
        self.assertEqual(pairs("workstream_statuses"), [("needs_you", "Needs you"), ("attention", "Attention"),
                                                        ("in_progress", "In progress"), ("waiting", "Waiting"),
                                                        ("done", "Done")])
        self.assertEqual([c for c, _ in pairs("inbox_kinds")], [
            "land_change", "approve_design", "approve_harness", "reply_blocked", "review_rejection", "publish_change",
            "audit_finding"])
        self.assertEqual(pairs("categories"), list(taxonomy.CATEGORIES))
        self.assertEqual(payload["decision_types"][0], {"code": "change_gate", "label": "Change gate check",
                                                        "category": "gate", "importance": "routine",
                                                        "aliases": ["pr_gate"]})
        self.assertEqual(len(payload["decision_types"]), len(taxonomy.DECISION_TYPES))
        self.assertEqual(payload["results"][0], {"code": "pass", "label": "Pass", "tone": "ok"})
        self.assertEqual([r["code"] for r in payload["results"]], [c for c, _ in taxonomy.RESULTS])
        body = {k: v for k, v in payload.items() if k != "version"}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(payload["version"], digest[:16])
        self.assertEqual(taxonomy.taxonomy_payload(), payload)
        _schemas().TaxonomyResponse.model_validate(payload)


# --- ActionV2 builders (pure) ---------------------------------------------------------------------------------

SHA = "a" * 40


def _all_actions(**disabled: Any) -> list[dict[str, Any]]:
    return [
        actions.land_change_action(repo="acme", change_id=7, expected_head_sha=SHA, method="squash", workstream="ws-a",
                            **disabled),
        actions.publish_change_action(repo="acme", branch="feat", expected_head_sha=SHA, title="Feat", **disabled),
        actions.countersign_action(repo="acme", change_id=7, expected_head_sha=SHA, verify_card_ids=["t_1"], **disabled),
        actions.revoke_countersign_action(repo="acme", change_id=7, countersign_id="d_1", **disabled),
        actions.approve_design_action(workstream="ws-a", card_id="t_d", **disabled),
        actions.request_design_revision_action(workstream="ws-a", **disabled),
        actions.approve_harness_action(slug="acme", expected_digest="f" * 64, **disabled),
        actions.revoke_harness_action(slug="acme", **disabled),
        actions.add_evidence_action(supersedes_id="d_9", phase="build", **disabled),
    ]


class TestActions(unittest.TestCase):
    def test_every_builder_validates_and_targets_a_route_accepting_its_body(self):
        api, _ = _client()
        routes = {(m, r.path.removeprefix(API)) for r in api.router.routes for m in getattr(r, "methods", ())}
        allowed = {"/land-change": api._LAND_FIELDS, "/publish-change": api._PUBLISH_FIELDS,
                   "/countersign": api._COUNTERSIGN_FIELDS, "/trail/decisions": api._HUMAN_DECISION_FIELDS,
                   "/repos/acme/harness/approve": ("confirmed", "expected_digest", "revoke")}
        built = _all_actions()
        self.assertEqual([a["kind"] for a in built], list(actions.ACTION_KINDS))
        for act in built:
            with self.subTest(kind=act["kind"]):
                _schemas().ActionV2.model_validate(act)
                self.assertEqual((act["enabled"], act["disabled_reason"], act["method"]), (True, None, "POST"))
                self.assertIn(act["confirmation"], actions.CONFIRMATIONS)
                if act["kind"] == "add_evidence":
                    self.assertEqual(act["endpoint"], "/v2/trail/decisions")
                    continue
                path = act["endpoint"].replace("/repos/acme/", "/repos/{slug}/")
                self.assertIn(("POST", path), routes)
                body = {**act["pins"], **{i["name"]: "x" for i in act["inputs"]}, "confirmed": True}
                self.assertEqual(set(body) - set(allowed[act["endpoint"]]), set())
        land = built[0]
        self.assertEqual(land["pins"], {"repo": "acme", "change_id": 7, "expected_head_sha": SHA, "method": "squash",
                                        "workstream": "ws-a"})
        self.assertEqual((land["confirmation"], land["inputs"]), ("hold_or_sha", []))
        self.assertIn("aaaaaaaaaaaa (squash)", land["consequence_label"])
        self.assertNotIn("base_branch", built[1]["pins"])
        self.assertEqual(built[2]["inputs"], [{"name": "why", "label": "Why", "type": "multiline", "required": True,
                                               "max_length": 4000}])
        self.assertEqual(built[4]["pins"], {"decision": "approve_design", "phase": "design", "workstream": "ws-a",
                                            "card_id": "t_d"})
        self.assertEqual(built[7]["pins"], {"revoke": True})
        self.assertEqual(built[8]["pins"], {"kind": "correction", "phase": "build", "supersedes_id": "d_9"})

    def test_disabled_actions_carry_a_reason_and_bad_facts_fail(self):
        for act in _all_actions(disabled_reason="Retry 2 of 4 is running"):
            with self.subTest(kind=act["kind"]):
                self.assertEqual((act["enabled"], act["disabled_reason"]), (False, "Retry 2 of 4 is running"))
                _schemas().ActionV2.model_validate(act)
        with self.assertRaisesRegex(ValueError, "non-blank"):
            actions.revoke_harness_action(slug="acme", disabled_reason="  ")
        with self.assertRaisesRegex(ValueError, "confirmation"):
            actions.action("k", "K", "c", "/x", pins={}, confirmation="maybe")
        for name in ("repo", "confirmed"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "shadow"):
                actions.action("k", "K", "c", "/x", pins={"repo": "a"}, inputs=[actions.text_input(name, "N")])
        for slug in ("../etc", "a/b", "", ".hidden", "a..b", "x" * 200, None):
            with self.subTest(slug=slug), self.assertRaises(ValueError):
                actions.approve_harness_action(slug=slug, expected_digest="f" * 64)  # type: ignore[arg-type]

    def test_an_approve_design_action_posts_as_built(self):
        act = actions.approve_design_action(workstream="ws-a")
        with isolated_hermes_home():
            _, client = _client()
            res = client.post(f"{API}{act['endpoint']}", json={**act["pins"], "why": "Looks right", "confirmed": True})
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(res.json()["decision"]["decision"], "approve_design")


class TestV2Schemas(unittest.TestCase):
    def test_strict_models_reject_inconsistent_payloads(self):
        from pydantic import ValidationError

        s = _schemas()
        good = actions.land_change_action(repo="a", change_id=1, expected_head_sha=SHA, method="merge")
        bad = [
            {**good, "enabled": False},
            {**good, "disabled_reason": "no"},
            {**good, "endpoint": "https://evil.example/x"},
            {**good, "endpoint": "/a/../b"},
            {**good, "method": "GET"},
            {**good, "confirmation": "later"},
            {**good, "extra": 1},
            {**good, "pins": {"confirmed": True}},
            {**good, "inputs": [actions.text_input("repo", "Repo")]},
            {**good, "inputs": [actions.text_input("why", "W"), actions.text_input("why", "W")]},
            {**good, "inputs": [{**actions.text_input("why", "W"), "max_length": 0}]},
            {**good, "inputs": [{**actions.text_input("why", "W"), "required": 1}]},
            {**good, "label": " "},
        ]
        for payload in bad:
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                s.ActionV2.model_validate(payload)
        events = [{"seq": 2, "entity": "trail", "id": "*", "version": "v"}, {"seq": 2, "entity": "x", "id": "*",
                                                                             "version": "v"}]
        for payload in ({"cursor": "c", "reset": False, "events": events},
                        {"cursor": "c", "reset": True, "events": events[:1]},
                        {"cursor": "c", "reset": False, "events": [{**events[0], "seq": True}]}):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                s.EventsResponse.model_validate(payload)
        tax = taxonomy.taxonomy_payload()
        clash = {**tax, "decision_types": [*tax["decision_types"], {**tax["decision_types"][1], "aliases": ["note"]}]}
        with self.assertRaises(ValidationError):
            s.TaxonomyResponse.model_validate(clash)
        with self.assertRaises(ValidationError):
            s.V2Error.model_validate({"detail": {"code": "teapot", "message": "x"}})
        for name in ("ActionV2", "ActionInputV2", "V2Error", "TaxonomyResponse", "EventsResponse", "ChangeEvent"):
            self.assertIn(name, s.__all__)
        generated = (PLUGIN_ROOT / "src/desktop/types/api.generated.ts").read_text(encoding="utf-8")
        for name in ("ActionV2", "ActionInputV2", "V2Error", "TaxonomyResponse", "EventsResponse"):
            self.assertIn(f"export interface {name} {{", generated)


# --- watermark, cursor codec, memo ----------------------------------------------------------------------------


def _mark(k: int = 3, t: int = 4) -> watermark.Watermark:
    return watermark.Watermark(k, t, (("a", "0"), ("c", "1" * 16), ("g", "0"), ("r", "abcdef0123456789")))


def _raw_cursor(body: Any) -> str:
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class TestCursorCodec(unittest.TestCase):
    def test_round_trip_is_canonical(self):
        mark = _mark()
        text = watermark.encode_cursor(mark)
        self.assertRegex(text, r"\A[A-Za-z0-9_-]+\Z")
        self.assertEqual(watermark.decode_cursor(text), mark)
        decoded = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
        self.assertEqual(decoded, {"v": 1, "k": 3, "t": 4, "f": dict(mark.f)})

    def test_strict_decode_rejects_every_malformed_or_tampered_cursor(self):
        good = watermark.encode_cursor(_mark())
        f = dict(_mark().f)
        body = {"v": 1, "k": 3, "t": 4, "f": f}
        cases = [
            None, 7, "", "x" * 513, good + "=", good.replace("_", "/") + "+", "not base64!", good[:-2],
            good[:-1] + ("A" if good[-1] != "A" else "B"),
            base64.urlsafe_b64encode(b"\xff\xfe").decode().rstrip("="),
            _raw_cursor([1, 2]), _raw_cursor({**body, "v": 2}), _raw_cursor({**body, "v": True}),
            _raw_cursor({k: v for k, v in body.items() if k != "t"}), _raw_cursor({**body, "x": 1}),
            _raw_cursor({**body, "k": -1}), _raw_cursor({**body, "k": True}), _raw_cursor({**body, "t": 1.0}),
            _raw_cursor({**body, "k": 2**63}), _raw_cursor({**body, "f": {**f, "z": "0"}}),
            _raw_cursor({**body, "f": {k: v for k, v in f.items() if k != "a"}}),
            _raw_cursor({**body, "f": {**f, "c": "XYZ"}}), _raw_cursor({**body, "f": {**f, "c": 0}}),
            _raw_cursor({**body, "f": []}),
            base64.urlsafe_b64encode(json.dumps(body, sort_keys=True).encode()).decode().rstrip("="),
            base64.urlsafe_b64encode(b'{"f":{},"k":1,"k":1,"t":1,"v":1}').decode().rstrip("="),
            base64.urlsafe_b64encode(b"[" * 5000 + b"]" * 5000).decode().rstrip("=")[:512],
        ]
        for text in cases:
            with self.subTest(text=text if not isinstance(text, str) else text[:40]), self.assertRaises(ValueError):
                watermark.decode_cursor(text)
        self.assertEqual(watermark.decode_cursor(_raw_cursor({**body, "k": 2**63 - 1})).k, 2**63 - 1)


class TestMemo(unittest.TestCase):
    def setUp(self):
        memo.clear()
        self.addCleanup(memo.clear)

    def test_hits_recompute_on_new_version_and_evicts_lru(self):
        calls: list[str] = []

        def compute(tag: str) -> Any:
            return lambda: calls.append(tag) or tag

        self.assertEqual(memo.get_or_compute("ws", "v1", compute("a")), "a")
        self.assertEqual(memo.get_or_compute("ws", "v1", compute("b")), "a")
        self.assertEqual(memo.get_or_compute("ws", "v2", compute("c")), "c")
        self.assertEqual(calls, ["a", "c"])
        with mock.patch.object(memo, "MAX_ENTRIES", 2):
            memo.get_or_compute("x", 1, lambda: "x")
            memo.get_or_compute("ws", "v2", compute("unused"))  # touch: x is now least recent
            memo.get_or_compute("y", 1, lambda: "y")
            self.assertEqual(memo.size(), 2)
            self.assertEqual(memo.get_or_compute("x", 1, lambda: "x2"), "x2")
            self.assertEqual(memo.get_or_compute("y", 1, lambda: "y2"), "y")
        self.assertEqual(memo.MAX_ENTRIES, 512)

    def test_exceptions_store_nothing_and_threads_share_one_bounded_cache(self):
        with self.assertRaises(KeyError):
            memo.get_or_compute("k", 1, lambda: {}["missing"])
        self.assertEqual(memo.size(), 0)

        def worker(n: int) -> None:
            for i in range(200):
                memo.get_or_compute(f"k{(n * 200 + i) % 700}", 1, lambda value=i: value)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(memo.size(), memo.MAX_ENTRIES)


class TestWatermark(unittest.TestCase):
    def test_empty_home_reads_zero_without_creating_anything(self):
        with isolated_hermes_home() as home:
            before = sorted(p.name for p in home.rglob("*"))
            mark = watermark.read_watermark()
            self.assertEqual((mark.k, mark.t, mark.fingerprints()), (0, 0, dict.fromkeys(watermark.FINGERPRINT_KEYS,
                                                                                          "0")))
            self.assertEqual(sorted(p.name for p in home.rglob("*")), before)

    def test_each_source_moves_only_its_component(self):
        with isolated_hermes_home() as home:
            _, client = _client()
            _card(home, "t_1", "ws-a")
            m1 = watermark.read_watermark()
            self.assertGreater(m1.k, 0)
            _event(home, "t_1", "heartbeat")
            self.assertEqual(watermark.read_watermark(), m1)
            _decide(client)
            m2 = watermark.read_watermark()
            self.assertEqual((m2.k, m2.t, m2.f), (m1.k, 1, m1.f))
            data = home / "plugin-data" / "factonio"
            for key, path in (("g", data / "pr-gates" / "acme__1.json"), ("r", data / "repos.json"),
                              ("a", data / "harness_approvals.json"), ("c", home / "config.yaml")):
                with self.subTest(source=key):
                    before = watermark.read_watermark()
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(f"{key}-{time.time_ns()}", encoding="utf-8")
                    after = watermark.read_watermark()
                    changed = {k for k in watermark.FINGERPRINT_KEYS
                               if before.fingerprints()[k] != after.fingerprints()[k]}
                    self.assertEqual(changed, {key})
                    self.assertNotEqual(before.token(), after.token())

    def test_workstream_versions(self):
        with isolated_hermes_home() as home:
            _, client = _client()
            _card(home, "t_1", "ws-a")
            _card(home, "t_2", "ws-b")
            _event(home, "t_1", "heartbeat")
            _decide(client, "ws-b")
            with watermark.open_kanban() as kconn, watermark.open_trail() as tconn:
                self.assertEqual(watermark.workstream_versions(kconn, ["ws-a", "ws-b", "ws-z", "ws-a"]),
                                 {"ws-a": "k1", "ws-b": "k2", "ws-z": "k0"})
                self.assertEqual(watermark.workstream_versions(kconn, ["ws-a", "ws-b"], trail_conn=tconn),
                                 {"ws-a": "k1.t0", "ws-b": "k2.t1"})
                self.assertEqual(watermark.workstream_versions(kconn, []), {})
            self.assertEqual(watermark.workstream_versions(None, ["ws-a"]), {"ws-a": "k0"})

    def test_unreadable_stores_fail_closed_without_naming_paths(self):
        with isolated_hermes_home() as home:
            (home / "kanban.db").write_bytes(b"not a database" * 100)
            with self.assertRaises(watermark.StoreUnavailableError) as ctx:
                watermark.read_watermark()
            self.assertNotIn(str(home), str(ctx.exception))
        with isolated_hermes_home() as home:
            (home / "plugin-data" / "factonio" / "trail.db").mkdir(parents=True)
            with self.assertRaises(watermark.StoreUnavailableError):
                watermark.read_watermark()


# --- routes ---------------------------------------------------------------------------------------------------


class TestV2Routes(unittest.TestCase):
    def _get(self, client: Any, path: str, **kw: Any) -> Any:
        return client.get(f"{API}{path}", **kw)

    def test_taxonomy_route_serves_the_validated_payload(self):
        with isolated_hermes_home():
            _, client = _client()
            res = self._get(client, "/v2/meta/taxonomy", params={"profile": "factonio"})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(res.json(), taxonomy.taxonomy_payload())
            bad = self._get(client, "/v2/meta/taxonomy", params={"x": "1"})
        self.assertEqual((bad.status_code, bad.json()["detail"]["code"]), (422, "invalid_request"))

    def test_cursor_etag_304_and_change_events(self):
        with isolated_hermes_home() as home:
            _, client = _client()
            first = self._get(client, "/v2/events")
            self.assertEqual(first.status_code, 200)
            body = first.json()
            self.assertEqual((body["reset"], body["events"]), (False, []))
            cursor = body["cursor"]
            self.assertEqual(first.headers["etag"], f'"{cursor}"')
            for tag in (f'"{cursor}"', f'W/"{cursor}"', f'"other", "{cursor}"'):
                with self.subTest(tag=tag):
                    res = self._get(client, "/v2/events", params={"since": cursor}, headers={"If-None-Match": tag})
                    self.assertEqual((res.status_code, res.content, res.headers["etag"]), (304, b"", f'"{cursor}"'))
            self.assertEqual(self._get(client, "/v2/events", headers={"If-None-Match": f'"{cursor}"'}).status_code,
                             304)
            stale = self._get(client, "/v2/events", params={"since": cursor}, headers={"If-None-Match": '"nope"'})
            self.assertEqual((stale.status_code, stale.json()["events"]), (200, []))

            _decide(client, "ws-a")
            res = self._get(client, "/v2/events", params={"since": cursor}, headers={"If-None-Match": f'"{cursor}"'})
            self.assertEqual(res.status_code, 200)
            events = res.json()["events"]
            self.assertEqual([(e["entity"], e["id"]) for e in events], [
                ("workstream", "ws-a"), ("trail", "*"), ("inbox", "*"), ("insights", "*"), ("status", "*")])
            self.assertEqual([e["seq"] for e in events], [1, 2, 3, 4, 5])
            self.assertEqual(events[0]["version"], "k0.t1")
            cursor = res.json()["cursor"]

            _card(home, "t_1", "ws-b")
            res = self._get(client, "/v2/events", params={"since": cursor})
            self.assertEqual([(e["entity"], e["id"]) for e in res.json()["events"]], [
                ("workstream", "ws-b"), ("inbox", "*"), ("insights", "*"), ("status", "*")])
            cursor = res.json()["cursor"]
            _event(home, "t_1", "heartbeat")
            res = self._get(client, "/v2/events", params={"since": cursor})
            self.assertEqual((res.json()["events"], res.json()["cursor"]), ([], cursor))

            gates = home / "plugin-data" / "factonio" / "pr-gates"
            gates.mkdir(parents=True, exist_ok=True)
            (gates / "acme__1.json").write_text("{}", encoding="utf-8")
            res = self._get(client, "/v2/events", params={"since": cursor})
            self.assertEqual([(e["entity"], e["id"]) for e in res.json()["events"]], [
                ("workstream", "*"), ("inbox", "*"), ("status", "*")])

    def test_barrier_tainted_and_path_like_workstreams_never_leave(self):
        with isolated_hermes_home() as home:
            _, client = _client()
            cursor = self._get(client, "/v2/events").json()["cursor"]
            for i, ws in enumerate(("Hold-Out-x", "a/b", "../up", str(home), "", None)):
                _card(home, f"t_{i}", ws)
            res = self._get(client, "/v2/events", params={"since": cursor})
        self.assertEqual([(e["entity"], e["id"]) for e in res.json()["events"]],
                         [("inbox", "*"), ("insights", "*"), ("status", "*")])
        self.assertNotIn(str(home), res.text)
        self.assertNotIn("/home/", res.text)

    def test_long_poll_returns_on_change_or_after_wait(self):
        with isolated_hermes_home():
            _, client = _client()
            cursor = self._get(client, "/v2/events").json()["cursor"]
            start = time.monotonic()
            res = self._get(client, "/v2/events", params={"since": cursor, "wait": "1"})
            self.assertGreaterEqual(time.monotonic() - start, 0.9)
            self.assertEqual((res.status_code, res.json()["events"]), (200, []))
            res = self._get(client, "/v2/events", params={"since": cursor, "wait": "1"},
                            headers={"If-None-Match": f'"{cursor}"'})
            self.assertEqual(res.status_code, 304)
            timer = threading.Timer(0.6, _decide, args=(client,))
            start = time.monotonic()
            timer.start()
            try:
                res = self._get(client, "/v2/events", params={"since": cursor, "wait": "10"})
            finally:
                timer.join()
            elapsed = time.monotonic() - start
        self.assertLess(elapsed, 2.5)
        self.assertIn(("trail", "*"), [(e["entity"], e["id"]) for e in res.json()["events"]])

    def test_invalid_requests_use_the_v2_envelope(self):
        with isolated_hermes_home():
            api, client = _client()
            cursor = self._get(client, "/v2/events").json()["cursor"]
            cases: list[Any] = [{"wait": w} for w in ("26", "-1", "1.5", "01", "abc", "", " 1", "1e1")]
            cases += [{"since": s} for s in ("", "garbage!", cursor[:-1] + ("A" if cursor[-1] != "A" else "B"))]
            cases += [{"limit": "5"}, [("since", cursor), ("since", cursor)], [("wait", "1"), ("wait", "1")]]
            for params in cases:
                with self.subTest(params=params):
                    res = self._get(client, "/v2/events", params=params)
                    self.assertEqual(res.status_code, 422, res.text)
                    self.assertEqual(set(res.json()), {"detail"})
                    self.assertEqual(res.json()["detail"]["code"], "invalid_request")
                    api._schemas.V2Error.model_validate(res.json())
            self.assertEqual(self._get(client, "/v2/events", params={"wait": "0"}).status_code, 200)

    def test_cursor_from_an_older_store_lineage_resets(self):
        with isolated_hermes_home():
            _, client = _client()
            _decide(client)
            _decide(client)
            old = self._get(client, "/v2/events").json()["cursor"]
        with isolated_hermes_home():
            _, client = _client()
            _decide(client)
            res = self._get(client, "/v2/events", params={"since": old})
            current = self._get(client, "/v2/events").json()["cursor"]
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"cursor": current, "reset": True, "events": []})

    def test_unreadable_store_is_503_store_unavailable(self):
        with isolated_hermes_home() as home:
            _, client = _client()
            cursor = self._get(client, "/v2/events").json()["cursor"]
            (home / "kanban.db").write_bytes(b"\x00garbage" * 512)
            for params in ({}, {"since": cursor}):
                with self.subTest(params=params):
                    res = self._get(client, "/v2/events", params=params)
                    self.assertEqual(res.status_code, 503)
                    self.assertEqual(res.json()["detail"]["code"], "store_unavailable")
                    self.assertNotIn(str(home), res.text)

    def test_v2_gets_write_nothing_spawn_nothing_and_kick_nothing(self):
        with isolated_hermes_home() as home:
            api, client = _client()
            _card(home, "t_1", "ws-a")
            _decide(client)
            data = home / "plugin-data" / "factonio"
            (data / "pr-gates").mkdir(parents=True, exist_ok=True)
            (data / "pr-gates" / "acme__1.json").write_text("{}", encoding="utf-8")
            (data / "repos.json").write_text("{}", encoding="utf-8")
            (data / "harness_approvals.json").write_text('{"approvals": {}}', encoding="utf-8")
            before, threads = _snapshot(home), {t.ident for t in threading.enumerate()}
            boom = mock.Mock(side_effect=AssertionError("side effect on a /v2 GET"))
            with mock.patch("subprocess.Popen", boom), mock.patch.object(api, "_kick_summary_drainer", boom), \
                    mock.patch.object(api, "_kick_gate_refresh", boom), \
                    mock.patch.object(api._repos, "kick_gate_refresh_if_due", boom):
                cursor = self._get(client, "/v2/events").json()["cursor"]
                for _ in range(3):
                    self.assertEqual(self._get(client, "/v2/events", params={"since": cursor}).status_code, 200)
                    self.assertEqual(self._get(client, "/v2/meta/taxonomy").status_code, 200)
            after = _snapshot(home)
            # SQLite's own -wal / -shm sidecars may be reclaimed on close; every data file stays byte-identical.
            self.assertEqual({k for k in set(before) | set(after) if before.get(k) != after.get(k)
                              and not k.endswith(("-wal", "-shm"))}, set())
            self.assertIn("plugin-data/factonio/trail.db", after)
            self.assertEqual({t.ident for t in threading.enumerate()} - threads, set())
            boom.assert_not_called()


if __name__ == "__main__":
    unittest.main()
