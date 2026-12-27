"""One Unit at its Retry limit in disposable stores and a real local Git checkout, for `tests.test_retry_continuation` and
`tests.retry_continuation_probe`.

Every Card, Verify round and assessment comes from Factonio's own spawn functions; only the workers' reports are written
by hand and Mechanical Verification is skipped. `RetryWorld.commit` appends the decision as a recorder does after the owner
consented: it is a store fixture downstream of consent, never an owner action. A worker's identity stays in force: when the
suite runs in one, its markers and the ancestry check are put back inside the isolated home.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Sequence
from unittest import mock

from tests import BYTECODE_DIR
from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.config import config  # noqa: E402  (sys.path set above)
from factonio.foundation.git_cli import use_runner  # noqa: E402
from factonio.verification import retry_assessment as ra  # noqa: E402
from tests._gate_retry_fixtures import Glab  # noqa: E402
from tests._harness_fixtures import _commit_all, _git, _write  # noqa: E402
from tests._mechanical_verify import change_base_stub, skipped_mechanical_verify  # noqa: E402
from tests._repo_fixtures import Gh, _pr_node, _set_repo_field  # noqa: E402
from tests.test_findings_ledger import REPO, WS, _register, _seed  # noqa: E402
from tests.test_retry_limit import _complete, _define_card, _mode, item  # noqa: E402

BRANCH = "feat/x"
WHY = "Drop the cache; read the file on every request."
ORDER = "Remove the cache module.\n- Keep the public name."
SESSION = "driver-session"
CODE = {"rule": "r1", "kind": "code", "severity": "blocking", "location": "a.py:1", "issue": "a stays stale", "input": "i",
        "observed": "o", "expected": "e"}
_WORKER = {k: v for k, v in os.environ.items() if k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID")}
_ANCESTORS = config._ancestor_environs


def rows(sql: str, *params: Any, db: Optional[str] = None) -> list[dict[str, Any]]:
    """An independent read of ``kanban.db`` (or ``db``): a new read-only connection each time."""
    with contextlib.closing(sqlite3.connect(f"file:{db or os.environ['HERMES_KANBAN_DB']}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, params)]


def trail(sql: str, *params: Any) -> list[dict[str, Any]]:
    from factonio.trail import trail_db_path

    return rows(sql, *params, db=str(trail_db_path()))


def observations(decision_id: str) -> list[dict[str, Any]]:
    """The reserved outcome rows of the decision, oldest first, each with its evidence decoded."""
    found = trail("SELECT id, ts, actor, card_id, why, result, evidence_json FROM decisions WHERE decision = "
                  "'retry_continuation' ORDER BY rowid")
    out = [{**{k: v for k, v in r.items() if k != "evidence_json"}, "evidence": json.loads(r["evidence_json"])} for r in found]
    return [r for r in out if r["evidence"]["decision_id"] == decision_id]


class ContinuationCase(unittest.TestCase):
    def last(self, w: RetryWorld) -> dict[str, Any]:
        return observations(w.decision_id)[-1]["evidence"]


def host(call: Callable[[Any, Any], Any]) -> Any:
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        return call(kanban_db, conn)


def edit(sql: str, *params: Any) -> None:
    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
        conn.execute(sql, params)


class RetryWorld:
    """``unit`` (``None``: implicit) in a ``mode`` Workstream, its newest Build rejected at the limit and its assessment
    done with ``choice``. ``driver``: who follows the assessment Card (``none``, ``local``, ``tui`` or ``ambiguous``).
    ``forge``: its Builds delivered Change 7 there, else a local branch. ``bound``: a hosted Repository whose Workstream
    builds on the local integration branch ``integ``, so it delivers a local branch and no Change. ``review`` runs once the
    newest Build reported its delivery and gives the target fields in which its Verify round differs from it."""

    def __init__(self, home: Path, *, unit: Optional[str], mode: str, choice: str, driver: str, forge: Any,
                 bound: bool = False, review: Optional[Callable[[RetryWorld], dict[str, Any]]] = None) -> None:
        self.home, self.unit, self.mode, self.choice, self.forge = home, unit, mode, choice, forge
        self.repo = home / "dev" / "svc"
        self.local, self.base = forge is None or bound, "integ" if bound else "main"
        _register(home, max_retries=1, publish_policy="ask" if forge is None else "auto", merge_policy="ask",
                  **({"forge": "gitlab"} if isinstance(forge, Glab) else {}))
        _set_repo_field("acme-svc", specialist_reviewers=[])
        _mode(mode)
        self._checkout()
        if bound:
            self._bind()
        if mode == "feature":
            _seed([_define_card()], {})
        self.head = ""
        self.findings: list[dict[str, Any]] = []
        self._round(1)
        self._round(2, review)
        self.build_id = self.builds()[-1]
        self.assessment_id = self._assess()
        self._follow(driver)
        self.decision_id = ""

    # --- the recorded history ---

    def _checkout(self) -> None:
        with contextlib.suppress(OSError):
            (self.repo / ".git").rmdir()
        _git(self.repo, "init", "-q", "-b", "main")
        _write(self.repo, "a.py", "a = 1\n")
        _commit_all(self.repo, "base")
        _git(self.repo, "branch", BRANCH)

    def _bind(self) -> None:
        from factonio import trail as store
        from factonio.repos import get_repo
        from factonio.repos.pause_gate import fork_context

        _git(self.repo, "branch", self.base)
        _set_repo_field("acme-svc", integration_remote="fork", integration_repo="me/svc")
        store.log_decision("integration_binding", workstream=WS, repo_slug="acme-svc", phase="gate", actor="human", result="bound",
                           evidence={"integration_branch": self.base, "integration_fork": fork_context(get_repo(REPO))})

    def advance(self, text: str) -> str:
        """One more commit on the reviewed branch; its id."""
        _git(self.repo, "checkout", "-q", BRANCH)
        _write(self.repo, "a.py", text)
        head = _commit_all(self.repo, "work")
        _git(self.repo, "checkout", "-q", "main")
        return head

    def publish(self, **fields: Any) -> None:
        """What the forge says of Change 7 now, when there is one."""
        if isinstance(self.forge, Glab):
            node = {"state": "OPEN", "headRefOid": self.head, "baseRefName": "main", **fields}
            head = node.get("head_sha", node["headRefOid"])
            self.forge.mr.update(state={"OPEN": "opened"}.get(node["state"], node["state"].lower()), sha=head,
                                 target_branch=node["baseRefName"])
        elif self.forge is not None:
            self.forge.prs[7] = _pr_node(7, **{"head_sha": self.head, "isCrossRepository": False, "headRefName": BRANCH,
                                               "headRepository": {"nameWithOwner": REPO}, **fields})
            self.forge.views[7] = self.forge.prs[7]

    def _round(self, n: int, review: Optional[Callable[[RetryWorld], dict[str, Any]]] = None) -> None:
        from factonio.orchestrator import spawn_build_card

        local, target = self.local, {"branch": BRANCH, "base_branch": self.base}
        seed = {} if n == 1 or not local else {"seed_branch": BRANCH, "base_branch": self.base}
        build = spawn_build_card(REPO, WS, "Refresh a", "Do it", unit=self.unit, **seed)["task_id"]
        self.head = self.advance(f"a = {n + 1}\n")
        self.publish()
        _complete(build, {"repo": REPO, "head_sha": self.head, **(target if local
                                                                  else {"pr_number": 7})})
        differs = {} if review is None else review(self)
        self.verified(build, f"r{n}", {**(target if local else {"pr_number": 7}), **differs})

    def verified(self, build: str, rule: str, target: dict[str, Any]) -> None:
        """A Verify round of ``build`` on ``target`` at the current head that rejects it for ``rule``."""
        from factonio.orchestrator import spawn_verification_pair

        round_ = spawn_verification_pair(REPO, WS, head_sha=self.head, unit=self.unit, impl_card_id=build, **target)
        found = {**CODE, "rule": rule}
        self.findings.append({"id": f"{round_['verify_code_task_id']}#1", "head_sha": self.head, **found})
        _complete(round_["verify_code_task_id"], {"verdict": "reject", "findings": [found], "head_sha": self.head})
        _complete(round_["verify_behavior_task_id"], {"verdict": "pass", "findings": [], "head_sha": self.head})

    def outcome(self) -> dict[str, Any]:
        body = rows("SELECT body FROM tasks WHERE id = ?", self.assessment_id)[0]["body"]
        fixes = {"inventory": [item(*ra.ledger_open_code_ids(body), fix="re-read a on every request")]}
        return {"outcome": self.choice, "why": "the cache", "recommendation": "Re-run the check with a cold cache",
                **(fixes if self.choice == "complete_fix" else {})}

    def _assess(self) -> str:
        from factonio.orchestrator import spawn_build_card
        from factonio.orchestrator.retry_limit import RetryLimitReached

        try:
            spawn_build_card(REPO, WS, "Again", "Fix", unit=self.unit,
                             **({"seed_branch": BRANCH, "base_branch": self.base} if self.local else {}))
        except RetryLimitReached:
            pass
        else:
            raise AssertionError("the Unit is not at its limit")
        self.assessment_id = str(rows("SELECT id FROM tasks WHERE title LIKE '[assess]%'")[0]["id"])
        _complete(self.assessment_id, self.outcome())
        return self.assessment_id

    def _follow(self, driver: str) -> None:
        from hermes_cli.kanban_db_notify import add_notify_sub

        if driver == "none":
            return
        edit("UPDATE tasks SET session_id = ? WHERE id = ?", SESSION, self.assessment_id)
        platforms = {"local": ("local",), "tui": ("tui",), "ambiguous": ("local", "tui")}[driver]
        for platform in platforms:
            host(lambda kb, conn, platform=platform: add_notify_sub(
                conn, task_id=self.assessment_id, platform=platform, chat_id=SESSION, notifier_profile="default", delivery_mode="notify+wake"))

    # --- the committed decision and what follows it ---

    def commit(self, *, choice: Optional[str] = None, before_append: Any = None, reviewed: bool = False) -> str:
        """Append the decision row with its schedule, as a recorder does once the owner consented; its id. ``reviewed``:
        the row that keeps the reason apart from the instructions (``ORDER``)."""
        from factonio import trail as store
        from factonio.foundation.host_bindings import retry_follow_up
        from factonio.foundation.retry_decision import INSTRUCTED_CHOICES
        from factonio.orchestrator.retry_limit import validate_retry_decision
        from factonio.orchestrator.retry_review import review_retry_terms
        from factonio.repos import get_repo

        choice, repo = choice or self.choice, get_repo(REPO)
        assert repo is not None
        enrolling = retry_follow_up().pin(repo, WS, self.unit, choice, board=None)
        if reviewed:
            terms = review_retry_terms(REPO, WS, self.unit, self.assessment_id, choice, self.run_id())
            row = {**terms, "why": WHY, "evidence": {**terms["evidence"], **(
                {"instructions": ORDER} if choice in INSTRUCTED_CHOICES else {})}}
        else:
            row = validate_retry_decision(REPO, WS, self.unit, self.assessment_id, choice, WHY)
        if before_append is not None:
            before_append()
        decision_id = store.new_decision_id()
        store.log_decision_once(ra.RETRY_LIMIT_DECISION, row_id=decision_id, existing=enrolling(
                                    lambda conn: None, decision_id, row["evidence"].get("reviewed")), workstream=WS, repo_slug=row["repo_slug"], phase="build", card_id=self.assessment_id,
                                actor="human", why=row["why"], evidence=row["evidence"], result="recorded")
        self.decision_id = decision_id
        return decision_id

    def by_hand(self, **request: Any) -> dict[str, Any]:
        """The decision's first action requested by hand: a Build, or the amendment its effect is (one per decision: no key)."""
        from factonio.orchestrator import spawn_build_card
        from factonio.orchestrator.retry_limit import spawn_amendment

        if ra.decision_effect(self.mode, self.choice) != "amendment":  # refused when the decision allows no Build
            return spawn_build_card(REPO, WS, "By hand", "Fix", unit=self.unit, **request)
        return spawn_amendment(REPO, WS, self.unit, "approach" if self.choice == "different_approach" else self.choice, "By hand",
                               **{k: v for k, v in request.items() if k != "idempotency_key"})

    @contextlib.contextmanager
    def unreadable_spec(self) -> Iterator[None]:
        """`spec.md` exists but is no text meanwhile; afterwards it reads as before, or as a first one."""
        from factonio.config.config import spec_file_path

        spec = spec_file_path(WS)
        kept = spec.read_bytes() if spec.exists() else b"# Promise\n"
        spec.write_bytes(b"\xff")
        try:
            yield
        finally:
            spec.write_bytes(kept)

    def pause(self) -> str:
        """The rows of an owner's committed pause, its hold Card included; the pause's id."""
        from factonio import trail as store
        from factonio.foundation.vocabulary import PAUSE_HOLD_KEY_PREFIX, PAUSE_WORKSTREAM_DECISION

        pause_id = store.log_decision(PAUSE_WORKSTREAM_DECISION, workstream=WS, repo_slug="acme-svc", phase="gate", actor="human",
                                      result="paused", why="hold", evidence={"board": os.path.realpath(
                                          os.environ["HERMES_KANBAN_DB"])})["id"]
        edit("INSERT INTO tasks (id, title, body, status, tenant, created_at, idempotency_key) VALUES ('t_hold', '[pause]', '', "
             "'blocked', ?, 200, ?)", WS, f"{PAUSE_HOLD_KEY_PREFIX}{pause_id}")
        return str(pause_id)

    def resume(self, pause_id: str) -> None:
        """The rows of the owner's finished resume of ``pause_id``."""
        from factonio import trail as store
        from factonio.foundation.vocabulary import RESUME_WORKSTREAM_DECISION
        from factonio.verification.pause import HOLD_RELEASED_RESULT, RESUMING_RESULT

        store.log_decision(RESUME_WORKSTREAM_DECISION, workstream=WS, repo_slug="acme-svc", phase="gate", actor="human",
                           result=RESUMING_RESULT, why="go on", evidence={"pause_decision_id": pause_id})
        edit("UPDATE tasks SET status = 'done', result = ?, completed_at = 201 WHERE id = 't_hold'", HOLD_RELEASED_RESULT)

    def correct_assessment(self, recommendation: str) -> None:
        """The host's public correction of the finished assessment: same Card, same run, another recommendation."""
        said = {**self.outcome(), "recommendation": recommendation}
        assert host(lambda kb, conn: kb.edit_task(conn, self.assessment_id, result="corrected", metadata=said))

    def run_id(self) -> int:
        """The assessment Card's newest run."""
        return int(rows("SELECT MAX(id) AS id FROM task_runs WHERE task_id = ?", self.assessment_id)[0]["id"])

    def rerun(self) -> None:
        """The same assessment Card runs again and reports the same outcome."""
        _complete(self.assessment_id, self.outcome())

    def make_due(self) -> None:
        """Let the next check be due now, as time passing does; the schedule is the only thing it changes."""
        from factonio.trail import trail_db_path

        with contextlib.closing(sqlite3.connect(trail_db_path())) as conn, conn:
            conn.execute("UPDATE retry_continuations SET due_at = 0 WHERE due_at IS NOT NULL")

    def schedule(self) -> dict[str, Any]:
        return trail("SELECT outcome, attempts, due_at FROM retry_continuations WHERE decision_id = ?", self.decision_id)[0]

    def charged(self) -> int:
        """The Retries the production accounting charges the Unit now."""
        from factonio.foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
        from factonio.orchestrator.retry_limit import load_unit_retry_context
        from factonio.repos import get_repo

        _, tasks, runs = query_workstream_cards(resolve_kanban_db_path(None), workstream=WS)
        entry = load_unit_retry_context(WS, get_repo(REPO) or {}, self.unit, tasks, runs).entry
        return int((entry or {}).get("retries") or 0)

    def builds(self) -> list[str]:
        return [str(r["id"]) for r in rows("SELECT id FROM tasks WHERE skills LIKE '%factonio:build%' ORDER BY rowid")]

    def cards(self) -> set[str]:
        return {str(r["id"]) for r in rows("SELECT id FROM tasks")}

    def branches(self) -> dict[str, str]:
        out = _git(self.repo, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")
        return dict(line.split() for line in out.splitlines())


CRASHED = 86
DRAIN_LOG = "factonio.retry_continuation"  # what a drain survives, it logs there as a warning
_STEPS = {"": "", "claim": "factonio.orchestrator.retry_continuation:claim",
          "seed": "factonio.orchestrator.build:seed_reviewed_branch", "build": "factonio.orchestrator.build:create_admitted_task",
          "amendment": "factonio.orchestrator.retry_limit:_create_worker_card",
          "admission": "factonio.orchestrator.retry_pins:record_admission",
          "handoff": "factonio.orchestrator.retry_continuation:settle"}
# Run outside this package, whose import would move the child to a home of its own.
_CHILD = f'''
import importlib, json, logging, os, sys
from factonio.orchestrator import retry_continuation
module, _, name = sys.argv[1].partition(":")
if name:
    owner = importlib.import_module(module)
    real = getattr(owner, name)
    def crash(*args, **kwargs):
        real(*args, **kwargs)
        os._exit({CRASHED})
    setattr(owner, name, crash)
failed = []
log = logging.Handler(logging.WARNING)
log.emit = lambda record: failed.append(record.getMessage())
logging.getLogger("{DRAIN_LOG}").addHandler(log)
done = [o.disposition for o in retry_continuation.drain(None)]
if failed:
    sys.exit(str(failed))
print(json.dumps(done))
'''


def drain_in_new_process(crash_after: str = "") -> list[str]:
    """The dispositions of one drain of the default board in a fresh interpreter, on the current isolated stores.
    ``crash_after`` (``claim``, ``seed``, ``admission``, or the committed ``build``, ``amendment`` or ``handoff``) kills it without any
    cleanup right after that step: ``[]``. A check the drain could not record is an error."""
    path = os.pathsep.join([str(PLUGIN_ROOT / "src"), *filter(None, [os.environ.get("PYTHONPATH")])])
    # Each restart imports unchanged code in a new interpreter. Keep compilation private to this test process.
    env = {**os.environ, "PYTHONPATH": path, "PYTHONPYCACHEPREFIX": str(BYTECODE_DIR)}
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    done = subprocess.run([sys.executable, "-c", _CHILD, _STEPS[crash_after]], env=env,
                          capture_output=True, text=True, timeout=120, check=False)
    if done.returncode != (CRASHED if crash_after else 0):
        raise AssertionError(f"the drain exited {done.returncode}: {done.stderr[-2000:]}")
    return [] if crash_after else [str(d) for d in json.loads(done.stdout)]


def race(*drains: Callable[[], Any], by_hand: Sequence[Callable[[], Any]] = (), timeout: float = 120) -> None:
    """Start every step at once and wait for all of them. Only a request ``by_hand`` may lose, by a refusal (``ValueError``);
    ``AssertionError`` names any other error, in these threads or one they start, a check that failed or could not be
    recorded, and a step that never ended."""
    start, failed = threading.Barrier(len(drains) + len(by_hand)), list[str]()

    def run(step: Callable[[], Any], refusable: bool) -> None:
        try:
            start.wait(timeout)
            out = step()
            ends = [getattr(o, "disposition", o) for o in (out if isinstance(out, list) else [out])]
            failed.extend(f"a check ended {end}" for end in ends if end in ("retrying", "escalated"))
        except BaseException as exc:
            if not (refusable and isinstance(exc, ValueError)):
                failed.append(repr(exc))
    log = logging.Handler(logging.WARNING)
    log.emit = lambda record: failed.append(record.getMessage())  # type: ignore[method-assign]
    threads = [threading.Thread(target=run, args=(step, step in by_hand), daemon=True) for step in (*drains, *by_hand)]
    logger = logging.getLogger(DRAIN_LOG)
    logger.addHandler(log)
    try:
        with mock.patch.object(threading, "excepthook", lambda args: failed.append(repr(args.exc_value))):
            for t in threads:
                t.start()
            until = time.monotonic() + timeout
            for t in threads:
                t.join(max(0.0, until - time.monotonic()))
            failed.extend("a step never ended" for t in threads if t.is_alive())
    finally:
        logger.removeHandler(log)
    if failed:
        raise AssertionError(f"the race did not end cleanly: {failed}")


@contextlib.contextmanager
def retry_world(*, unit: Optional[str] = "u1", mode: str = "feature", choice: str = "complete_fix",
                driver: str = "local", hosted: bool | str = False, owner: bool = False, bound: bool = False,
                review: Optional[Callable[[RetryWorld], dict[str, Any]]] = None) -> Iterator[RetryWorld]:
    """``owner``: the isolated home keeps no worker identity, for the suite of the owner's own writes. ``hosted``: on GitHub,
    or on ``"gitlab"``."""
    forge = Glab() if hosted == "gitlab" else Gh() if hosted else None
    with isolated_hermes_home() as home, mock.patch.dict(os.environ, {} if owner else _WORKER), \
            contextlib.nullcontext() if owner else mock.patch("factonio.config.config._ancestor_environs", _ANCESTORS), \
            mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=skipped_mechanical_verify), \
            mock.patch("factonio.repos._run_gh", forge if isinstance(forge, Gh) else Gh()), change_base_stub(), \
            use_runner(forge) if isinstance(forge, Glab) else contextlib.nullcontext():
        yield RetryWorld(home, unit=unit, mode=mode, choice=choice, driver=driver, forge=forge, bound=bound, review=review)
