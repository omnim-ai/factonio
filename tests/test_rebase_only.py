"""Unit `rebase-only`: `factonio_restack_change` with ``rebase_only: true`` keeps one tracked, open, unstacked Change
current on its base without a Build, by clean replay only. Real disposable Git histories with bare remotes; only the
GitHub forge responses (and the forge identity of a filesystem remote) are simulated. Each test checks the remote
history, the Decision Trail and the Retry budget before and after, not just response flags."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from tests._repo_fixtures import _commit, _complete, _git, _git_env, _proc, _tools  # noqa: E402
from tests.test_stacked_prs import _isolate_tempdir, _pr_node  # noqa: E402

REPO, SLUG, WS, PR, BRANCH = "acme/sample", "acme-sample", "acme-sample-rebase", 7, "feat/u1"
LINES = "".join(f"line {i}\n" for i in range(1, 21))
SHA_X = "a" * 40
SECRET = "s3cr3t-token"


def _lines(**edits: str) -> str:
    """``LINES`` with line ``n`` (``l<n>=text``) replaced; ``"line 10\\n<extra>"`` inserts after it."""
    rows = LINES.splitlines()
    for key, text in edits.items():
        rows[int(key[1:]) - 1] = text
    return "\n".join(rows) + "\n"


class Gh:
    """Fake `gh` GraphQL gate of PR #7 whose head is read live from the bare origin (so a push shows up), unless
    ``frozen`` pins the head the forge reports."""

    def __init__(self, fx: "Fx") -> None:
        self.fx, self.state, self.base = fx, "OPEN", "main"
        self.cross: Optional[bool] = False
        self.default: Optional[str] = "main"  # the live default branch the forge reports (``None``: none)
        self.frozen: Optional[str] = None
        self.unreadable = False  # the forge answers with something that is not JSON
        self.edit_rc: Optional[int] = None  # a legacy retarget (`gh pr edit`) answered with this failing exit code
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **kwargs: Any) -> Any:
        self.calls.append(list(args))
        if self.unreadable:
            return _proc("not-json")
        if args[:2] == ["pr", "edit"] and self.edit_rc is not None:
            return _proc("", self.edit_rc, "forbidden")
        if args[:2] == ["pr", "view"]:  # only the legacy restack reads this
            return _proc(json.dumps({"headRefOid": self.head(), "headRefName": BRANCH, "baseRefName": "main",
                                     "state": "OPEN", "number": PR}))
        if args[:2] != ["api", "graphql"]:
            raise AssertionError(f"rebase-only made a forge write or unexpected call: gh {args}")
        node = {**_pr_node(PR, BRANCH, self.head(), self.base, self.state),
                "isCrossRepository": self.cross, "headRepository": {"nameWithOwner": REPO}}
        repo = {"pullRequest": node, **({"defaultBranchRef": {"name": self.default}} if self.default else {})}
        return _proc(json.dumps({"data": {"repository": repo}}))

    def head(self) -> str:
        return self.frozen or self.fx.origin_ref(BRANCH)

    def change(self, entry: Any, change_id: Any) -> Any:
        """The forge's live Change state (`inspect_forge_change`), which resume reads; unreadable like ``__call__``."""
        from factonio.foundation.ports import ForgeError

        if self.unreadable or change_id != PR or entry["repo"] != REPO:
            raise ForgeError("gh pr view failed")
        return mock.Mock(head_sha=self.head())


class Fx:
    """Bare origin + upstream `seed` clone + registered operator clone; PR #7 `feat/u1` -> `main` built by ``builds``
    done Build Cards of Unit `u1` (the newest recorded the live head)."""

    def __init__(self, home: Path, *, builds: int = 1, max_retries: int = 5, feature: Optional[list[str]] = None):
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio import trail
        from factonio.repos import add_repo

        self.home, self.origin, self.seed = home, home / "origin.git", home / "seed"
        _git(home, "init", "-q", "--bare", "-b", "main", str(self.origin))
        _git(home, "clone", "-q", str(self.origin), str(self.seed))
        _git(self.seed, "symbolic-ref", "HEAD", "refs/heads/main")
        self.init = _commit(self.seed, {"a.txt": LINES, "b.txt": "b\n"}, "init")
        _git(self.seed, "push", "-q", "origin", "main")
        _git(self.seed, "checkout", "-q", "-b", BRANCH)
        for n, text in enumerate(feature or [_lines(l5="feature line 5")]):
            self.head = _commit(self.seed, {"a.txt": text}, f"feature {n}")
        _git(self.seed, "push", "-q", "origin", BRANCH)
        _git(self.seed, "checkout", "-q", "main")
        self.local = home / "dev" / "sample"
        self.local.parent.mkdir(parents=True, exist_ok=True)
        _git(home, "clone", "-q", str(self.origin), str(self.local))
        add_repo(REPO, local_path=str(self.local), clone=False, inspect_remote=False, publish_policy="auto",
                 max_retries=max_retries)
        with connect_closing():
            pass
        trail.log_decision("start_workstream", workstream=WS, repo_slug=SLUG, phase="define", result="spawned")
        self.gh = self.forge_gh = Gh(self)  # a test may replace ``gh``; the Change view keeps ``forge_gh``
        self.builds = [self.build(head=self.head) for _ in range(builds)]

    def build(self, *, head: Optional[str] = None, unit: str = "u1", status: str = "done", ws: str = WS,
              pr: int = PR) -> str:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio import trail

        body = f"## Factonio Build Card\n- Repository: `{REPO}`\n- Unit: `{unit}`\n\n## Unit\nwork\n"
        with connect_closing() as conn:
            card = kb.create_task(conn, title=f"[build] {unit}", body=body, assignee="factonio", tenant=ws,
                                  skills=["factonio:build"])
        trail.record_transition("spawn_build", workstream=ws, repo_slug=SLUG, phase="build", card_id=card,
                                result="spawned")  # as `spawn_build_card` records every Build
        with connect_closing() as conn:
            if status == "done":
                kb.complete_task(conn, card, result="ok", summary="built", force=True,
                                 metadata={"repo": REPO, "pr_number": pr, "head_sha": head or self.head,
                                           "published_pr": f"https://github.com/{REPO}/pull/{pr}"})
            elif status != "todo":
                conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, card))
        return str(card)

    def trunk(self, files: dict[str, str], msg: str = "trunk") -> str:
        _git(self.seed, "checkout", "-q", "main")
        _git(self.seed, "pull", "-q", "--ff-only", "origin", "main")
        sha = _commit(self.seed, files, msg)
        _git(self.seed, "push", "-q", "origin", "main")
        return sha

    def push_branch(self, sha: str) -> None:
        _git(self.seed, "push", "-q", "-f", "origin", f"{sha}:refs/heads/{BRANCH}")

    def origin_ref(self, branch: str) -> str:
        return _git(self.origin, "rev-parse", f"refs/heads/{branch}")

    @contextlib.contextmanager
    def forge(self) -> Iterator[None]:
        """The simulated forge: `gh` answers, and the bare origin is the registered repository's remote."""
        from factonio.repos import rebase_only as shell

        real = shell.names_registered_repo
        with mock.patch("factonio.repos._run_gh", self.gh), mock.patch.object(shell, "READBACK_DELAYS", (0, 0, 0)), \
                mock.patch("factonio.repos.forge.inspect_forge_change", self.forge_gh.change), \
                mock.patch.object(shell, "names_registered_repo",
                                  side_effect=lambda entry, url: url == str(self.origin) or real(entry, url)):
            yield

    def call(self, **args: Any) -> dict[str, Any]:
        req = {"repo": REPO, "change_id": PR, "workstream": WS, "impl_card_id": self.builds[-1],
               "expected_head_sha": self.head, "rebase_only": True, **args}
        req = {k: v for k, v in req.items() if v is not None}
        with self.forge():
            return json.loads(_tools()["factonio_restack_change"]["handler"](req))

    def legacy_restack(self) -> dict[str, Any]:
        """A real legacy `restack_pr` of PR #7 onto its own base (no retarget)."""
        from factonio.repos import restack_pr

        with self.forge():
            return restack_pr(REPO, PR, retarget=False, workstream=WS)


@contextlib.contextmanager
def fixture(**kw: Any) -> Iterator[Fx]:
    with isolated_hermes_home(stores=True) as home, _git_env(), mock.patch.dict(os.environ):
        for key in ("HERMES_TENANT", "HERMES_KANBAN_TASK"):
            os.environ.pop(key, None)
        yield Fx(home, **kw)


def _rows(name: str) -> list[dict[str, Any]]:
    from factonio import trail

    return [r for r in trail.query_decisions(limit=500) if r["decision"] == name]


def _sent() -> list[dict[str, Any]]:
    return [r for r in _rows("rebase_change") if r["result"] == "reverify_required"]


def _kinds() -> list[str]:
    """The result of every ``rebase_change`` row, sorted: ``send_attempted`` (pending) and ``reverify_required``."""
    return sorted(r["result"] for r in _rows("rebase_change"))


def _board_snapshot() -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn:
        return (conn.execute("SELECT id, status, title, body FROM tasks ORDER BY rowid").fetchall(),
                conn.execute("SELECT id, task_id, status, metadata FROM task_runs ORDER BY id").fetchall())


def _retries() -> dict[str, Any]:
    from factonio.config.config import get_repo
    from factonio.foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
    from factonio.verification.panel import summarize_unit_retries

    _status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(None), workstream=WS)
    entry = summarize_unit_retries(tasks, runs, max_retries=get_repo(REPO)["max_retries"], implicit_unit=True)
    unit = entry["by_unit"]["u1"]
    return {"retries": unit["retries"], "executions": unit["executions"], "cards": unit["card_count"]}


def _state() -> dict[str, Any]:
    """Everything maintenance must leave alone: the board, Retry accounting and every non-rebase Trail row."""
    from factonio import trail

    rows = [(r["id"], r["decision"]) for r in trail.query_decisions(limit=500) if r["decision"] != "rebase_change"]
    return {"board": _board_snapshot(), "retries": _retries(), "trail": rows}


def _resume_facts(fx: Fx) -> dict[str, Any]:
    """Every fact the owner's resume reads now (board, Decision Trail and the simulated forge's live Change)."""
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio.orchestrator import pause_resume

    with fx.forge(), connect_closing() as conn:
        return pause_resume._resume_facts(conn, WS, "p_resume", set(), None)


def _resolve(fx: Fx, *, completed_at: Any = "keep", equal_to: str = "") -> tuple[Optional[str], Optional[str]]:
    """``(head, reconcile reason)`` real resume resolves for the newest Build (`_resume_facts`), with its
    ``completed_at`` optionally rewritten (``None``: missing; ``"equal"``: ``equal_to``)."""
    from datetime import datetime

    from factonio.verification import pause

    if completed_at != "keep":
        value = datetime.fromisoformat(equal_to.replace("Z", "+00:00")).timestamp() if completed_at == "equal" \
            else completed_at
        with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
            conn.execute("UPDATE tasks SET completed_at = ? WHERE id = ?", (value, fx.builds[-1]))
    facts = _resume_facts(fx)
    build = next(b for b in facts["builds"] if b["card_id"] == fx.builds[-1])
    return pause.resolve_head(build, facts)


def _resume_head(fx: Fx, **kw: Any) -> Optional[str]:
    head, why = _resolve(fx, **kw)
    assert why is None, why
    return head


def _due(fx: Fx) -> tuple[list[Optional[str]], list[str]]:
    """``(heads resume starts a fresh round at, reconcile reasons)`` of the real resume plan."""
    from factonio.verification import pause

    plan = pause.resume_plan(_resume_facts(fx))
    return [s["head_sha"] for s in plan["start"]], plan["unknown"]


def _latest_run(fx: Fx, metadata: Optional[str]) -> None:
    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
        conn.execute("INSERT INTO task_runs (task_id, profile, status, outcome, metadata, started_at, ended_at)"
                     " VALUES (?, 'factonio', 'done', 'completed', ?, 9999999999, 9999999999)", (fx.builds[-1], metadata))


def _round(cards: list[str], head: Optional[str]) -> None:
    """The ``spawn_verify`` round of the Checks ``cards`` at ``head`` (``None``: a round that records no head)."""
    from factonio import trail

    trail.log_decision("spawn_verify", workstream=WS, repo_slug=SLUG, phase="verify", why="round", result="spawned",
                       evidence={"pr_number": PR, "unit": "u1", "verify_code_task_id": cards[0],
                                 "verify_behavior_task_id": cards[1], **({} if head is None else {"head_sha": head})})


def _checks(head: str) -> list[str]:
    """A passing Code Check and Behavior Check of PR #7 recorded at ``head``, in one Verify round."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        cards = [kb.create_task(conn, title=f"[verify:{kind}] {REPO}#{PR}", body="verify", assignee="factonio",
                                tenant=WS, skills=[f"factonio:verify-{kind}"]) for kind in ("code", "behavior")]
    for card in cards:
        _complete(card, "pass", repo=REPO, pr_number=PR, head_sha=head)
    _round(cards, head)
    return cards


def _recheck(cards: list[str], head: Optional[str]) -> None:
    """A fresh Verify round of ``cards`` whose newest runs pass at ``head`` (``None``: passes recording no head)."""
    meta = {"verdict": "pass", "repo": REPO, "pr_number": PR, **({} if head is None else {"head_sha": head})}
    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
        for card in cards:
            conn.execute("INSERT INTO task_runs (task_id, profile, status, outcome, metadata, started_at, ended_at)"
                         " VALUES (?, 'factonio', 'done', 'completed', ?, 9999999999, 9999999999)", (card, json.dumps(meta)))
    _round(cards, head)


def _landing(fx: Fx, head: str) -> Optional[str]:
    """Why the landing Verify gate refuses ``head`` even with opt-in patch continuity (``None``: it lands)."""
    from factonio.repos import publish_verify

    _git(fx.local, "fetch", "-q", "origin")
    return publish_verify.verify_state_refusal(REPO, PR, head_sha=head, cwd=fx.local, base_branch="main",
                                               allow_patch_continuity=True)


def _parents(fx: Fx, sha: str) -> list[str]:
    return _git(fx.origin, "rev-list", "--parents", "-n", "1", sha).split()[1:]


def _blob(fx: Fx, sha: str, path: str = "a.txt") -> str:
    return _git(fx.origin, "show", f"{sha}:{path}") + "\n"


class Refusals:
    """Shared assertions for every refusal: nothing was sent, and nothing recorded but a pending attempt and its
    ``not_sent`` outcome when a push was tried and rejected (``attempted``); the error then names the attempt row."""

    def assert_refused(self, fx: Fx, out: dict[str, Any], needle: str, *, head: Optional[str] = None,
                       attempted: bool = False) -> None:
        test: Any = self
        test.assertEqual((out["ok"], out["pushed"], out["reverify_required"], out.get("verify_handoff")),
                         (False, False, False, None), out)  # nothing new was sent, so no Verify is due
        test.assertIn(needle, str(out["error"]))
        test.assertEqual((fx.origin_ref(BRANCH), _kinds()), (head or fx.head,
                                                             ["not_sent", "send_attempted"] if attempted else []))
        if attempted:
            test.assertIn(out["attempt_decision_id"], out["error"])

    def assert_fresh_verify_lands(self, fx: Fx, cards: list[str], live: str) -> None:
        """No earlier Verdict lands ``live`` (even with matching patches); a fresh round of ``cards`` at it does."""
        test: Any = self
        test.assertIn("rebase-only update replaced", str(_landing(fx, live)))
        _recheck(cards, live)
        test.assertIsNone(_landing(fx, live))

    def assert_unknown_refusal(self, fx: Fx, out: dict[str, Any], needle: str) -> None:
        """A refusal that sent nothing and reports unreadable governing state (``blocked_by: state_unknown``)."""
        self.assert_refused(fx, out, needle)
        test: Any = self
        test.assertEqual(out.get("blocked_by"), "state_unknown")

    def assert_fix_spends_one_retry(self, before: dict[str, Any]) -> None:
        """An ordinary Fix Build of Unit `u1` spends exactly one Retry, execution and Card more than ``before``."""
        from factonio.orchestrator import spawn_build_card

        test: Any = self
        test.assertTrue(spawn_build_card(REPO, WS, "Fix", "Fix the finding", unit="u1")["task_id"])
        test.assertEqual(_retries(), {key: count + 1 for key, count in before.items()})

    def assert_conflict(self, fx: Fx, **args: Any) -> dict[str, Any]:
        """A conflict at ``a.txt`` of the Change's commit: refused before push, with Build Retry guidance."""
        test: Any = self
        out = fx.call(**args)
        self.assert_refused(fx, out, "ordinary Build Retry")
        test.assertEqual((out["conflict"], out["conflicts"]), (True, [{"commit_sha": fx.head, "path": "a.txt"}]))
        return out


class TestBudget(Refusals, unittest.TestCase):
    """A clean replay keeps every Retry, assessment and owner decision; a conflict or a real fix still pays."""

    def setUp(self) -> None:
        _isolate_tempdir(self)

    def test_disjoint_drift_at_four_of_five_advances_the_same_branch_and_leaves_the_fifth_for_a_fix(self):
        with fixture(builds=5, max_retries=5) as fx:
            main = fx.trunk({"b.txt": "b\ntrunk\n"})
            before = _state()
            self.assertEqual(before["retries"], {"retries": 4, "executions": 5, "cards": 5})
            res = fx.call()
            self.assertEqual((res["ok"], res["pushed"], res["rebase_only"], res["retargeted"]), (True, True, True, False),
                             res)
            new = res["new_head_sha"]
            self.assertEqual((res["old_head_sha"], res["base_sha"], fx.origin_ref(BRANCH)), (fx.head, main, new))
            self.assertEqual(_parents(fx, new), [main])
            _git(fx.local, "fsck", "--connectivity-only", "--no-dangling")  # no checkout ref names a replay-only object
            self.assertEqual(_blob(fx, new), _lines(l5="feature line 5"))
            self.assertEqual(_git(fx.origin, "show", f"{new}:b.txt"), "b\ntrunk")
            self.assertEqual(_git(fx.origin, "log", "-1", "--format=%an <%ae> %ad|%cn %cd|%B", new),
                             _git(fx.origin, "log", "-1", "--format=%an <%ae> %ad|%cn %cd|%B", fx.head))
            self.assertEqual(_state(), before)  # no Card, run, Retry, assessment or other Trail row
            self.assertEqual(_kinds(), ["reverify_required", "send_attempted"])
            self.assert_fix_spends_one_retry(before["retries"])  # the fifth Retry is still there for a fix

    def test_clean_replay_at_retry_limit_requires_fresh_verify(self):
        with fixture(builds=2, max_retries=1) as fx:
            fx.trunk({"b.txt": "b\nexhausted\n"})
            before = _state()
            self.assertEqual(before["retries"]["retries"], 1)
            res = fx.call()
            self.assertEqual((res["ok"], res["pushed"]), (True, True), res)
            self.assertEqual(res["before_patch_id"], res["after_patch_id"])  # the very same patch: still no carry
            self.assertEqual((res["verdict_continuous"], res["reverify_required"]), (False, True))
            self.assertEqual(res["verify_handoff"], {
                "tool": "factonio_spawn_verify", "repo": REPO, "workstream": WS, "change_id": PR,
                "head_sha": res["new_head_sha"], "impl_card_id": fx.builds[-1], "unit": "u1"})
            self.assertEqual(_state(), before)
            self.assertEqual((_rows("spawn_assessment"), len(_rows("spawn_build")), _rows("spawn_verify")),
                             ([], 2, []))  # only the two Builds the fixture spawned

    def test_a_conflict_stops_before_push_and_the_fix_spends_an_ordinary_retry(self):
        with fixture(builds=2, max_retries=5, feature=[_lines(l10="line 10\nfeature entry")]) as fx:
            fx.trunk({"a.txt": _lines(l10="line 10\ntrunk entry", l20="trunk far edit")})
            before = _state()
            stop = self.assert_conflict(fx)
            self.assertNotIn("feature entry", json.dumps(stop))  # no file bodies
            self.assertEqual(_state(), before)  # no automatic Build, assessment or Retry
            self.assert_fix_spends_one_retry(before["retries"])

    def test_a_real_fix_at_the_limit_follows_the_existing_limit_flow(self):
        with fixture(builds=2, max_retries=1) as fx:
            fx.trunk({"b.txt": "b\nmoved\n"})
            self.assertTrue(fx.call()["ok"])
            out = json.loads(_tools()["factonio_spawn_build"]["handler"](
                {"repo": REPO, "workstream": WS, "title": "Fix", "body": "Fix + rebase", "unit": "u1"}))
            self.assertIs(out["ok"], False)
            self.assertEqual({k: out["retry_limit"][k] for k in ("retries_used", "max_retries")},
                             {"retries_used": 1, "max_retries": 1})

    def test_multi_commit_change_replays_every_commit_in_order(self):
        texts = [_lines(l3="c1"), _lines(l3="c1", l7="c2"), _lines(l3="c1", l7="c2", l12="c3")]
        with fixture(feature=texts) as fx:
            originals = _git(fx.origin, "rev-list", "--reverse", f"main..{fx.head}").split()
            main = fx.trunk({"b.txt": "b\nx\n"})
            res = fx.call()
            self.assertTrue(res["ok"], res)
            replayed = _git(fx.origin, "rev-list", "--reverse", "--parents", f"{main}..{res['new_head_sha']}").splitlines()
            self.assertEqual(len(replayed), 3)
            self.assertEqual(replayed[0].split()[1], main)
            for (old, row) in zip(originals, replayed, strict=True):
                new = row.split()[0]
                self.assertEqual(_git(fx.origin, "log", "-1", "--format=%B%an%ad", new),
                                 _git(fx.origin, "log", "-1", "--format=%B%an%ad", old))
                self.assertEqual(_blob(fx, new), _blob(fx, old))
            self.assertEqual(res["commits"], 3)


class TestScope(Refusals, unittest.TestCase):
    """Invalid requests, conflicts, contamination, stale pins, handoffs, destinations and errors: nothing is sent
    unless proven."""

    def setUp(self) -> None:
        _isolate_tempdir(self)

    def test_invalid_requests_are_refused_before_any_git_or_forge_call(self):
        res = {"commit_sha": SHA_X, "path": "a.txt", "choice": "union"}
        bad = {
            "string flag": {"rebase_only": "true"}, "bool change": {"change_id": True}, "text change": {"change_id": "7"},
            "zero change": {"change_id": 0}, "short head": {"expected_head_sha": "abc123"},
            "blank card": {"impl_card_id": " "}, "bad workstream": {"workstream": "../x"},
            "dry_run text": {"dry_run": "yes"}, "short base": {"expected_base_sha": "abc"},
            "resolutions": {"expected_base_sha": SHA_X, "resolutions": [res]}, "empty resolutions": {"resolutions": []},
            **{f"legacy {k}": {k: v} for k, v in (("parent_change_id", 5), ("new_base", "main"), ("push", True),
                                                   ("retarget", False), ("from_branch", "x"), ("old_base_sha", SHA_X),
                                                   ("verified_head_sha", SHA_X), ("patch", "diff"))},
        }
        with fixture() as fx:
            fx.trunk({"b.txt": "b\n2\n"})
            for name, args in bad.items():
                with self.subTest(name), mock.patch("factonio.repos.rebase_only.inspect_pr_gate") as gate:
                    out = fx.call(**args)
                    self.assertIs(out["ok"], False, out)
                    gate.assert_not_called()
            self.assertIn("impl_card_id", fx.call(impl_card_id=None)["error"])
            for stray, needle in (({"impl_card_id": "t_x"}, "only apply with rebase_only"),
                                  ({"expected_head_sha": SHA_X}, "only apply with rebase_only"),
                                  ({"resolutions": []}, "resolutions is not accepted")):
                with self.subTest(outside_mode=stray), mock.patch("factonio.entrypoints.agent_tools.restack_pr") as one:
                    out = fx.call(rebase_only=False, **stray)
                    self.assertIs(out["ok"], False)
                    self.assertIn(needle, out["error"])
                    one.assert_not_called()
            self.assertEqual((fx.origin_ref(BRANCH), _rows("rebase_change"), fx.gh.calls), (fx.head, [], []))

    def test_a_head_outside_the_lineage_is_refused_whatever_its_patch_id_or_label(self):
        with fixture() as fx:
            main = fx.trunk({"b.txt": "b\nnew\n"})
            _git(fx.seed, "checkout", "-q", "-B", "manual", main)
            clean = _commit(fx.seed, {"a.txt": _lines(l5="feature line 5")}, "feature 0")  # identical patch-id
            dirty = _commit(fx.seed, {"a.txt": _lines(l5="feature line 5", l15="sneaky")}, "rebase only, honest")
            for head in (clean, dirty):
                with self.subTest(head=head):
                    fx.push_branch(head)
                    for expected in (fx.head, head):
                        self.assert_refused(fx, fx.call(expected_head_sha=expected), "ordinary Retry", head=head)

    def test_every_conflict_stops_before_push_and_no_driver_or_choice_resolves_it(self):
        cases = {
            "content": ([_lines(l5="feature 5")], {"a.txt": _lines(l5="trunk 5")}),
            "drivers": ([_lines(l5="feature 5")], {"a.txt": _lines(l5="trunk 5"),
                                                   ".gitattributes": "a.txt merge=union\n*.txt merge=mine\n"}),
            "modify/delete": ([_lines(l5="feature 5")], {"a.txt": None}),
        }
        for name, (feature, files) in cases.items():
            with self.subTest(name), fixture(feature=feature) as fx:
                _git(fx.local, "config", "merge.mine.driver", "cp %B %A")  # would silently keep one side
                _git(fx.local, "config", "rerere.enabled", "true")
                if files.get("a.txt") is None:
                    _git(fx.seed, "checkout", "-q", "main")
                    _git(fx.seed, "rm", "-q", "a.txt")
                    _commit(fx.seed, {}, "drop a")
                    _git(fx.seed, "push", "-q", "origin", "main")
                else:
                    fx.trunk(files)
                for args in ({}, {"dry_run": True}):
                    out = self.assert_conflict(fx, **args)
                choice = fx.call(expected_base_sha=out["base_sha"],
                                 resolutions=[{"commit_sha": fx.head, "path": "a.txt", "choice": "change"}])
                self.assertEqual((choice["ok"], fx.origin_ref(BRANCH)), (False, fx.head))
                self.assertIn("resolutions is not accepted", choice["error"])

    def test_stale_pins_refuse_and_preserve_newer_work(self):
        with fixture() as fx:
            main = fx.trunk({"b.txt": "b\nfirst\n"})
            preview = fx.call(dry_run=True)
            self.assertEqual((preview["ok"], preview["base_sha"]), (True, main))
            newer = fx.trunk({"b.txt": "b\nlater\n"})
            moved = fx.call(expected_base_sha=main)
            self.assert_refused(fx, moved, "base moved")
            self.assertEqual(moved["base_sha"], newer)
            _git(fx.seed, "checkout", "-q", fx.head)
            work = _commit(fx.seed, {"c.txt": "newer work\n"}, "newer work")
            fx.push_branch(work)
            self.assert_refused(fx, fx.call(), "not its proven head", head=work)

    def test_binding_and_change_shape_refusals_send_nothing(self):
        with fixture() as fx:
            fx.trunk({"b.txt": "b\n1\n"})
            self.assert_refused(fx, fx.call(impl_card_id=fx.build(ws="acme-other")), "not a Card of Workstream")
            self.assert_refused(fx, fx.call(impl_card_id=fx.build(pr=8)), "recorded Change #8")
            fx.builds.append(fx.build())
            for attr, value, needle in (("base", "feat/parent", "stacked Changes"), ("state", "CLOSED", "OPEN Change"),
                                        ("cross", None, "fork"), ("cross", True, "fork")):
                with self.subTest(attr=attr, value=value):
                    setattr(fx.gh, attr, value)
                    self.assert_refused(fx, fx.call(), needle)
                    fx.gh.state, fx.gh.base, fx.gh.cross = "OPEN", "main", False
            superseded = fx.builds[-1]
            fx.builds.append(fx.build(status="running"))
            for card, needle in ((superseded, "not the newest Build"), (fx.builds[-1], "not done")):
                self.assert_refused(fx, fx.call(impl_card_id=card), needle)

    def test_only_the_newest_completed_runs_own_change_handoff_authorizes_an_update(self):
        url = f"https://github.com/{REPO}/pull/{PR}"
        cases = {"unreadable": ("{bad json", "cannot be read"), "array": ("[7]", "cannot be read"),
                 "no_host": ({"repo": REPO, "pr_number": PR}, "identifies no forge host"),
                 "number_only": ({"pr_number": PR}, "identifies no forge host"),
                 "empty": ("{}", "handed off nothing"), "missing": (None, "handed off nothing"),
                 "other_repo": ({"repo": "evil/other"}, "no numbered Change"),
                 "other_repo_same_change": ({"repo": "evil/other", "pr_number": PR}, "another one"),
                 "other_change": ({"repo": REPO, "pr_number": 8}, "recorded Change #8"),
                 "other_url": ({"repo": REPO, "pr_number": PR, "published_pr": "https://github.com/evil/other/pull/7"},
                               "forge host"),
                 "other_host": ({"repo": REPO, "pr_number": PR, "published_pr": f"https://ghe.example.com/{REPO}/pull/7"},
                                "forge host"),
                 "gitlab_url": ({"repo": REPO, "pr_number": PR, "pr_url": f"https://gitlab.com/{REPO}/-/merge_requests/7"},
                                "forge host"),
                 "trailing_slash": ({"pr_number": PR, "published_pr": url + "/"}, "forge host"),
                 "stale_head": ({"repo": REPO, "pr_number": PR, "head_sha": SHA_X, "published_pr": url},
                                "not its proven head")}
        for label, (meta, needle) in cases.items():
            with self.subTest(label), fixture() as fx:
                fx.trunk({"b.txt": "b\nnew\n"})
                _latest_run(fx, json.dumps({"head_sha": fx.head, **meta}) if isinstance(meta, dict) else meta)
                before = _state()
                out = fx.call()
                self.assert_refused(fx, out, needle)
                self.assertEqual(_state(), before)
                # only a recorded handoff that cannot be decoded is unknown state; absent or readable evidence is not
                self.assertEqual(out.get("blocked_by"), "state_unknown" if label in ("unreadable", "array") else None)
        with fixture() as fx:  # the agreeing control, with every identity field present, is sent
            fx.trunk({"b.txt": "b\nnew\n"})
            _latest_run(fx, json.dumps({"repo": REPO, "pr_number": PR, "head_sha": fx.head, "branch": BRANCH,
                                        "published_pr": url, "pr_url": url}))
            self.assertEqual(fx.call()["pushed"], True)

    def test_a_published_local_build_is_refused_even_with_a_matching_active_publication(self):
        from factonio import trail
        from factonio.orchestrator import spawn_build_card

        for how in ("metadata", "stamp"):
            with self.subTest(how), fixture() as fx:
                fx.trunk({"b.txt": "b\nnew\n"})
                local = {"repo": REPO, "branch": BRANCH, "head_sha": fx.head, "base_branch": "main"}
                if how == "stamp":  # a stamped local Build whose later handoff even names the Change
                    local = {**local, "pr_number": PR}
                    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
                        conn.execute("UPDATE tasks SET body = replace(body, '- Unit: `u1`', ?) WHERE id = ?", (
                            f"- Unit: `u1`\n- Local branch target: `{BRANCH}` (base=`main`, head=`{fx.head}`)",
                            fx.builds[-1]))
                _latest_run(fx, json.dumps(local))
                trail.record_transition("publish_change", workstream=WS, repo_slug=SLUG, phase="gate",
                                        result="published", evidence={"repo": REPO, "change_id": PR, "branch": BRANCH,
                                                                      "head_sha": fx.head})
                before = _state()
                self.assert_refused(fx, fx.call(), "never makes a local Build eligible")
                self.assertEqual((_state(), _resume_head(fx)), (before, fx.head))
                self.assertTrue(spawn_build_card(REPO, WS, "Rebase", "Rebase the Change", unit="u1")["task_id"])

    def test_unsupported_histories_and_generated_overlap_are_refused(self):
        with fixture() as fx:
            gen = fx.trunk({".gitattributes": "gen.txt linguist-generated=true\n", "gen.txt": LINES})
            _git(fx.seed, "checkout", "-q", "-B", "gen", gen)
            head = _commit(fx.seed, {"gen.txt": _lines(l3="change gen")}, "regenerate")
            fx.push_branch(head)
            fx.builds.append(fx.build(head=head))
            fx.trunk({"gen.txt": _lines(l18="trunk gen")})  # a clean text merge of generated output
            self.assert_refused(fx, fx.call(expected_head_sha=head), "only an ordinary Build Retry", head=head)
            _git(fx.seed, "checkout", "-q", "-B", "side", gen)
            side = _commit(fx.seed, {"s.txt": "s\n"}, "side")
            _git(fx.seed, "checkout", "-q", head)
            _git(fx.seed, "merge", "-q", "--no-ff", "-m", "merge side", side)
            merged = _git(fx.seed, "rev-parse", "HEAD")
            fx.push_branch(merged)
            fx.builds.append(fx.build(head=merged))
            self.assert_refused(fx, fx.call(expected_head_sha=merged), "linear", head=merged)

    def test_an_empty_overall_change_refuses_whether_or_not_its_base_moved(self):
        for drift in (False, True):
            with self.subTest(drift=drift), fixture(feature=[_lines(l5="feature"), LINES]) as fx:  # edit, then revert
                if drift:
                    fx.trunk({"b.txt": "b\nnew\n"})
                self.assertEqual(_git(fx.origin, "diff", f"main...{BRANCH}", "--"), "")
                for args in ({}, {"dry_run": True}):
                    out = fx.call(**args)
                    self.assert_refused(fx, out, "the Change is empty on its base")
                    self.assertIs(out["noop"], False)

    def test_a_faulted_replay_step_refuses_and_the_unfaulted_replay_sends(self):
        real = shutil.which("git")
        with fixture() as fx:
            fx.trunk({"b.txt": "b\nfault\n"})
            fake = fx.home / "faulty-bin"
            fake.mkdir()
            (fake / "git").write_text("#!/bin/sh\nfor a in \"$@\"; do case \"$a\" in merge-tree|rebase|cherry-pick) "
                                      f"echo \"refused $a\" >&2; exit 97;; esac; done\nexec {real} \"$@\"\n")
            (fake / "git").chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}):
                self.assert_refused(fx, fx.call(), "git merge-tree failed")  # the replay step runs `git` from PATH
            res = fx.call()
            self.assertEqual((res["ok"], res["pushed"], fx.origin_ref(BRANCH)), (True, True, res["new_head_sha"]), res)

    def test_pause_and_unknown_state_refuse_before_any_forge_call(self):
        from factonio import trail
        from factonio.orchestrator.pause_actions import pause_workstream

        with fixture() as fx:
            fx.trunk({"b.txt": "b\np\n"})
            self.assertTrue(pause_workstream(WS)["ok"])
            out = fx.call()
            self.assertEqual((out["ok"], out.get("refused"), out["pushed"], fx.gh.calls), (False, True, False, []))
            trail.trail_db_path().write_bytes(b"not a sqlite database")
            out = fx.call()
            self.assertEqual((out["ok"], out["blocked_by"], fx.gh.calls), (False, "state_unknown", []))
            self.assertEqual(fx.origin_ref(BRANCH), fx.head)

    def test_a_failed_lease_sends_nothing_and_records_nothing(self):
        from factonio.repos import rebase_only as shell

        with fixture() as fx:
            fx.trunk({"b.txt": "b\nl\n"})
            _git(fx.seed, "checkout", "-q", fx.head)
            racer = _commit(fx.seed, {"r.txt": "race\n"}, "race")
            real = shell.run_git

            def racing(args: list[str], **kw: Any) -> Any:
                if "push" in args[:2]:
                    fx.push_branch(racer)
                return real(args, **kw)

            with mock.patch.object(shell, "run_git", racing):
                self.assert_refused(fx, fx.call(), "is settled as not sent", head=racer, attempted=True)
            self.assertEqual(_resolve(fx), (fx.head, None))  # a settled non-send changes nothing: the recorded head

    def test_an_unrecordable_attempt_refuses_before_the_push(self):
        from factonio.repos import rebase_only as shell

        real = shell.log_decision_once

        def unrecordable(decision: str, **kw: Any) -> Any:
            if kw.get("result") == "send_attempted":
                raise sqlite3.OperationalError("disk I/O error")
            return real(decision, **kw)

        with fixture() as fx:
            fx.trunk({"b.txt": "b\nmoved\n"})
            with mock.patch.object(shell, "log_decision_once", unrecordable):
                out = fx.call()
            self.assert_unknown_refusal(fx, out, "cannot record the attempt verifiably")

    def test_divergent_push_destination_refuses_before_write(self):
        configs = {"pushurl": [("remote", "set-url", "--push", "origin", "{other}")],
                   "two": [("config", "--add", "remote.origin.pushurl", "{origin}"),
                           ("config", "--add", "remote.origin.pushurl", "{other}")],
                   "mirror": [("config", "remote.origin.mirror", "true")]}
        for name, commands in configs.items():
            with self.subTest(name), fixture() as fx:
                other = fx.home / "other.git"
                _git(fx.home, "init", "-q", "--bare", "-b", "main", str(other))
                fx.trunk({"b.txt": "b\nmoved\n"})
                for cmd in commands:
                    _git(fx.local, *(c.format(other=other, origin=fx.origin) for c in cmd))
                self.assert_refused(fx, fx.call(), "nothing was sent")
                self.assertEqual(_git(other, "for-each-ref"), "")
        with fixture() as fx:  # a rewrite where the push runs (the operator's global config)
            other = fx.home / "other.git"
            _git(fx.home, "init", "-q", "--bare", "-b", "main", str(other))
            fx.trunk({"b.txt": "b\nmoved\n"})
            gitconfig = fx.home / "rewrite.gitconfig"
            gitconfig.write_text(f'[url "{other}"]\n\tpushInsteadOf = {fx.origin}\n', encoding="utf-8")
            with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(gitconfig)}):
                self.assert_refused(fx, fx.call(), "nothing was sent")
            self.assertEqual(_git(other, "for-each-ref"), "")

    def test_push_errors_timeouts_and_failed_readback_never_claim_a_send_or_disclose_the_destination(self):
        from factonio.repos import rebase_only as shell

        url = f"https://x-access-token:{SECRET}@github.com/{REPO}.git"

        def failing(outcome: Any) -> Any:
            real = shell.run_git

            def run(args: list[str], **kw: Any) -> Any:
                if "push" not in args[:2]:
                    return real(args, **kw)
                if isinstance(outcome, BaseException):
                    raise outcome
                return subprocess.CompletedProcess([*args, url], 1 if outcome else 128, outcome or "",
                                                   f"fatal: unable to access '{url}': 403")
            return run

        rejected = f"To {url}\n!\t{SHA_X}:refs/heads/{BRANCH}\t[remote rejected] (pre-receive hook declined)\nDone\n"
        for name, outcome, pushed in (("rejected", rejected, False), ("unreachable", None, None),
                                      ("timeout", subprocess.TimeoutExpired(["git", "push", url], 180), None),
                                      ("spawn", OSError(f"cannot run git push {url}"), None)):
            with self.subTest(name), fixture() as fx:
                fx.trunk({"b.txt": "b\nmoved\n"})
                with mock.patch.object(shell, "run_git", failing(outcome)):
                    out = fx.call()
                self.assertEqual((out["ok"], out["pushed"], out.get("reconcile_required", False)),
                                 (False, pushed, pushed is None), out)
                self.assertNotIn(SECRET, json.dumps(out))
                self.assertNotIn(str(fx.origin), json.dumps(out))
                self.assertEqual((fx.origin_ref(BRANCH), _kinds()),
                                 (fx.head, ["not_sent", "send_attempted"] if pushed is False else ["send_attempted"]))
                head, why = _resolve(fx)  # resume: a settled rejection keeps the head, an unsettled attempt reconciles
                self.assertEqual((out["reverify_required"], head, "reconcile_required" in str(why)),
                                 (pushed is None, None if pushed is None else fx.head, pushed is None))
                if pushed is None:  # an unsettled attempt is never pushed again before reconciliation
                    again = fx.call()
                    self.assertEqual((again["pushed"], again.get("reconcile_required"), _kinds()),
                                     (False, True, ["send_attempted"]))
        real = shell.run_git

        def lost_ack(args: list[str], **kw: Any) -> Any:  # the remote accepts the push, its answer is lost
            proc = real(args, **kw)
            if "push" not in args[:2]:
                return proc
            self.assertEqual(proc.returncode, 0, proc)
            return subprocess.CompletedProcess(args, 128, "", "fatal: the remote end hung up unexpectedly")

        for name, patch in (("stale forge", None), ("lost acknowledgement", lost_ack)):
            with self.subTest(name), fixture() as fx:  # the push lands, the registered Change does not show it
                fx.trunk({"b.txt": "b\nmoved\n"})
                fx.gh.frozen = fx.head
                with mock.patch.object(shell, "run_git", patch or real):
                    out = fx.call()
                self.assertEqual((out["ok"], out["pushed"], out["reconcile_required"], out["reverify_required"]),
                                 (False, None, True, True), out)
                self.assertNotIn("nothing was sent", out["error"])
                self.assertEqual((fx.origin_ref(BRANCH), _kinds(), out.get("verify_handoff")),
                                 (out["new_head_sha"], ["send_attempted"], None))

    def test_a_failed_confirmation_after_the_push_is_unknown_never_a_non_send(self):
        from factonio.repos import rebase_only as shell

        def malformed(fx: Fx) -> Any:
            gh = fx.gh

            def answer(args: list[str], **kw: Any) -> Any:  # valid until the remote moved, then unreadable
                proc = gh(args, **kw)
                if fx.origin_ref(BRANCH) != fx.head:
                    data = json.loads(proc.stdout)
                    data["data"]["repository"]["pullRequest"]["number"] = "unreadable"
                    return _proc(json.dumps(data))
                return proc
            return answer

        for how in ("malformed", "raising"):
            with self.subTest(how), fixture() as fx:
                fx.trunk({"b.txt": "b\nnew\n"})
                if how == "malformed":
                    fx.gh = malformed(fx)
                    out = fx.call()
                else:
                    with mock.patch.object(shell, "_readback", side_effect=RuntimeError("readback crashed")):
                        out = fx.call()
                self.assertEqual((out["ok"], out["pushed"], out.get("reconcile_required")), (False, None, True), out)
                self.assertEqual((fx.origin_ref(BRANCH), _kinds(), out.get("verify_handoff")),
                                 (out["new_head_sha"], ["send_attempted"], None))
                head, why = _resolve(fx)  # resume never adopts the unconfirmed head the Change now shows
                self.assertEqual((head, "has no confirmed outcome (reconcile_required)" in str(why)), (None, True))
                again = fx.call(expected_head_sha=out["new_head_sha"])  # never pushed or recorded again
                self.assertEqual((again["ok"], again["pushed"], _kinds()), (False, False, ["send_attempted"]))
                self.assertIn("reconcile", again["error"])

    def test_unreadable_live_forge_or_base_is_unknown_state_and_readable_refusals_are_not(self):
        from factonio.repos import rebase_only as shell

        for kind in ("forge", "base", "closed"):
            with self.subTest(kind), fixture() as fx:
                fx.trunk({"b.txt": "b\nnew\n"})
                before = _state()
                if kind == "forge":
                    fx.gh = lambda args, **kw: _proc("not-json")
                    with mock.patch("factonio.repos._graphql_sleep", lambda _: None):
                        out = fx.call()
                elif kind == "base":
                    with mock.patch.object(shell, "remote_branch_commit", return_value=None):
                        out = fx.call()
                else:
                    fx.gh.state = "CLOSED"
                    out = fx.call()
                self.assert_refused(fx, out, "OPEN Change" if kind == "closed" else "nothing was sent")
                self.assertEqual((out.get("blocked_by"), _state()),
                                 (None if kind == "closed" else "state_unknown", before))

    def test_the_live_default_branch_decides_and_must_match_the_registration(self):
        from factonio.foundation.ports import ForgeError
        from factonio.repos import rebase_only as shell

        with fixture() as fx:
            fx.trunk({"b.txt": "b\nnew\n"})
            fx.gh.default = "trunk"  # the forge's default moved; the Change still targets the registered main
            self.assert_refused(fx, fx.call(), "not the registered 'main'")
            fx.gh.default = None  # GitHub answered without its default branch
            self.assert_unknown_refusal(fx, fx.call(), "default branch cannot be read")
            for live, needle, blocked in (("trunk", "not the registered 'main'", None),
                                          (ForgeError("glab api failed"), "cannot be read", "state_unknown")):
                with self.subTest(live=live):  # another forge: its gate only repeats the registered default
                    forge = mock.Mock()
                    forge.inspect_repo.side_effect = live if isinstance(live, Exception) else None
                    forge.inspect_repo.return_value = mock.Mock(default_branch=live)
                    with mock.patch.object(shell, "repo_forge_id", return_value="gitlab"), \
                            mock.patch.object(shell, "repo_forge", return_value=forge):
                        out = fx.call()
                    self.assert_refused(fx, out, needle)
                    self.assertEqual(out.get("blocked_by"), blocked)
                    forge.inspect_repo.assert_called()
            fx.gh.default = "main"
            self.assertEqual(fx.call()["pushed"], True)

    def test_a_fetch_source_other_than_the_registered_repository_refuses(self):
        with fixture() as fx:
            registered = fx.trunk({"b.txt": "b\nreal trunk\n"})
            other, seed = fx.home / "other.git", fx.home / "other-seed"
            _git(fx.home, "clone", "-q", "--bare", str(fx.origin), str(other))
            _git(fx.home, "clone", "-q", str(other), str(seed))
            _commit(seed, {"wrong.txt": "other repository change\n"}, "other trunk")
            _git(seed, "push", "-q", "origin", "main")
            other_refs = _git(other, "for-each-ref")
            _git(fx.local, "remote", "set-url", "origin", str(other))  # fetch from a fork...
            _git(fx.local, "remote", "set-url", "--push", "origin", str(fx.origin))  # ...push to the registered repo
            for args in ({"dry_run": True}, {}):
                with self.subTest(**args):
                    self.assert_refused(fx, fx.call(**args), "fetches from another repository")
            self.assertEqual((fx.origin_ref("main"), _git(other, "for-each-ref")), (registered, other_refs))
            _git(fx.local, "remote", "set-url", "origin", str(fx.origin))  # agreeing source and destination
            res = fx.call()
            self.assertEqual((res["pushed"], res["base_sha"], _parents(fx, res["new_head_sha"])),
                             (True, registered, [registered]))


class TestVerification(Refusals, unittest.TestCase):
    """The Trail decision, idempotency, previews, reserved provenance, resume lineage and fresh Verify."""

    def setUp(self) -> None:
        _isolate_tempdir(self)

    def test_preview_sends_nothing_and_predicts_the_sent_head_exactly(self):
        with fixture() as fx:
            fx.trunk({"b.txt": "b\nq\n"})
            refs = _git(fx.local, "for-each-ref")
            preview = fx.call(dry_run=True)
            self.assertEqual((preview["ok"], preview["pushed"], preview["dry_run"], preview["reverify_required"],
                              preview.get("verify_handoff")), (True, False, True, False, None), preview)
            self.assertEqual((fx.origin_ref(BRANCH), _rows("rebase_change"), _git(fx.local, "for-each-ref")),
                             (fx.head, [], refs))
            self.assertEqual(_git(fx.local, "worktree", "list", "--porcelain").count("worktree "), 1)
            sent = fx.call()
            self.assertEqual(sent["new_head_sha"], preview["new_head_sha"])

    def test_one_system_decision_links_the_update_and_repeats_never_send_again(self):
        from factonio.projections import ledger, taxonomy
        from factonio.verification import rebase_only as core

        with fixture() as fx:
            main = fx.trunk({"b.txt": "b\nr\n"})
            res = fx.call(card_id="t_orch")
            row = _sent()[0]
            self.assertEqual((row["result"], row["phase"], row["workstream"], row["card_id"], res["trail_decision_id"]),
                             ("reverify_required", "gate", WS, "t_orch", row["id"]))
            ev = row["evidence"]
            self.assertEqual({k: ev[k] for k in ("repo", "change_id", "unit", "build_card_id", "head_branch",
                                                 "old_head_sha", "new_head_sha", "base_branch", "base_sha",
                                                 "merge_base", "proof", "pushed", "verdict_continuous",
                                                 "reverify_required")},
                             {"repo": REPO, "change_id": PR, "unit": "u1", "build_card_id": fx.builds[-1],
                              "head_branch": BRANCH, "old_head_sha": fx.head, "new_head_sha": res["new_head_sha"],
                              "base_branch": "main", "base_sha": main, "merge_base": fx.init, "proof": "clean_replay",
                              "pushed": True, "verdict_continuous": False, "reverify_required": True})
            self.assertEqual((row["id"], core.is_factonio_row(row)), (core.provenance_id(WS, ev), True))
            pending = next(r for r in _rows("rebase_change") if r["result"] == "send_attempted")  # just before the push
            self.assertEqual((pending["id"], core.is_sent_row(pending), pending["evidence"]["pushed"]),
                             (core.provenance_id(WS, pending["evidence"], "send_attempted"), False, None))
            self.assertEqual({k: pending["evidence"][k] for k in ("old_head_sha", "new_head_sha", "base_sha")},
                             {k: ev[k] for k in ("old_head_sha", "new_head_sha", "base_sha")})
            self.assertEqual(taxonomy.classify("rebase_change").category, "gate")
            item = ledger.build_item(row, superseded_by=[], registered=[], flags={})
            self.assertEqual((item["label"], item["category"]), ("Rebase-only update (no Retry)", "gate"))

            again = fx.call()
            self.assertEqual((again["ok"], again["pushed"], again["already_applied"]), (False, False, True))
            current = fx.call(expected_head_sha=res["new_head_sha"])
            self.assertEqual((current["ok"], current["noop"], current["pushed"], current["verdict_continuous"],
                              current["reverify_required"], current.get("verify_handoff")),
                             (True, True, False, False, False, None))
            self.assertEqual((_kinds(), fx.origin_ref(BRANCH)), (["reverify_required", "send_attempted"],
                                                                 res["new_head_sha"]))

            later = fx.trunk({"b.txt": "b\nr\ns\n"})
            second = fx.call(expected_head_sha=res["new_head_sha"])  # a proven successor rebases again
            self.assertEqual((second["ok"], second["base_sha"], len(_sent())), (True, later, 2))

            log = _tools()["factonio_log_decision"]["handler"]
            forged = json.loads(log({"decision": "rebase_change", "workstream": WS, "why": "x"}))
            self.assertIs(forged["ok"], False)
            self.assertEqual((len(_sent()), len(_rows("rebase_change"))), (2, 4))

    def test_a_same_named_historical_note_never_extends_lineage_or_any_gate(self):
        from factonio import trail
        from factonio.projections import ledger
        from factonio.repos import publish_verify
        from factonio.verification import pause

        with fixture() as fx:
            main = fx.trunk({"b.txt": "b\nmoved\n"})
            _git(fx.seed, "checkout", "-q", "-B", "manual", main)
            manual = _commit(fx.seed, {"a.txt": _lines(l5="feature line 5")}, "feature 0")
            fx.push_branch(manual)
            evidence = {"repo": REPO, "change_id": PR, "unit": "u1", "build_card_id": fx.builds[-1],
                        "head_branch": BRANCH, "old_head_sha": fx.head, "new_head_sha": manual, "base_sha": main,
                        "pushed": True}
            note = trail.log_decision("rebase_change", workstream=WS, repo_slug=SLUG, phase="gate",  # pre-reservation
                                      evidence=evidence, result="reverify_required")
            out = fx.call(expected_head_sha=manual)
            self.assertEqual((out["ok"], out["pushed"]), (False, False))
            self.assertIn("not its proven head", out["error"])
            self.assertEqual((_resume_head(fx), fx.origin_ref(BRANCH)), (fx.head, manual))  # legacy: recorded head
            self.assertEqual(pause.forge_operations([note], ""), [])
            self.assertIs(publish_verify.rebase_maintained(REPO, PR, manual), False)
            item = ledger.build_item(note, superseded_by=[], registered=[], flags={})  # never shown as a rebase
            self.assertEqual((item["label"], item["category"]), ("Rebase change", "system"))

    def test_a_restack_named_note_never_authorizes_a_send(self):
        from factonio import trail
        from factonio.verification import rebase_only as core

        with fixture() as fx:
            _git(fx.seed, "checkout", "-q", BRANCH)
            manual = _commit(fx.seed, {"a.txt": _lines(l5="feature line 5", l15="manual fix")}, "manual fix")
            fx.push_branch(manual)
            fx.trunk({"b.txt": "b\nnew trunk\n"})
            self.assert_refused(fx, fx.call(expected_head_sha=manual), "not its proven head", head=manual)
            link = {"repo": REPO, "change_id": PR, "old_head_sha": fx.head, "new_head_sha": manual, "pushed": True,
                    "dry_run": False}
            shaped = {**{k: False for k in core.LEGACY_EVIDENCE_KEYS}, **link, "head_branch": BRANCH}
            notes = {"human note": ("note", "human", link), "owner CLI": ("gate", "cli", shaped),
                     "note kind": ("gate", "orchestrator", {**shaped, "decision_kind": "note"}),
                     "partial evidence": ("gate", "orchestrator", link)}
            for name, (phase, actor, evidence) in notes.items():
                with self.subTest(name):  # historical rows from before the name was reserved
                    trail.log_decision("restack_change", workstream=WS, repo_slug=SLUG, phase=phase, actor=actor,
                                       why="historical user note", result="continuous", evidence=evidence)
                    self.assert_refused(fx, fx.call(expected_head_sha=manual), "not its proven head", head=manual)
                    self.assertEqual(_blob(fx, fx.origin_ref(BRANCH)), _lines(l5="feature line 5", l15="manual fix"))

    def test_exact_head_verify_and_stale_landing_refusal(self):
        from factonio.repos import publish_verify

        with fixture() as fx:
            fx.trunk({"b.txt": "b\nmoved\n"})
            cards = _checks(fx.head)
            res = fx.call()
            new = res["new_head_sha"]
            _git(fx.local, "fetch", "-q", "origin")

            def gate(**kw: Any) -> Optional[str]:
                return publish_verify.verify_state_refusal(REPO, PR, head_sha=new, cwd=fx.local, base_branch="main",
                                                           **kw)

            for kw in ({}, {"allow_patch_continuity": True}):
                self.assertIn("rebase-only update replaced", str(gate(**kw)))
            with mock.patch.object(publish_verify, "_maintenance_refusal", return_value=(False, None)):
                self.assertIsNone(gate(allow_patch_continuity=True))  # the patches really match: only the row refuses
            with mock.patch("factonio.repos.build_records.send_history_rows", side_effect=sqlite3.OperationalError("x")):
                self.assertIn("cannot be read", str(gate(allow_patch_continuity=True)))
            _recheck(cards, None)  # a legacy pass that records no head never vouches for a maintained Change
            self.assertIn("records no head", str(gate()))
            _recheck(cards, new)
            self.assertIsNone(gate(allow_patch_continuity=True))  # a fresh Verdict at the exact new head lands

    def test_no_verdict_from_before_a_maintained_send_lands_it_in_either_order(self):
        from factonio.repos import publish_verify

        for order in ("legacy_then_maintenance", "maintenance_then_legacy"):
            with self.subTest(order), fixture() as fx:
                cards, legacy_first = _checks(fx.head), order.startswith("legacy")
                fx.trunk({"b.txt": "b\nfirst\n"})
                first = fx.legacy_restack() if legacy_first else fx.call()
                self.assertEqual((first["ok"], first["pushed"]), (True, True), first)
                fx.trunk({"b.txt": "b\nfirst\nsecond\n"})
                last = fx.call(expected_head_sha=first["new_head_sha"]) if legacy_first else fx.legacy_restack()
                self.assertEqual((last["ok"], last["pushed"]), (True, True), last)
                live = last["new_head_sha"]
                _git(fx.local, "fetch", "-q", "origin")
                bind = publish_verify.head_binding(live, allow_patch_continuity=True, cwd=fx.local, base_branch="main",
                                                   maintained_change=publish_verify.rebase_maintained(REPO, PR, live))
                for verdict_head in (fx.head, first["new_head_sha"]):  # the lineage ancestor and the direct predecessor
                    with self.subTest(verdict_head=verdict_head):
                        self.assertIn("rebase-only update replaced", str(bind(verdict_head)))
                self.assert_fresh_verify_lands(fx, cards, live)
        with fixture() as fx:  # unrelated legacy-only continuity keeps its contract
            _checks(fx.head)
            fx.trunk({"b.txt": "b\nfirst\n"})
            legacy = fx.legacy_restack()
            self.assertIsNone(_landing(fx, legacy["new_head_sha"]))

    def test_an_attempted_send_needs_exact_head_verify_and_an_unsettled_one_reconciles(self):
        from factonio.repos import publish_verify
        from factonio.repos import rebase_only as shell

        real = shell.log_decision_once

        def unrecordable(decision: str, **kw: Any) -> Any:
            if kw.get("result") == "reverify_required":
                raise sqlite3.OperationalError("disk I/O error")
            return real(decision, **kw)

        for how in ("confirmed", "unconfirmed", "unrecorded"):
            with self.subTest(how), fixture() as fx:
                fx.trunk({"b.txt": "b\nmoved\n"})

                def gate() -> Any:
                    return publish_verify.verify_state_outcome(REPO, PR, head_sha=fx.origin_ref(BRANCH), cwd=fx.local,
                                                               base_branch="main", allow_patch_continuity=True)

                self.assertEqual((gate().untracked, gate().refusal), (True, None))  # before any attempt: untracked
                fx.gh.frozen = fx.head if how == "unconfirmed" else None
                with mock.patch.object(shell, "log_decision_once", unrecordable if how == "unrecorded" else real):
                    out = fx.call()
                self.assertEqual((out["ok"], out["pushed"], out.get("reconcile_required", False)),
                                 {"confirmed": (True, True, False), "unconfirmed": (False, None, True),
                                  "unrecorded": (False, True, True)}[how], out)
                self.assertNotEqual(fx.origin_ref(BRANCH), fx.head)  # the push landed every time
                self.assertIn("send_attempted", _kinds())
                untracked = gate()
                self.assertEqual((untracked.untracked, "rebase-only update replaced" in str(untracked.refusal)),
                                 (False, True))
                head, why = _resolve(fx)
                if how == "confirmed":  # resume follows the confirmed send, landing needs a fresh round at it
                    self.assertEqual((head, why), (fx.origin_ref(BRANCH), None))
                    self.assert_fresh_verify_lands(fx, _checks(fx.head), fx.origin_ref(BRANCH))
                    continue
                self.assertEqual((head, "reconcile_required" in str(why)), (None, True))  # neither A nor B
                fx.gh.frozen = None
                _checks(fx.origin_ref(BRANCH))  # even a passing round at the head the Change shows lands nothing
                self.assertIn("has no confirmed outcome (reconcile_required)", str(_landing(fx, fx.origin_ref(BRANCH))))

    def test_a_later_send_back_to_an_earlier_head_resumes_at_that_sent_head(self):
        from factonio.repos import restack_pr

        dates = {"GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z"}
        with mock.patch.dict(os.environ, dates), fixture() as fx:
            base1 = fx.trunk({"b.txt": "b\nfirst\n"})
            _git(fx.seed, "push", "-q", "origin", f"{base1}:refs/heads/previous")
            first = fx.call()
            self.assertTrue(first["ok"], first)
            base2 = fx.trunk({"b.txt": "b\nfirst\nsecond\n"})
            last = fx.call(expected_head_sha=first["new_head_sha"])
            self.assertTrue(last["ok"], last)
            with fx.forge():  # a real lease-guarded legacy restack back onto the earlier base
                rollback = restack_pr(REPO, PR, new_base="previous", old_base_sha=base2, retarget=False, workstream=WS)
            self.assertEqual((rollback["ok"], rollback["pushed"], rollback["old_head_sha"], rollback["new_head_sha"]),
                             (True, True, last["new_head_sha"], first["new_head_sha"]), rollback)
            self.assertEqual((_resume_head(fx), fx.origin_ref(BRANCH)), (first["new_head_sha"],) * 2)

    def test_a_pushed_legacy_restack_whose_retarget_failed_still_moves_resume(self):
        from factonio.repos import restack_pr

        with fixture() as fx:
            main = fx.trunk({"b.txt": "b\nfirst\n"})
            first = fx.call()
            self.assertTrue(first["ok"], first)
            _git(fx.seed, "checkout", "-q", "-B", "next", main)
            _commit(fx.seed, {"n.txt": "next\n"}, "next")
            _git(fx.seed, "push", "-q", "origin", "next")
            fx.gh.edit_rc = 1
            with fx.forge():
                moved = restack_pr(REPO, PR, new_base="next", old_base_sha=main, workstream=WS)
            self.assertEqual((moved["ok"], moved["pushed"], moved["retargeted"]), (False, True, False), moved)
            self.assertEqual(_rows("restack_change")[0]["result"], "error")
            self.assertEqual((_resume_head(fx), fx.origin_ref(BRANCH)), (moved["new_head_sha"],) * 2)

    def test_a_redacted_branch_name_keeps_both_receipts_provable(self):
        from factonio.repos import publish_verify
        from factonio.verification import rebase_only as core

        branch = "feature/threshold-output"  # a valid name the Trail stores as [redacted]
        with mock.patch.object(sys.modules[__name__], "BRANCH", branch), fixture() as fx:
            fx.trunk({"b.txt": "b\nmoved\n"})
            cards = _checks(fx.head)
            res = fx.call()
            self.assertEqual((res["ok"], res["pushed"], fx.origin_ref(branch)), (True, True, res["new_head_sha"]), res)
            rows = _rows("rebase_change")
            self.assertEqual(sorted((r["result"], r["evidence"]["head_branch"], core.is_factonio_row(r)) for r in rows),
                             [("reverify_required", "[redacted]", True), ("send_attempted", "[redacted]", True)])
            self.assertEqual(res["trail_decision_id"], next(r["id"] for r in rows if r["result"] == "reverify_required"))
            self.assertIs(publish_verify.rebase_maintained(REPO, PR, res["new_head_sha"]), True)
            self.assertEqual(_resume_head(fx), res["new_head_sha"])
            self.assert_fresh_verify_lands(fx, cards, res["new_head_sha"])

    def test_a_genuine_repeat_after_a_rollback_is_a_new_occurrence(self):
        from factonio.repos import restack_pr

        dates = {"GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z"}
        with mock.patch.dict(os.environ, dates), fixture() as fx:
            base1 = fx.trunk({"b.txt": "b\nfirst\n"})
            _git(fx.seed, "push", "-q", "origin", f"{base1}:refs/heads/previous")
            first = fx.call()
            self.assertTrue(first["ok"], first)
            base2 = fx.trunk({"b.txt": "b\nfirst\nsecond\n"})
            second = fx.call(expected_head_sha=first["new_head_sha"])
            self.assertTrue(second["ok"], second)
            with fx.forge():  # a real legacy rollback C -> B
                rollback = restack_pr(REPO, PR, new_base="previous", old_base_sha=base2, retarget=False, workstream=WS)
            self.assertEqual((rollback["ok"], rollback["new_head_sha"]), (True, first["new_head_sha"]), rollback)
            repeated = fx.call(expected_head_sha=first["new_head_sha"])  # the same B -> C, really sent again
            self.assertEqual((repeated["ok"], repeated["pushed"], repeated["new_head_sha"]),
                             (True, True, second["new_head_sha"]), repeated)
            self.assertNotEqual(repeated["trail_decision_id"], second["trail_decision_id"])
            self.assertEqual((len(_sent()), _kinds().count("send_attempted")), (3, 3))
            self.assertEqual((_resume_head(fx), fx.origin_ref(BRANCH)), (second["new_head_sha"],) * 2)
            stale = fx.call(expected_head_sha=first["new_head_sha"])  # a stale repeat stays a non-send
            self.assertEqual((stale["ok"], stale["pushed"], stale["already_applied"], len(_sent())),
                             (False, False, True, 3))

    def test_a_superseding_build_keeps_its_head_after_older_mixed_sends(self):
        with fixture() as fx:
            fx.trunk({"b.txt": "b\nfirst\n"})
            first = fx.call()
            self.assertTrue(first["ok"], first)
            fx.trunk({"b.txt": "b\nfirst\nsecond\n"})
            legacy = fx.legacy_restack()
            self.assertEqual((legacy["ok"], legacy["pushed"]), (True, True), legacy)
            _git(fx.seed, "fetch", "-q", "origin", BRANCH)
            _git(fx.seed, "checkout", "-q", legacy["new_head_sha"])
            fixed = _commit(fx.seed, {"fix.txt": "real fix\n"}, "budgeted fix")
            fx.push_branch(fixed)
            fx.builds.append(fx.build(head=fixed))
            self.assert_superseding_head(fx, fixed, _rows("restack_change")[0]["ts"])
        with fixture() as fx:  # the newer Build restores an earlier real tip B after the old Build's A -> B -> C
            fx.trunk({"b.txt": "b\nfirst\n"})
            b = fx.call()["new_head_sha"]
            fx.trunk({"b.txt": "b\nfirst\nsecond\n"})
            self.assertTrue(fx.legacy_restack()["pushed"])
            _git(fx.seed, "fetch", "-q", "origin", b)
            fx.push_branch(b)
            fx.builds.append(fx.build(head=b))
            self.assert_superseding_head(fx, b, _rows("restack_change")[0]["ts"])
            fx.trunk({"b.txt": "b\nfirst\nsecond\nthird\n"})
            res = fx.call(expected_head_sha=b)  # its own recorded head is never refused for the old Build's send
            self.assertEqual((res["ok"], res["pushed"], res["old_head_sha"]), (True, True, b), res)

    def assert_superseding_head(self, fx: Fx, head: str, row_ts: str) -> None:
        """Resume targets the newer Build's live ``head`` whatever its completion time (missing, equal or skewed)."""
        for completed_at in ("keep", None, "equal", 1, 9999999999):
            with self.subTest(completed_at=completed_at):
                self.assertEqual(_resume_head(fx, completed_at=completed_at, equal_to=row_ts), head)

    def test_mixed_sent_updates_resume_at_the_last_link(self):
        for order in ("maintenance_then_legacy", "legacy_then_maintenance"):
            with self.subTest(order), fixture() as fx:
                fx.trunk({"b.txt": "b\nfirst\n"})
                if order == "maintenance_then_legacy":
                    first = fx.call()
                    self.assertTrue(first["ok"], first)
                    self.assertEqual(_resume_head(fx), first["new_head_sha"])
                    fx.trunk({"b.txt": "b\nfirst\nsecond\n"})
                    last = fx.legacy_restack()
                    self.assertEqual((last["ok"], last["pushed"]), (True, True), last)
                else:
                    first = fx.legacy_restack()
                    self.assertEqual((first["ok"], first["pushed"]), (True, True), first)
                    fx.trunk({"b.txt": "b\nfirst\nsecond\n"})
                    last = fx.call(expected_head_sha=first["new_head_sha"])  # a proven legacy send is in the lineage
                    self.assertTrue(last["ok"], last)
                self.assertEqual(_resume_head(fx), last["new_head_sha"])
                self.assertEqual(fx.origin_ref(BRANCH), last["new_head_sha"])
                self.assertTrue(_needs_live(fx))  # after a rebase-only send resume reads the Change's live head

    def test_resume_follows_the_proven_tip_and_reconciles_an_unreadable_live_head(self):
        from factonio import trail

        with fixture() as fx:
            fx.trunk({"b.txt": "b\nfirst\n"})
            first = fx.call()
            self.assertTrue(first["ok"], first)
            trail.record_transition("restack_change", workstream="", repo_slug=SLUG, phase="gate", result="continuous",
                                    evidence={"change_id": PR, "old_head_sha": fx.head, "new_head_sha": "c" * 40,
                                              "pushed": True, "dry_run": False})  # an unattributable send: no link
            self.assertEqual(_resolve(fx), (first["new_head_sha"], None))
            out = fx.call(expected_head_sha=first["new_head_sha"])  # already current: nothing to send
            self.assertEqual((out["ok"], out["noop"], out["pushed"], out["reverify_required"]), (True, True, False, False))
            fx.gh.unreadable = True  # the live head cannot be read: reconcile, never a guess
            with mock.patch("factonio.repos._graphql_sleep", lambda _: None):
                head, why = _resolve(fx)
                self.assertEqual((head, "reconcile_required" in str(why)), (None, True))
                self.assertEqual(_due(fx)[0], [])

    def test_resume_and_pause_reports_target_the_sent_head(self):
        from factonio.orchestrator import pause_resume
        from factonio.verification import pause

        with fixture() as fx:
            fx.trunk({"b.txt": "b\nz\n"})
            res = fx.call()
            facts = [f for f in pause_resume._sends(REPO) if f.get("decision") == "rebase_change"
                     and f["result"] == "reverify_required"]  # the pending attempt before it links nothing
            self.assertEqual([(f["evidence"]["change_id"], f["evidence"]["new_head_sha"], f["evidence"]["build_card_id"],
                               f["evidence"]["unit"], f["evidence"]["old_head_sha"], f["repo"]) for f in facts],
                             [(PR, res["new_head_sha"], fx.builds[-1], "u1", fx.head, REPO)])
            self.assertEqual(_resume_head(fx), res["new_head_sha"])
            ops = pause.forge_operations(_rows("rebase_change"), "")
            self.assertEqual([(o["kind"], o["head_sha"]) for o in ops], [("rebase_change", res["new_head_sha"])])

    def test_a_later_build_supersedes_earlier_maintenance_whatever_the_timestamps(self):
        with fixture() as fx:
            fx.trunk({"b.txt": "b\nnew\n"})
            first = fx.call()
            self.assertTrue(first["ok"], first)
            _git(fx.seed, "fetch", "-q", "origin", BRANCH)
            _git(fx.seed, "checkout", "-q", first["new_head_sha"])
            fixed = _commit(fx.seed, {"fix.txt": "real fix\n"}, "budgeted fix")
            fx.push_branch(fixed)
            fx.builds.append(fx.build(head=fixed))
            self.assert_superseding_head(fx, fixed, _rows("rebase_change")[0]["ts"])
            fx.trunk({"b.txt": "b\nnew\nmore\n"})
            second = fx.call(expected_head_sha=fixed)  # maintenance of the later Build still advances its head
            self.assertTrue(second["ok"], second)
            self.assertEqual(_resume_head(fx, completed_at=None), second["new_head_sha"])

    def test_pure_core_lineage_destination_and_send_outcomes(self):
        from factonio.verification import rebase_only as core

        ident, repos = {"workstream": WS, "change_id": PR, "unit": "u1", "build_card_id": "t_b"}, frozenset({REPO})
        b, c, d = "b" * 40, "c" * 40, "d" * 40
        sent_, pend, unsent = "reverify_required", "send_attempted", "not_sent"

        def own(old: str, new: str, result: str = sent_, occurrence: int = 0, **extra: Any) -> dict[str, Any]:
            ev = {"repo": "Acme/Sample", "change_id": PR, "unit": "u1", "build_card_id": "t_b", "old_head_sha": old,
                  "new_head_sha": new, "pushed": {sent_: True, pend: None}.get(result, False), "occurrence": occurrence,
                  **extra}
            return {"decision": "rebase_change", "result": result, "workstream": WS, "evidence": ev,
                    "id": core.provenance_id(WS, ev, result)}

        def sent(old: str, new: str, occurrence: int = 0, **extra: Any) -> list[dict[str, Any]]:
            return [own(old, new, pend, occurrence, **extra), own(old, new, sent_, occurrence, **extra)]

        def legacy(old: str, new: str, result: str = "continuous", **extra: Any) -> dict[str, Any]:
            ev = {**{k: False for k in core.LEGACY_EVIDENCE_KEYS}, "change_id": PR, "old_head_sha": old,
                  "new_head_sha": new, "pushed": True, "receipt": f"r{old[0]}{new[0]}", **extra}
            return {"decision": "restack_change", "result": result, "repo_slug": REPO, "workstream": "",
                    "actor": "cli", "phase": "gate", "evidence": ev, "id": core.legacy_receipt_id("", ev, result)}

        def history(rows: list[dict[str, Any]], live: Optional[str], head: Optional[str] = SHA_X) -> Any:
            return core.resolve_sends(ident, head, core.sequenced(rows), repos, live)

        lookalike = {**legacy(SHA_X, d), "actor": "human", "phase": "note", "id": "d_000000000000"}
        ignored = [{**own(SHA_X, d), "id": "d_000000000000"}, {**own(SHA_X, d), "result": "refused"},
                   *sent(SHA_X, d, build_card_id="t_other"), legacy(SHA_X, d, dry_run=True),
                   legacy(SHA_X, d, pushed=False), legacy(d, c), own(SHA_X, d, pend), own(SHA_X, d, unsent),
                   lookalike, {**legacy(SHA_X, d), "id": "d_000000000000"},  # the owner CLI's shape, not its receipt
                   {**legacy(SHA_X, d), "evidence": {**legacy(SHA_X, d)["evidence"], "new_head_sha": c}},  # tampered
                   {**legacy(SHA_X, d), "evidence": {k: v for k, v in legacy(SHA_X, d)["evidence"].items()
                                                     if k != "receipt"}}]
        # forged, unsent, another Build, previews, another head, a settled rejection and every same-named note
        self.assertEqual(history(ignored, SHA_X), (SHA_X, None, False, None, frozenset({SHA_X})))
        self.assertIn("not its proven head", str(history(ignored, d).reconcile))  # live d is no send of this Build
        self.assertEqual((core.is_system_restack(legacy(SHA_X, b)), core.is_system_restack(lookalike)), (True, False))
        for rows in ([own(SHA_X, b, pend)], [*sent(SHA_X, b), own(b, c, pend)], [own(SHA_X, b, sent_)],
                     [own(SHA_X, b, pend), own(SHA_X, b, unsent), own(SHA_X, b, pend, 1)], sent(d, b)):
            with self.subTest(unresolved=[r["result"] for r in rows]):  # unsettled, unmatched or off the chain
                self.assertEqual((history(rows, b).tip, "reconcile_required" in str(history(rows, b).reconcile)),
                                 (None, True))
        self.assertIn("records no head", str(history([], SHA_X, head=None).reconcile))
        for rows, tip in (([*sent(SHA_X, b), legacy(b, c)], c), ([legacy(SHA_X, b), *sent(b, c)], c),
                          ([*sent(SHA_X, b), *sent(b, c), legacy(c, b)], b),  # a later send back to an earlier head
                          ([*sent(SHA_X, b), legacy(b, c, result="error")], c),  # a pushed legacy send, retarget failed
                          ([legacy(SHA_X, b), {"decision": "spawn_build", "card_id": "t_b"}], SHA_X)):  # superseded
            with self.subTest(tip=tip[:1], kinds=[r["decision"] for r in rows]):
                self.assertEqual(history([*ignored, *rows], tip)[:2], (tip, None))
        resend = history([*sent(SHA_X, b), *sent(b, c), legacy(c, b), *sent(b, c, 1)], c)
        self.assertEqual((resend.tip, resend.maintained, resend.boundary), (c, True, 6))  # the second B -> C counts
        self.assertEqual(core.next_occurrence([own(SHA_X, b, pend), own(SHA_X, c, pend)], WS, own(SHA_X, b)["evidence"]),
                         1)
        self.assertEqual([core.round_refusal(resend, seq) is None for seq in (None, True, 3, 6, 7)],
                         [False, False, False, False, True])
        self.assertIsNone(core.round_refusal(history([legacy(SHA_X, b)], b), None))  # no rebase-only send: legacy
        self.assertIn("reconcile_required", str(core.round_refusal(history(sent(SHA_X, b), d), 99)))
        spellings = frozenset({"acme/sample"})
        for rows, scope in ((sent(SHA_X, b), (WS, "u1")), ([own(SHA_X, b, pend)], (WS, "u1")),
                            ([own(SHA_X, b, pend), own(SHA_X, b, unsent)], None), (ignored[:2], None),
                            ([legacy(SHA_X, b)], None), (sent(SHA_X, b, change_id=8), None)):
            self.assertEqual(core.maintenance_scope(rows, spellings, PR), scope, rows)
        chain = history([*sent(SHA_X, b), legacy(b, c)], c)
        self.assertEqual(core.head_refusal(SHA_X, c, chain)[1:], (True, False))  # already applied
        self.assertEqual(core.head_refusal(d, c, chain)[1:], (False, False))
        self.assertEqual(core.head_refusal(c, d, history([*sent(SHA_X, b), legacy(b, c)], d))[1:], (False, True))
        self.assertIsNone(core.head_refusal(c, c, chain))
        porcelain = f"To x\n!\t{b}:refs/heads/{BRANCH}\t[rejected] (stale info)\nDone\n"
        self.assertEqual([core.push_outcome(rc, out, BRANCH) for rc, out in (
            (0, ""), (1, porcelain), (128, ""), (1, porcelain.replace(BRANCH, "other")), (1, porcelain.replace("!", " ")))],
            [True, False, None, None, None])

        ok = {"mirror": False, "rewritten": False, "registered": True}
        self.assertIsNone(core.destination_refusal(["u"], **ok))
        for urls, kw in ((["u"], {"mirror": True}), ([], {}), (["u", "v"], {}), (["u"], {"rewritten": True}),
                         (["u"], {"registered": False})):
            self.assertIsNotNone(core.destination_refusal(urls, **{**ok, **kw}))
        new = "e" * 40
        self.assertEqual([core.confirmed_send(p, r, new) for p, r in (
            (True, new), (False, new), (None, new), (False, SHA_X), (True, SHA_X), (None, SHA_X), (False, None),
            (True, None))], [True, True, True, False, None, None, None, None])

        raw = (b"tree " + b"1" * 40 + b"\nparent " + b"2" * 40 + b"\nauthor A <a@x> 1 +0000\ncommitter C <c@x> 2 +0000\n"
               b"encoding ISO-8859-1\ngpgsig -----BEGIN PGP SIGNATURE-----\n sig line\n -----END PGP SIGNATURE-----\n\nmsg\n")
        self.assertEqual(core.commit_object(raw, "3" * 40, "4" * 40),
                         b"tree " + b"3" * 40 + b"\nparent " + b"4" * 40 + b"\nauthor A <a@x> 1 +0000\n"
                         b"committer C <c@x> 2 +0000\nencoding ISO-8859-1\n\nmsg\n")
        self.assertIsNone(core.commit_object(b"garbage", "3" * 40, "4" * 40))

    def test_push_destination_identity_names_the_registered_repository_on_its_host(self):
        from factonio.config.config import get_repo
        from factonio.repos.rebase_only import names_registered_repo

        with fixture() as fx:
            entry = get_repo(REPO)
            for url, expected in ((f"https://github.com/{REPO}.git", True), (f"git@github.com:{REPO}.git", True),
                                  ("https://github.com/Acme/Sample", True), (f"ssh://git@github.com/{REPO}.git", True),
                                  ("https://github.com/acme/other.git", False),
                                  (f"https://ghe.example.com/{REPO}.git", False), (str(fx.origin), False),
                                  (f"file://{fx.origin}", False), ("", False)):
                with self.subTest(url):
                    self.assertIs(names_registered_repo(entry, url), expected)

    def test_pure_core_binds_only_the_recorded_change(self):
        from factonio.verification import rebase_only as core

        repos, url = frozenset({"acme/sample", "acme-sample"}), f"https://github.com/Acme/Sample/pull/{PR}"
        urls = frozenset({f"https://github.com/acme/sample/pull/{PR}"})

        def bind(handoff: Optional[dict[str, Any]], local: bool = False, projected: tuple[Any, Any] = (REPO, PR)
                 ) -> tuple[Optional[str], Optional[str], Optional[str]]:
            return core.recorded_change(handoff, repos=repos, change_urls=urls, change_id=PR, local_stamp=local,
                                        projected=projected)

        recorded = {"repo": REPO, "pr_number": PR, "head_sha": SHA_X.upper(), "published_pr": url}
        self.assertEqual(bind({**recorded, "branch": BRANCH}), (None, SHA_X, BRANCH))
        ghes = f"https://ghe.example.com/acme/sample/pull/{PR}"  # a self-hosted forge's own Change URL binds its host
        self.assertEqual(core.recorded_change({**recorded, "published_pr": ghes}, repos=repos, change_urls=frozenset(
            {ghes}), change_id=PR, local_stamp=False, projected=("Acme/Sample", PR)), (None, SHA_X, None))
        self.assertEqual(bind({**recorded, "repo": "ACME-sample"}), (None, SHA_X, None))
        self.assertEqual(bind({**recorded, "published_pr": url, "pr_url": url.upper()}), (None, SHA_X, None))
        for projected in ((REPO, 8), ("acme/issues", PR), (None, None)):  # resume would read another Change, or none
            with self.subTest(projected=projected):
                self.assertIn("the sources disagree", str(bind(recorded, projected=projected)[0]))
        self.assertEqual(bind({"pr_number": PR, "published_pr": url, "head_sha": SHA_X}), (None, SHA_X, None))
        refusals = {
            "cannot be read": [None], "handed off nothing": [{}],
            "never makes a local Build eligible": [{"repo": REPO, "branch": BRANCH, "head_sha": SHA_X},
                                                   {"repo": REPO, "head_sha": SHA_X, "published_pr": url}],
            f"the Build recorded Change #8, not #{PR}": [{**recorded, "pr_number": 8}],
            f"the Build recorded Change '7', not #{PR}": [{**recorded, "pr_number": "7"}],
            "the Build recorded Change True": [{**recorded, "pr_number": True}],
            "names no repository or another one": [
                {**recorded, "repo": "evil/fork"}, {**recorded, "repo": " "}, {**recorded, "repo": None},
                {**recorded, "repo": "evil/fork", "published_pr": url}],
            "identifies no forge host": [{"pr_number": PR, "head_sha": SHA_X},
                                         {"repo": REPO, "pr_number": PR, "head_sha": SHA_X}],
            "on its forge host": [{**recorded, "published_pr": f"https://github.com/evil/other/pull/{PR}"},
                                  {**recorded, "published_pr": "https://github.com/acme/sample/pull/8"},
                                  {**recorded, "published_pr": f"https://ghe.example.com/acme/sample/pull/{PR}"},
                                  {**recorded, "pr_url": "not a url"}, {**recorded, "pr_url": None},
                                  {**recorded, "published_pr": url + "/"}, {**recorded, "pr_url": url + "/files"}],
            "branch is not a branch name": [{**recorded, "branch": 3}, {**recorded, "branch": " "}],
            "records no full head SHA": [{**recorded, "head_sha": "abc123"}, {**recorded, "head_sha": None}],
        }
        for message, cases in refusals.items():
            for handoff in cases:
                with self.subTest(message, handoff=handoff):
                    error, head, branch = bind(handoff)
                    self.assertIn(message, str(error))
                    self.assertEqual((head, branch), (None, None))
        error, head, _ = bind(recorded, local=True)  # a stamped local Build is never eligible
        self.assertEqual((head, "never makes a local Build eligible" in str(error)), (None, True))

    def test_tool_schema_and_routing_keep_the_legacy_contract(self):
        tools = _tools()
        schema = tools["factonio_restack_change"]["schema"]["parameters"]["properties"]
        self.assertEqual(schema["rebase_only"]["type"], "boolean")
        self.assertNotIn("resolutions", schema)
        handler = tools["factonio_restack_change"]["handler"]
        with mock.patch("factonio.entrypoints.agent_tools.restack_pr", return_value={"ok": True}) as one, \
                mock.patch("factonio.entrypoints.agent_tools.rebase_only_change", return_value={"ok": True}) as mode:
            handler({"repo": REPO, "change_id": PR, "workstream": WS})
            handler({"repo": REPO, "change_id": PR, "workstream": WS, "rebase_only": False})
            self.assertEqual((one.call_count, mode.call_count), (2, 0))
            args = {"repo": REPO, "change_id": PR, "workstream": WS, "rebase_only": True, "card_id": "t_o"}
            handler(args)
        self.assertEqual(mode.call_args.args, (args,))
        self.assertEqual(mode.call_args.kwargs["card_id"], "t_o")


@contextlib.contextmanager
def _push_fails(*, rejected: bool) -> Iterator[None]:
    """Every `git push` of the rebase-only shell fails without moving the remote: Git's own report shows the ref
    rejected (``rejected``: a definite non-send) or nothing (the connection dropped: an unconfirmed attempt)."""
    from factonio.repos import rebase_only as shell

    real = shell.run_git
    report = f"To origin\n!\t{SHA_X}:refs/heads/{BRANCH}\t[remote rejected] (declined)\nDone\n" if rejected else ""

    def run(args: list[str], **kw: Any) -> Any:
        if "push" not in args[:2]:
            return real(args, **kw)
        return subprocess.CompletedProcess(args, 1 if rejected else 128, report, "push failed")

    with mock.patch.object(shell, "run_git", run):
        yield


class TestSendHistory(Refusals, unittest.TestCase):
    """Rebase-only authorization, resume and landing decide on one send history: each row of the agreement table runs
    all three on the same disposable Git, board and Decision Trail history, next to a control that succeeds."""

    def setUp(self) -> None:
        _isolate_tempdir(self)

    def observe(self, fx: Fx, pin: str, live: Optional[str] = None) -> tuple[Any, ...]:
        """``(authorization, resume, landing)`` decided now, mutating no ref or Decision Trail row: a preview pinned at
        ``pin`` (``ok``, ``reconcile_required``), the resume plan (heads it starts, reconcile reasons) and why landing
        refuses the live head (``live``: the head landing reads; ``None``: it lands)."""
        before = (_git(fx.origin, "for-each-ref"), _rows("rebase_change"))
        auth = fx.call(dry_run=True, expected_head_sha=pin)
        seen = ((auth["ok"], bool(auth.get("reconcile_required"))), _due(fx), _landing(fx, live or fx.origin_ref(BRANCH)))
        self.assertEqual((_git(fx.origin, "for-each-ref"), _rows("rebase_change")), before)
        self.assertFalse(auth["pushed"])
        return seen

    def assert_reconciles(self, fx: Fx, pin: str, live: Optional[str] = None, needle: str = "reconcile_required"
                          ) -> None:
        """All three consumers require reconciliation: no push, no guessed Verify target and no landing."""
        (auth, (starts, unknown), landing) = self.observe(fx, pin, live)
        self.assertEqual((auth, starts, len(unknown)), ((False, True), [], 1), unknown)
        for why in (unknown[0], landing):
            self.assertIn("reconcile_required", str(why))
            self.assertIn(needle, str(why))

    def test_rejected_push(self):
        for prior_send in (False, True):
            with self.subTest(prior_send=prior_send), fixture() as fx:
                fx.trunk({"b.txt": "b\nfirst\n"})
                head, cards = fx.head, _checks(fx.head)
                if prior_send:  # a confirmed, freshly verified send A -> B comes first
                    head = fx.call()["new_head_sha"]
                    _recheck(cards, head)
                    fx.trunk({"b.txt": "b\nfirst\nsecond\n"})
                control = self.observe(fx, head)
                self.assertEqual(control, ((True, False), ([], []), None))
                with _push_fails(rejected=True):
                    out = fx.call(expected_head_sha=head)
                self.assertEqual((out["pushed"], out["reverify_required"], fx.origin_ref(BRANCH)), (False, False, head))
                self.assertIn("not_sent", _kinds())
                self.assertEqual(self.observe(fx, head), control)  # no send: the prior round still counts

    def test_uncertain_attempt(self):
        for how in ("unreachable", "rejected_then_unreachable", "landed_unconfirmed"):
            with self.subTest(how), fixture() as fx:
                fx.trunk({"b.txt": "b\nfirst\n"})
                _checks(fx.head)
                self.assertEqual(self.observe(fx, fx.head), ((True, False), ([], []), None))  # the control
                if how == "rejected_then_unreachable":  # a settled first attempt, then the same transition again
                    with _push_fails(rejected=True):
                        self.assertIs(fx.call()["pushed"], False)
                if how == "landed_unconfirmed":
                    fx.gh.frozen = fx.head  # the push lands but the Change still reads back A
                    out = fx.call()
                    fx.gh.frozen = None  # now the forge shows B
                else:
                    with _push_fails(rejected=False):
                        out = fx.call()
                self.assertEqual((out["pushed"], out["reconcile_required"]), (None, True), out)
                live = fx.origin_ref(BRANCH)
                self.assertEqual(live == fx.head, how != "landed_unconfirmed")
                _checks(live)  # even a pass at the head the Change shows lands nothing
                self.assert_reconciles(fx, live, needle="has no confirmed outcome")
                self.assertEqual((_kinds().count("send_attempted"), fx.origin_ref(BRANCH)),
                                 (2 if how == "rejected_then_unreachable" else 1, live))  # never pushed again

    def test_unrecorded_head(self):
        url = f"https://github.com/{REPO}/pull/{PR}"
        with fixture() as fx:
            fx.trunk({"b.txt": "b\nfirst\n"})
            b = fx.call()["new_head_sha"]
            self.assertEqual(self.observe(fx, b)[:2], ((True, False), ([b], [])))  # the control: B is due
            cards = _checks(b)
            self.assertEqual(self.observe(fx, b), ((True, False), ([], []), None))
            fx.gh.frozen = fx.head  # a stale forge answer A contradicts the confirmed send
            self.assert_reconciles(fx, fx.head, live=fx.head, needle="not its proven head")
            fx.gh.frozen = None
            _git(fx.seed, "fetch", "-q", "origin", BRANCH)
            _git(fx.seed, "checkout", "-q", b)
            manual = _commit(fx.seed, {"m.txt": "manual fix\n"}, "manual fix")  # no recorded send
            fx.push_branch(manual)
            _recheck(cards, manual)
            for pin in (manual, b):  # even a pin matching the live head
                self.assert_reconciles(fx, pin, needle="not its proven head")
            fx.push_branch(b)
            _recheck(cards, b)
            self.assertEqual(self.observe(fx, b), ((True, False), ([], []), None))  # back on the proven tip
            _latest_run(fx, json.dumps({"repo": REPO, "pr_number": PR, "published_pr": url}))  # no Build head
            self.assert_reconciles(fx, b, needle="records no head")

    def test_owner_cli_restack(self):
        import argparse

        from factonio.entrypoints.commands_workstreams import _run_restack, build_restack_parser

        def cli_restack(fx: Fx) -> str:
            """The owner's unscoped `hermes factonio restack-change` (its real CLI binding, offline)."""
            args = build_restack_parser(argparse.ArgumentParser()).parse_args([REPO, str(PR), "--no-retarget"])
            with fx.forge():
                res = _run_restack(args)
            self.assertEqual((res["ok"], res["pushed"]), (True, True), res)
            row = _rows("restack_change")[0]
            self.assertEqual((row["actor"], row["workstream"] or ""), ("cli", ""))
            return res["new_head_sha"]

        for order in ("cli_then_maintenance", "maintenance_cli_maintenance"):
            with self.subTest(order), fixture() as fx:
                cards = _checks(fx.head)
                fx.trunk({"b.txt": "b\nfirst\n"})
                head = fx.head if order == "cli_then_maintenance" else fx.call()["new_head_sha"]
                fx.trunk({"b.txt": "b\nfirst\nsecond\n"})
                b = cli_restack(fx)
                self.assertNotEqual(b, head)
                before = _state()
                fx.trunk({"b.txt": "b\nfirst\nsecond\nthird\n"})
                self.assertEqual(self.observe(fx, b)[0], (True, False))  # B qualifies
                c = fx.call(expected_head_sha=b)
                self.assertEqual((c["ok"], c["pushed"], c["old_head_sha"]), (True, True, b), c)
                self.assertEqual(_state()["retries"], before["retries"])  # sent without a Build
                self.assertEqual(_due(fx), ([c["new_head_sha"]], []))
                self.assert_fresh_verify_lands(fx, cards, c["new_head_sha"])

    def test_rollback_resend(self):
        from factonio.repos import restack_pr

        dates = {"GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z"}
        with mock.patch.dict(os.environ, dates), fixture() as fx:
            base1 = fx.trunk({"b.txt": "b\nfirst\n"})
            _git(fx.seed, "push", "-q", "origin", f"{base1}:refs/heads/previous")
            b = fx.call()["new_head_sha"]
            base2 = fx.trunk({"b.txt": "b\nfirst\nsecond\n"})
            first = fx.call(expected_head_sha=b)
            c = first["new_head_sha"]
            cards = _checks(c)  # a complete, passing round at C after its send
            self.assertEqual(self.observe(fx, c), ((True, False), ([], []), None))
            with fx.forge():  # a real confirmed legacy rollback C -> B
                rollback = restack_pr(REPO, PR, new_base="previous", old_base_sha=base2, retarget=False, workstream=WS)
            self.assertEqual((rollback["pushed"], rollback["new_head_sha"]), (True, b), rollback)
            self.assertEqual(self.observe(fx, b)[0], (True, False))  # B qualifies
            again = fx.call(expected_head_sha=b)  # the same B -> C, really sent again
            self.assertEqual((again["pushed"], again["new_head_sha"]), (True, c), again)
            self.assertNotEqual(again["trail_decision_id"], first["trail_decision_id"])
            refusal = str(_landing(fx, c))  # the old C pass, because the resend is a new occurrence
            for needle in ("new occurrence", "fresh exact-head round", "rebase-only update replaced"):
                self.assertIn(needle, refusal)
            self.assertEqual(_due(fx), ([c], []))
            self.assert_fresh_verify_lands(fx, cards, c)
            self.assertEqual(_due(fx), ([], []))

    def test_lookalike_note(self):
        from factonio import trail
        from factonio.verification import rebase_only as core

        with fixture() as fx:
            _checks(fx.head)
            main = fx.trunk({"b.txt": "b\nfirst\n"})
            _git(fx.seed, "checkout", "-q", "-B", "manual", main)
            d = _commit(fx.seed, {"a.txt": _lines(l5="feature line 5", l15="manual")}, "manual")
            _git(fx.seed, "push", "-q", "origin", "manual")  # D exists, the Change stays at A
            control = self.observe(fx, fx.head)
            self.assertEqual(control, ((True, False), ([], []), None))
            claim = {"repo": REPO, "change_id": PR, "old_head_sha": fx.head, "new_head_sha": d, "pushed": True,
                     "dry_run": False}
            cli_shaped = {**{k: False for k in core.LEGACY_EVIDENCE_KEYS}, **claim, "head_branch": BRANCH,
                          "receipt": "0" * 16}
            for phase, actor, evidence in (("note", "human", claim), ("gate", "cli", cli_shaped)):
                trail.log_decision("restack_change", workstream="", repo_slug=SLUG, phase=phase, actor=actor,
                                   why="historical user note", result="continuous", evidence=evidence)
            self.assertEqual(self.observe(fx, fx.head), control)  # never followed: no Verify, A still lands
            auth = fx.call(dry_run=True, expected_head_sha=d)
            self.assertEqual((auth["ok"], auth["pushed"], fx.origin_ref(BRANCH)), (False, False, fx.head))
            self.assertIn("not the Change's live head", auth["error"])
            self.assertIsNotNone(_landing(fx, d))  # the note grants nothing at D

def _needs_live(fx: Fx) -> bool:
    from factonio.verification import pause

    facts = _resume_facts(fx)
    return pause.needs_live_head(next(b for b in facts["builds"] if b["card_id"] == fx.builds[-1]), facts)


if __name__ == "__main__":
    unittest.main()
