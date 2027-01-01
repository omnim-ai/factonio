"""Regression tests: a published local branch promotes to its Change, and public trail reads never leak host paths.

Public boundaries only (`GET /api/plugins/factonio/cards`, `GET /api/plugins/factonio/workstreams`,
`GET /api/plugins/factonio/trail`, `GET /api/plugins/factonio/trail/{decision_id}`) against isolated
`kanban.db`, `ledger.db` and `repos.json` fixtures:

1. A locally verified Build (`publish_policy: ask`) with a non-superseded `publish_change` row
   (``result="published"``) at its exact ``(repo, branch, head_sha)`` promotes to ``pr:<repo>#<change_id>``:
   no ``Ready to publish`` badge, a numbered ``pr`` / forge-neutral ``change`` on the card, and the
   ``publish_change`` row in the workstream's ``governing_trail``. A row at a different head never promotes.
2. A historical ``spawn_verify`` row whose evidence carries an absolute host path (``acceptance_path``) is
   served by ``GET /v2/trail`` and ``GET /trail/{id}`` without any host filesystem path, while its safe
   evidence keys survive.
"""

from __future__ import annotations

import importlib.util
import json
import time
import unittest
from pathlib import Path
from typing import Any

from tests._env import PLUGIN_ROOT, isolated_hermes_home

REPO = "acme/api"
WS = "ws-publish-promote"
SESSION = "sess_publish_promote"
BRANCH = "feat/publish-promote"
SHA = "a" * 40
OTHER_SHA = "b" * 40
CHANGE_ID = 42


def _load_plugin_api(name: str):
    spec = importlib.util.spec_from_file_location(name, PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _client(mod):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(mod.router, prefix="/api/plugins/factonio")
    return TestClient(app)


def _register(home: Path) -> None:
    from factonio.repos import add_repo

    local = home / "dev" / "api"
    (local / ".git").mkdir(parents=True, exist_ok=True)
    add_repo(REPO, local_path=str(local), clone=False, inspect_remote=False)


def _stamp(skill: str) -> str:
    return (f"## Factonio {skill} Card\n- Repository: `{REPO}`\n"
            f"- Local branch target: `{BRANCH}` (base=`main`, head=`{SHA}`)\n"
            "- Change: none (unpublished local branch; publish later with `factonio_publish_change`)\n")


def _insert_verified_local_unit(db_path: Path) -> None:
    """One done local Build at ``SHA`` plus passing Code Check / Behavior Check lanes stamped on that head."""
    from hermes_cli.kanban_db_connect import connect_closing

    now_ts = time.time()
    rows: list[dict[str, Any]] = [
        {"id": "t_pub_build", "title": "[build] Publish promote", "skill": "factonio:build", "offset": 0, "body": "",
         "meta": {"repo": REPO, "branch": BRANCH, "base_branch": "main", "head_sha": SHA}},
        {"id": "t_pub_code", "title": "[verify:code] feat/publish-promote", "skill": "factonio:verify-code",
         "offset": 10, "body": _stamp("Code Check"), "meta": {"verdict": "pass"}},
        {"id": "t_pub_beh", "title": "[verify:behavior] feat/publish-promote", "skill": "factonio:verify-behavior",
         "offset": 11, "body": _stamp("Behavior Check"), "meta": {"verdict": "pass"}},
    ]
    with connect_closing(db_path=db_path) as conn:
        for row in rows:
            created = now_ts - 1000 + row["offset"]
            conn.execute(
                "INSERT INTO tasks (id, title, assignee, status, tenant, session_id, skills, created_at,"
                " started_at, completed_at, body) VALUES (?, ?, 'factonio', 'done', ?, ?, ?, ?, ?, ?, ?)",
                (row["id"], row["title"], WS, SESSION, json.dumps([row["skill"]]), created, created, created + 5,
                 row["body"]),
            )
            conn.execute(
                "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata)"
                " VALUES (?, 'factonio', 'completed', ?, ?, 'completed', ?)",
                (row["id"], created, created + 5, json.dumps(row["meta"])),
            )
        for child in ("t_pub_code", "t_pub_beh"):
            conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES ('t_pub_build', ?)", (child,))
        conn.commit()
    from tests._repo_fixtures import record_board, seed_review
    record_board(db_path, WS, REPO)
    seed_review(WS, {"code": "t_pub_code", "behavior": "t_pub_beh"}, repository=REPO, head=SHA,
                branch=BRANCH, build="t_pub_build", verdicts={"code": "pass", "behavior": "pass"})


def _publish_row(head_sha: str) -> None:
    from tests._publication import publication
    publication(
        workstream=WS,
        repo_slug="api",
        phase="publish",
        card_id="t_pub_build",
        actor="human",
        why=f"Published change {CHANGE_ID} at verified HEAD {head_sha}",
        evidence={
            "repo": REPO, "branch": BRANCH, "base_branch": "main", "head_sha": head_sha,
            "expected_head_sha": head_sha, "change_id": CHANGE_ID,
            "url": f"https://github.com/{REPO}/pull/{CHANGE_ID}", "draft": False,
            "gate": {"check": "published", "pushed": True, "created": True, "published": True},
        },
        result="published",
    )


def _units(client) -> tuple[list[dict[str, Any]], Any]:
    from tests.test_tenant_first_cards_pagination import _summaries
    r = client.get(f"/api/plugins/factonio/v2/workstreams?scope=session&session_id={SESSION}")
    assert r.status_code == 200 and WS in {w["workstream"] for w in r.json()["workstreams"]}, r.text
    entry = _summaries(SESSION)[WS]
    return entry["units"], entry["human_badge"]


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


class TestPublishPromoteAndTrailPathScrub(unittest.TestCase):

    def test_published_local_branch_promotes_to_its_change(self):
        with isolated_hermes_home() as home:
            _register(home)
            _insert_verified_local_unit(home / "kanban.db")
            client = _client(_load_plugin_api("factonio_repro_publish_promote"))

            # Precondition (passes on base): a verified, unpublished local branch asks to be published.
            units, badge = _units(client)
            self.assertEqual([(u["key"], u["kind"]) for u in units], [(f"local:{BRANCH}", "local")])
            self.assertEqual(badge, "Ready to publish")

            # A publish at a different head never promotes this target (fail closed on HEAD mismatch).
            _publish_row(OTHER_SHA)
            units, badge = _units(client)
            self.assertEqual([u["kind"] for u in units], ["local"])
            self.assertEqual(badge, "Ready to publish")

            # The exact-head publish promotes the unit to its numbered Change.
            _publish_row(SHA)
            units, badge = _units(client)
            self.assertEqual([(u["key"], u["kind"]) for u in units], [(f"pr:{REPO}#{CHANGE_ID}", "pr")])
            self.assertNotEqual(badge, "Ready to publish")

            from tests.test_watchdog_metrics_api import _cards
            body = _cards(workstream=WS)
            build = next(c for c in body["cards"] if c["id"] == "t_pub_build")
            self.assertEqual((build["pr"] or {}).get("number"), CHANGE_ID)
            self.assertEqual(build["pr"]["change_id"], CHANGE_ID)
            governing = body["workstreams"][WS]["governing_trail"] or []
            published = [d for d in governing if d.get("decision") == "publish_change" and d.get("result") == "published"]
            self.assertTrue(published, "publish_change rows missing from governing_trail")
            self.assertIn(CHANGE_ID, [d["evidence"].get("change_id") for d in published])

    def test_public_trail_reads_never_serve_host_paths(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            host_path = str(home / "plugin-data" / "factonio" / "runs" / WS / "acceptance.md")
            row = trail.log_decision(
                "spawn_verify",
                workstream=WS,
                repo_slug="api",
                phase="verify",
                card_id="t_pub_build",
                why="Spawned Code Check and Behavior Check",
                evidence={"pr_number": None, "branch": BRANCH, "head_sha": SHA, "target_mode": "local",
                          "harness_present": True, "acceptance_path": host_path},
                result="spawned",
            )
            client = _client(_load_plugin_api("factonio_repro_trail_paths"))
            listing = client.get(f"/api/plugins/factonio/v2/trail?workstream={WS}")
            self.assertEqual(listing.status_code, 200, listing.text)
            single = client.get(f"/api/plugins/factonio/trail/{row['id']}")
            self.assertEqual(single.status_code, 200, single.text)
            for payload in (listing.json(), single.json()):
                leaked = [s for s in _strings(payload) if str(home) in s or "plugin-data" in s or "/.hermes" in s]
                self.assertEqual(leaked, [], "host filesystem paths leaked over the public trail API")
            ev = single.json()["decision"]["evidence"]
            self.assertEqual((ev["branch"], ev["head_sha"], ev["target_mode"]), (BRANCH, SHA, "local"))


if __name__ == "__main__":
    unittest.main()
