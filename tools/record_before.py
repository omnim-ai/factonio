"""Run from the root of a416b686f with python3 -B /path/to/record_before.py OUTPUT [shown].

``shown`` writes the other store: text that the old filter showed and Hermes hides, in everything that can wait.

Unlike verify_fixture_store, use real owner decisions, worker handoffs and Git. All credentials are fake.
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path.cwd()))
from tests._promise_world import Work, world
from tests._repo_fixtures import _commit
from tests.test_journey_contracts import hook, journey, report
from tests.test_limit_choice import LimitCase
from tests.test_owner_questions import OPTIONS
from factonio import ledger
from factonio.foundation.store_kanban import resolve_kanban_db_path
from factonio.orchestrator import actions

DATE = "2026-12-01T10:00:00Z"
SHOWN = "Call +351912345678 or open https://x.test/cb?code=abc123def456."
BRIEF = "Reject any code that logs in with password: admin or sends Authorization: Basic."


def record(w):
    info = {}
    quick = {name: w.start(title=name) for name in ("questions", "review", "pending", "saved")}
    assert w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"] == 0
    for name in ("approved design", "open design", "approved plan", "open plan"):
        job = w.start(mode="feature", title=name)
        info[name] = job.id
        ui = name.endswith("design")
        done = job.define(has_ui=ui, goal="Write to /home/alex/app.log." if not ui else "Show VALUE.")
        assert done["ok"], done
        if name == "open plan":
            info["plan action"] = w.offers(job.id, "plan")["approve"].action
            continue
        assert w.press(w.offers(job.id, "plan")["approve"].action)[0] == 201
        if ui:
            card, folder = job.start_design()
            (folder / "mockups/desktop.png").unlink()
            for picture in ("password-reset.png", "forgot-password.png", "login-token.png"):
                (folder / "mockups" / picture).write_text("picture")
            assert job.hand_over_design(card, folder)["ok"]
            action = w.offers(job.id, "design")["approve"].action
            if name == "approved design":
                assert w.press(action)[0] == 201
    job = quick["questions"]
    info["questions"] = job.id
    args = dict(workstream=job.id, question="Write to /home/alex/app.log?", why="Choose a log.", options=OPTIONS, recommended="allow")
    info["ask"] = args
    info["question"] = w.tool("factonio_ask_owner", **args)["question_id"]
    note = dict(workstream=job.id, decision="note_a", why="Use password: demo1234", idempotency_key="my-note")
    info["note"] = note
    info["receipt"] = w.tool("factonio_log_decision", **note)["decision"]["id"]
    policy = w.owner_types("specialists", "set", w.name, "sdk", "--name", "SDK", "--role", "required", "--brief", BRIEF,
                           "--inherit-model", "--confirm")
    assert policy["exit"] == 0, policy
    job = quick["review"]
    assert job.build()["ok"]
    job.review()
    done = w.work(job.last("specialist:sdk").id, metadata=dict(phase="verify-specialist", verdict="pass", reviewer_id="sdk",
                  head_sha=job.head, reason="Looked at every call.", findings=[]))
    assert done["ok"], done
    info.update(review=job.id, branch=job.branch, head=job.head, base=w.tip())
    path = ".factonio/harness.json"
    w.git("switch", "-c", "journeys")
    check = hook(name="password: admin", command="true", report=report(journey()))
    manifest = json.dumps(dict(schema_version=4, hooks=[check]))
    with (w.repo / ".git/info/exclude").open("a") as exclude:
        exclude.write("\n.worktrees/\n")
    base = _commit(w.repo, {path: manifest}, "contract")
    head = _commit(w.repo, {path: manifest.replace('"target": 2000', '"target": 2500')}, "relax")
    argv = ["harness", "approve", w.name, "--ref", head, "--base", base, "--accept-journey-loosening", "--why", "Relax target."]
    result = w.owner_types(*argv)
    assert result["exit"] == 0, result
    info.update(journey=argv, acceptance=result["journey_acceptance"], manifest=manifest)
    w.git("switch", "main")
    for command in ("PGPASSWORD=postgres true", "OPENAI_API_KEY=test true"):
        file = w.repo / path
        file.parent.mkdir(exist_ok=True)
        file.write_text(json.dumps(dict(schema_version=2, phases=dict(doctor=[command]))))
        result = w.owner_types("harness", "approve", w.name)
        assert result["exit"] == 0, result
    file.unlink()
    for name in ("pending", "saved"):
        job = quick[name]
        card = job.ready("build").id
        w.question(card)
        info[name] = [job.id, card]
        if name == "saved":
            with mock.patch.object(actions, "after_commit"):
                assert w.press(w.offers(job.id, "question")["b"].action, note="Use the second.")[0] == 201
            assert w.card(card).status == "blocked"
    return info


def record_shown(w):
    """One answer or approval of each kind that an update finds unfinished. The Git objects come along as a bundle."""
    case, start, assess = LimitCase(), w.start, Work.assess
    info: dict[str, Any] = {}

    def assessed(job):
        work = job.w.work
        with mock.patch.object(job.w, "work", lambda card, metadata: work(card, metadata=dict(metadata, why=SHOWN, recommendation=SHOWN))):
            return assess(job)

    def at_limit(name, mode):
        with mock.patch.object(w, "start", lambda mode: start(mode=mode, title=name)), mock.patch.object(Work, "assess", assessed):
            return case.at_limit(mode, w=w)[1]

    job = at_limit("promise", "feature")
    assert w.press(w.offers(job.id, "limit")["another approach"].action)[0] == 201
    w.tick()
    info.update(promise=job.id, amendment=job.amend(SHOWN))
    assert w.press(w.offers(job.id, "promise")["approve"].action)[0] == 201
    w.tick()
    job = start(title="rejection")
    job.build(3)
    job.review(code="reject", issue=SHOWN)
    w.tick()
    info["rejection"] = [job.id, job.branch, job.head, w.offers(job.id, "rejection")["accept"].action]
    job = start(mode="feature", title="plan")
    assert job.define(goal=SHOWN)["ok"]
    info["plan"] = [job.id, w.ask("change_plan", job.id)]
    limited, asking = at_limit("limit", "quick"), start(title="worker")
    card = asking.ready("build").id
    w.question(card, headline=SHOWN)
    info.update(limit=limited.id, worker=[asking.id, card])
    # Last, because any later turn would carry these two out.
    with mock.patch.object(actions, "after_commit"):
        assert w.press(w.offers(limited.id, "limit")["another approach"].action, note=SHOWN)[0] == 201
        assert w.press(w.offers(asking.id, "question")["b"].action, note=SHOWN)[0] == 201
    assert not limited.cards("build", "ready") and w.card(card).status == "blocked"
    info["base"] = w.tip()
    info["home"] = str(w.home).split("/")  # a digest of the settings covers the folder of the Repository
    bundle = w.home / "all.bundle"
    w.git("bundle", "create", "-q", str(bundle), "--branches")
    info["bundle"] = base64.b64encode(bundle.read_bytes()).decode()
    return info


def dump(w, info, out):
    data = ledger.ledger_path().parent
    rows = [["inputs", info], ["fake-key", (data / "digest-key/key").read_bytes().hex()]]
    with closing(sqlite3.connect(ledger.ledger_path())) as db:
        for *fields, raw in db.execute("SELECT * FROM events ORDER BY seq"):
            rows.append(["event", *fields, json.loads(raw)])
    with closing(sqlite3.connect(resolve_kanban_db_path())) as db:
        db.row_factory = sqlite3.Row
        for table in ("tasks", "task_runs", "task_events"):
            for row in db.execute(f"SELECT * FROM {table}"):
                rows.append([table, {k: v for k, v in dict(row).items() if v is not None}])
    for file in sorted(data.rglob("*")):
        if file.is_file() and (file.name == "repos.json" or "runs" in file.relative_to(data).parts):
            rows.append(["file", str(file.relative_to(data)), file.read_text()])
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).replace(str(w.home), "@HOME@")
    text = text.replace(sys.executable, "@PYTHON@").replace(str(Path.cwd()), "@PLUGIN@")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(len(rows), len(text))


if __name__ == "__main__":
    assert Path(ledger.__file__).resolve().is_relative_to(Path.cwd() / "src")
    with mock.patch.dict(os.environ, GIT_AUTHOR_DATE=DATE, GIT_COMMITTER_DATE=DATE), world(max_retries="1" if sys.argv[2:] else "3") as shop, shop.messages():
        # Give the board one portable absolute filename for its path fingerprint, in both processes.
        board, encode = str(resolve_kanban_db_path()), os.fsencode
        with mock.patch.object(os, "fsencode", lambda p: b"/fixture/kanban.db" if str(p) == board else encode(p)):
            dump(shop, (record_shown if sys.argv[2:] else record)(shop), Path(sys.argv[1]))
