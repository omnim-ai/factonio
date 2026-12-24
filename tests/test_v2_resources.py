"""`GET` / `PUT /v2/resources`: the live host pools and their owner-only, two-step replacement.

Reads and worker refusals always run. The owner's flows run only outside a Kanban worker (never by hiding one):
``FACTONIO_REQUIRE_OWNER_CLI_TESTS=1`` (set in CI) turns that skip into a failure.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional
from unittest import mock

from tests._env import WORKER_ORIGINS, isolated_hermes_home, worker_origin
from tests._harness_fixtures import harness_cli

from factonio.config.config import in_worker_context
from factonio.harness.resource_queue import ResourceError, ResourceRequest
from factonio.harness.runtime_parts import resource_slots as rs

URL = "/api/plugins/factonio/v2/resources"


def _state(home: Path) -> dict[str, tuple[int, bytes]]:
    """Every path of the plugin's stores with its mode and bytes."""
    return {str(p.relative_to(home)): (p.lstat().st_mode, p.read_bytes() if p.is_file() else b"")
            for p in (home / "plugin-data").rglob("*")}


class _Resources(unittest.TestCase):
    def setUp(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from dashboard import plugin_api

        self.home = self.enterContext(isolated_hermes_home())
        self.data = self.home / "plugin-data" / "factonio"
        self.data.mkdir(parents=True, exist_ok=True)
        app = FastAPI()
        app.include_router(plugin_api.router, prefix="/api/plugins/factonio")
        self.client = TestClient(app, raise_server_exceptions=False)

    def policy(self, **pools: int) -> Path:
        path = self.data / "resources.json"
        path.write_text(json.dumps(pools), encoding="utf-8")
        path.chmod(0o600)
        return path

    def lease(self, slots: int, name: str = "browser") -> rs.ResourceLease:
        lease = rs.enqueue(ResourceRequest(name, slots))
        self.addCleanup(lease.close)
        return lease

    def board(self) -> dict[str, Any]:
        res = self.client.get(URL)
        self.assertEqual(res.status_code, 200, res.text)
        body: dict[str, Any] = res.json()
        return body

    def assert_refused(self, res: Any, status: int, needle: str = "") -> None:
        code = {403: "forbidden", 409: "conflict", 422: "invalid_request", 503: "store_unavailable"}[status]
        self.assertEqual(res.status_code, status, res.text)
        self.assertEqual((set(res.json()), set(res.json()["detail"])), ({"detail"}, {"code", "message"}))
        self.assertEqual(res.json()["detail"]["code"], code)
        self.assertIn(needle, res.json()["detail"]["message"])
        for private in (str(self.home), "s3cret", "resource-queue", "browser.1", "Traceback"):
            self.assertNotIn(private, res.text)


class TestBoard(_Resources):
    def test_the_board_shows_every_request_and_agrees_with_the_cli(self) -> None:
        self.policy(gpu=1, browser=5, idle=2)
        first, second, big = self.lease(2), self.lease(2), self.lease(3)
        rest = [self.lease(1) for _ in range(60)]
        self.assertEqual([len(x.poll()) for x in (first, second, big, rest[0])], [2, 2, 0, 0])
        before = _state(self.home)
        body = self.board()
        self.assertEqual(set(body), {"revision", "can_edit", "name_hint", "capacity_hint", "resources"})
        self.assertEqual([p["name"] for p in body["resources"]], ["browser", "gpu", "idle"])
        self.assertEqual(body["resources"][0], {
            "name": "browser", "capacity": 5, "in_use": 4, "holders": [{"slots": 2}, {"slots": 2}],
            "waiting": [{"slots": 3, "reason": "capacity"}, *[{"slots": 1, "reason": "fifo"}] * 60]})
        self.assertEqual(body["resources"][2], {"name": "idle", "capacity": 2, "in_use": 0, "holders": [], "waiting": []})
        cli = json.loads(harness_cli()("resources", "--json")[1])["resources"]
        self.assertEqual([{k: v for k, v in p.items() if k != "holders"} for p in body["resources"]], cli)
        first.close()
        ready = self.board()
        self.assertEqual((ready["resources"][0]["holders"], ready["resources"][0]["waiting"][0]),
                         ([{"slots": 2}], {"slots": 3, "reason": "ready"}))
        self.assertEqual((ready["revision"], _state(self.home)), (body["revision"], before))

    def test_simultaneous_releases_never_show_holders_that_disagree_with_the_count(self) -> None:
        self.policy(browser=8)
        leases = [self.lease(n) for n in (1, 2, 4)]
        self.assertTrue(all(lease.poll() for lease in leases))
        probe, seen = rs._probe, []

        def releasing(queue: int, name: str, seq: int, reap: bool) -> Any:
            ticket = probe(queue, name, seq, reap)
            if not seen:
                seen.append(seq)
                leases[0].close()
                leases[1].close()
            return ticket

        with mock.patch.object(rs, "_probe", releasing):
            pool = self.board()["resources"][0]
        self.assertEqual((pool["in_use"], pool["holders"]), (4, [{"slots": 4}]))

    def test_a_host_without_pools_is_empty_and_stays_untouched(self) -> None:
        before = _state(self.home)
        empty = self.board()
        self.assertEqual((empty["resources"], bool(empty["revision"]), _state(self.home)), ([], True, before))
        self.policy()
        self.assertEqual(self.board()["revision"], empty["revision"])

    def test_only_one_ignored_profile_parameter_is_accepted(self) -> None:
        self.assertEqual(self.client.get(f"{URL}?profile=x").status_code, 200)
        for query in ("profile=x&profile=y", "s3cret=1", "name=browser"):
            self.assert_refused(self.client.get(f"{URL}?{query}"), 422)

    def test_unusable_state_is_an_error_never_a_partial_board(self) -> None:
        faults: dict[str, Callable[[], Any]] = {
            "malformed": lambda: self.policy().write_text('{"browser":"s3cret"}'),
            "duplicate": lambda: self.policy().write_text('{"browser":1,"browser":2}'),
            "writable by others": lambda: self.policy(browser=2).chmod(0o622),
            "directory": lambda: (self.data / "resources.json").mkdir(),
            "name the API redacts": lambda: self.policy(browser=2, holdout_pool=1),
        }
        for label, make in faults.items():
            path = self.data / "resources.json"
            path.unlink(missing_ok=True)
            make()
            with self.subTest(label):
                self.assert_refused(self.client.get(URL), 503)
            if path.is_dir():
                path.rmdir()
        self.policy(browser=2, gpu=1)
        self.lease(1).poll()
        (self.data / "resource-queue" / "browser.1").write_text('{"command":"s3cret"}')
        self.assert_refused(self.client.get(URL), 503)

    def test_a_broken_registry_does_not_hide_a_readable_board(self) -> None:
        self.policy(browser=2)
        (self.data / "repos.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.board()["resources"][0]["name"], "browser")


class TestOpenApi(_Resources):
    def test_the_replacement_documents_both_steps_as_its_required_json_body(self) -> None:
        spec = self.client.get("/openapi.json").json()
        operation, schemas = spec["paths"][URL]["put"], spec["components"]["schemas"]
        body = operation.get("requestBody", {})
        self.assertIs(body.get("required"), True)
        self.assertEqual(set(body["content"]), {"application/json"})
        self.assertEqual(body["content"]["application/json"]["schema"]["anyOf"],
                         [{"$ref": f"#/components/schemas/{name}"}
                          for name in ("ResourcePreviewRequest", "ResourceConfirmRequest")])
        shared = {"revision", "resources", "confirmed"}
        for name, fields, confirmed in (("ResourcePreviewRequest", shared, False),
                                        ("ResourceConfirmRequest", shared | {"preview"}, True)):
            model = schemas[name]
            self.assertEqual((set(model["properties"]), set(model["required"])), (fields, fields))
            self.assertIs(model["additionalProperties"], False)
            self.assertIs(model["properties"]["confirmed"]["const"], confirmed)
            self.assertEqual(model["properties"]["resources"]["items"], {"$ref": "#/components/schemas/ResourceLimitV2"})
        self.assertEqual(set(schemas["ResourceLimitV2"]["properties"]), {"name", "capacity"})
        self.assertNotIn("parameters", operation)
        self.assertEqual(set(operation["responses"]), {"200", "403", "409", "422", "503"})
        self.assertNotIn("requestBody", spec["paths"][URL]["get"])


class TestWorkerRefusal(_Resources):
    def test_a_worker_reads_but_every_replacement_is_refused_before_anything_is_parsed(self) -> None:
        self.policy(browser=2)
        base = self.board()["revision"]
        terms = {"revision": base, "resources": [], "confirmed": False}
        bodies = (b"", b"{", b'{"a":1,"a":2}', json.dumps(terms).encode(),
                  json.dumps({**terms, "confirmed": True, "preview": "s3cret"}).encode())
        profile = mock.patch.dict(os.environ, {"HERMES_PROFILE": "factonio"})
        origins: list[Any] = [*(worker_origin(kind) for kind in WORKER_ORIGINS), profile]
        for origin in origins:
            with origin:
                before = _state(self.home)
                self.assertIs(self.board()["can_edit"], False)
                with mock.patch.object(rs, "_open_data_dir", side_effect=AssertionError("read the pools")):
                    for body in bodies:
                        for query in ("", "?s3cret=1"):
                            res = self.client.put(URL + query, content=body, headers={"Content-Type": "application/json"})
                            self.assert_refused(res, 403, "owner-only")
                    with self.assertRaises(PermissionError):  # the write itself is guarded too
                        rs.replace_policy(mock.Mock(), lambda: None)
                self.policy().write_text("{")
                self.assert_refused(self.client.put(URL, content=bodies[-1]), 403)
                self.policy(browser=2)
                self.assertEqual(_state(self.home), before)


class TestOwnerReplacement(_Resources):
    """Outside a Kanban worker only."""

    def setUp(self) -> None:
        if in_worker_context():  # read before the isolated home, which hides the worker running this suite
            if os.environ.get("FACTONIO_REQUIRE_OWNER_CLI_TESTS") == "1":
                self.fail("FACTONIO_REQUIRE_OWNER_CLI_TESTS=1 requires running outside Kanban worker context")
            self.skipTest("the owner's replacement runs outside Kanban worker context (enforced in CI)")
        super().setUp()

    def put(self, body: Any) -> Any:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.client.put(URL, content=raw, headers={"Content-Type": "application/json"})

    def terms(self, _revision: Optional[str] = None, **pools: int) -> dict[str, Any]:
        return {"revision": _revision or self.board()["revision"], "confirmed": False,
                "resources": [{"name": n, "capacity": c} for n, c in pools.items()]}

    def proven(self, terms: dict[str, Any]) -> dict[str, Any]:
        res = self.put(terms)
        self.assertEqual(res.status_code, 200, res.text)
        return {**terms, "confirmed": True, "preview": res.json()["preview"]}

    def stored(self) -> Any:
        return json.loads((self.data / "resources.json").read_text(encoding="utf-8"))

    def assert_unchanged(self, body: Any, status: int, needle: str = "") -> None:
        before = _state(self.home)
        self.assert_refused(self.put(body), status, needle)
        self.assertEqual(_state(self.home), before)

    def test_a_reviewed_replacement_is_saved_exactly_once_and_can_clear_the_list(self) -> None:
        before = _state(self.home)
        self.assertIs(self.board()["can_edit"], True)
        terms = self.terms(gpu=1, browser=4)
        preview = self.put(terms).json()
        rows = [{"name": "browser", "capacity": 4}, {"name": "gpu", "capacity": 1}]
        self.assertTrue(preview.pop("preview"))
        self.assertEqual(preview, {"confirmed": False, "revision": terms["revision"], "resources": rows})
        self.assertEqual(_state(self.home), before)

        confirm = self.proven(terms)
        saved = self.put(confirm).json()
        self.assertEqual(saved, {"confirmed": True, "revision": self.board()["revision"], "resources": rows, "preview": None})
        path = self.data / "resources.json"
        self.assertEqual((path.read_bytes(), path.stat().st_mode & 0o777), (b'{"browser":4,"gpu":1}', 0o600))
        self.assertEqual({k: v for k, v in _state(self.home).items() if k in before}, before)
        self.assertEqual([(p["name"], p["capacity"]) for p in json.loads(harness_cli()("resources", "--json")[1])["resources"]],
                         [("browser", 4), ("gpu", 1)])
        self.assert_unchanged(confirm, 409, "changed since")

        same = self.proven(self.terms(browser=4, gpu=1))
        for _ in range(2):
            self.assertEqual(self.put(same).json()["revision"], saved["revision"])
        self.assertEqual(self.put(self.proven(self.terms())).json()["resources"], [])
        self.assertEqual((self.stored(), self.board()["resources"]), ({}, []))
        self.assert_unchanged(confirm, 409, "preview")  # the first list is back, but its old review is spent

    def test_the_first_save_creates_the_data_directory_and_a_refused_one_does_not(self) -> None:
        for path in sorted((self.home / "plugin-data").rglob("*"), reverse=True):
            path.rmdir() if path.is_dir() else path.unlink()
        (self.home / "plugin-data").rmdir()
        confirm = self.proven(self.terms(browser=1))
        self.assert_refused(self.put({**confirm, "preview": "x"}), 409)
        self.assertFalse((self.home / "plugin-data").exists())
        self.assertEqual(self.put(confirm).status_code, 200)
        self.assertEqual((self.stored(), self.data.stat().st_mode & 0o022), ({"browser": 1}, 0))

    def test_malformed_requests_change_nothing(self) -> None:
        self.policy(browser=2)
        ok = self.terms(browser=1)
        rows = b'"resources":[{"name":"a","capacity":1,"capacity":2}]'
        for body, needle in ((b"", "JSON object"), (b"{", "valid UTF-8 JSON"), (b"[]", "JSON object"),
                             (b"\xff", "valid UTF-8 JSON"), (b'{"confirmed":false,"confirmed":true}', "unique keys"),
                             (b'{"revision":"r","confirmed":false,' + rows + b"}", "unique keys"),
                             (b"[" * 100_000, "valid UTF-8 JSON"), ({**ok, "s3cret": 1}, "exactly"),
                             ({**ok, "confirmed": True}, "preview"), (self.terms(browser=0), "resources[0].capacity"),
                             ({**ok, "resources": [*ok["resources"], {"name": "S3cret", "capacity": 1}]}, "resources[1].name"),
                             ({**ok, "resources": [{"name": f"p{i:047}", "capacity": 1} for i in range(5000)]}, "too large")):
            with self.subTest(needle):
                self.assert_unchanged(body, 422, needle)
        self.assert_refused(self.client.put(URL, content=json.dumps(ok), headers={"Content-Type": "text/plain"}), 422)
        self.assert_refused(self.client.put(f"{URL}?s3cret=1", json=ok), 422)

    def test_stale_or_unproven_terms_conflict_at_both_steps(self) -> None:
        self.policy(browser=2)
        terms = self.terms(browser=3)
        confirm = self.proven(terms)
        for changed in ({"resources": [{"name": "browser", "capacity": 4}]}, {"preview": terms["revision"]},
                        {"preview": "\ud800"}):
            self.assert_unchanged({**confirm, **changed}, 409, "preview")
        self.policy(browser=2, gpu=1)  # edited by hand
        for body in (terms, confirm):
            self.assert_unchanged(body, 409, "changed since")
        (self.data / "resources.json").write_text('{ "browser" : 2 }', encoding="utf-8")
        self.assertEqual(self.put(confirm).status_code, 200)

    def test_a_pool_is_lowered_or_removed_only_after_it_drains(self) -> None:
        self.policy(browser=2, gpu=1)
        lower = self.proven(self.terms(browser=1, gpu=1))
        holder, waiter = self.lease(1), self.lease(2)
        self.assertEqual((holder.poll(), waiter.poll()), ((0,), ()))
        for body in (lower, self.terms(browser=1, gpu=1), self.terms(gpu=1)):
            self.assert_unchanged(body, 409, "Pool browser")
        holder.close()
        self.assert_unchanged(lower, 409, "Pool browser")
        self.assertEqual(self.put(self.proven(self.terms(browser=3))).status_code, 200)
        self.assertEqual(waiter.poll(), (0, 1))
        waiter.close()
        self.assertEqual(self.put(self.proven(self.terms(browser=1))).status_code, 200)
        self.assertEqual(self.lease(1).poll(), (0,))

    def test_two_owners_confirming_different_lists_cannot_both_win(self) -> None:
        self.policy(browser=2)
        bodies = [self.proven(self.terms(browser=n)) for n in (3, 4)]
        together, commit = threading.Barrier(2), rs._data_dir

        def meet(*, create: bool = False) -> Any:
            if create:  # both passed the first check: the lock alone decides
                together.wait(30)
            return commit(create=create)

        with mock.patch.object(rs, "_data_dir", meet), ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(self.put, bodies))
        self.assertEqual(sorted(r.status_code for r in replies), [200, 409])
        won = next(r.json()["resources"][0]["capacity"] for r in replies if r.status_code == 200)
        self.assertEqual(self.stored(), {"browser": won})

    def test_a_request_and_a_save_racing_for_the_lock_never_leave_a_live_request_without_its_pool(self) -> None:
        self.policy(browser=2, gpu=1)
        self.lease(1).close()
        confirm, locked = self.proven(self.terms(gpu=1)), rs._queue

        def saved_first(data: int, *, write: bool) -> Any:
            with mock.patch.object(rs, "_queue", locked):
                self.assertEqual(self.put(confirm).status_code, 200)
            return locked(data, write=write)

        with mock.patch.object(rs, "_queue", saved_first), self.assertRaisesRegex(ResourceError, "not defined"):
            rs.enqueue(ResourceRequest("browser", 1))
        self.assertEqual([p["waiting"] for p in self.board()["resources"]], [[]])

        confirm = self.proven(self.terms())
        requested, commit = [], rs._data_dir

        def requested_first(*, create: bool = False) -> Any:
            if create and not requested:
                requested.append(self.lease(1, "gpu"))
            return commit(create=create)

        with mock.patch.object(rs, "_data_dir", requested_first):
            self.assert_refused(self.put(confirm), 409, "Pool gpu")
        self.assertEqual((requested[0].poll(), self.stored()), ((0,), {"gpu": 1}))

    def test_unreadable_settings_or_registry_refuse_both_steps(self) -> None:
        self.policy(browser=2)
        terms = self.terms(browser=3)
        confirm = self.proven(terms)
        config, registry = self.home / "config.yaml", self.data / "repos.json"
        for path, text in ((config, ": : bad ["), (config, "plugins: [s3cret]"), (registry, "{"),
                           (registry, '{"acme": "s3cret"}')):
            old = path.read_bytes() if path.exists() else None
            path.write_text(text, encoding="utf-8")
            for body in (terms, confirm):
                with self.subTest(text=text, confirmed=body["confirmed"]):
                    self.assert_unchanged(body, 503)
            path.unlink() if old is None else path.write_bytes(old)
        scan = rs._settled_tickets

        def corrupted_meanwhile(queue: int) -> Any:  # reached only under the save's own lock: no queue existed before
            registry.write_text("{", encoding="utf-8")
            return scan(queue)

        with mock.patch.object(rs, "_settled_tickets", corrupted_meanwhile):
            self.assert_refused(self.put(confirm), 503)
        self.assertEqual(self.stored(), {"browser": 2})

    def test_unusable_pools_or_a_failed_save_leave_everything_as_it_was(self) -> None:
        path = self.policy(browser=2)
        confirm = self.proven(self.terms(browser=3))
        self.lease(1).close()
        for name in ("replace", "fsync"):
            with self.subTest(name), mock.patch.object(rs.os, name, side_effect=OSError(28, "No space left on device")):
                self.assert_unchanged(confirm, 503, "No space left")
        publish = rs.encode_policy

        def edited_meanwhile(pools: Any) -> bytes:
            self.policy(browser=9)
            return publish(pools)

        with mock.patch.object(rs, "encode_policy", edited_meanwhile):
            self.assert_refused(self.put(confirm), 409, "changed since")
        self.assertEqual((self.stored(), list(self.data.glob(".resources*"))), ({"browser": 9}, []))
        self.policy(browser=2)
        (self.data / "resource-queue" / "notes").touch()
        self.assert_unchanged(confirm, 503)
        (self.data / "resource-queue" / "notes").unlink()
        outside = self.home / "outside.json"
        path.rename(outside)
        path.symlink_to(outside)
        self.assert_unchanged(confirm, 503)
        self.assertEqual((path.is_symlink(), json.loads(outside.read_text())), (True, {"browser": 2}))


if __name__ == "__main__":
    unittest.main()
