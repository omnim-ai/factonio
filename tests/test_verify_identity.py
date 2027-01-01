"""The `review_key` a Verify round records: equal for equivalent requests, different for any other target or policy."""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home, write_spec
from tests._harness_fixtures import _commit_all, _git, _write
from tests._mechanical_verify import _feature_repo, _register_repo, start_legacy_gate_stub, stop_legacy_gate_stub
from tests.test_verify_panel import (
    SPECIALISTS, TWO_VENDORS, _cli, _complete, _get_task, _register, _set_repo_field, _task_count, _tools,
)

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.ports import RepoIdentity
from factonio.verification import rounds as r

WS = "t-identity"
HEAD = "a" * 40
MODEL = r.ReviewModel("openai", "gpt-5", "high")
LANE = r.ReviewLane(MODEL, MODEL)
SPECIALIST = r.ReviewSpecialist("maint", "advisory", "1" * 64, MODEL)
TARGET = r.ReviewTarget(repository=RepoIdentity("github", None, "acme/svc", "acme-svc"), workstream=WS, unit=None,
                        parent=None, change=7, branch=None, base_branch="main", base_commit="b" * 40, review_base=None,
                        head_sha=HEAD)
POLICY = r.ReviewPolicy(rigor="standard", ci_policy="auto", has_ui=None, diff_mode="full", exploratory_checks=True,
                        lanes=(LANE,), specialists=(SPECIALIST,))


class TestReviewKeyCore(unittest.TestCase):
    def test_verify_identity_target_every_field_changes_the_key(self):
        changes: dict[str, Any] = {
            "repository": dataclasses.replace(TARGET.repository, host="git.acme.dev"), "workstream": "t-other",
            "unit": "u1", "parent": "t_build", "change": 8, "branch": "feat", "base_branch": "stack-base",
            "base_commit": None, "review_base": "b" * 40, "head_sha": "c" * 40}
        self.assertEqual(set(changes), {f.name for f in dataclasses.fields(r.ReviewTarget)})
        keys = [r.review_key(dataclasses.replace(TARGET, **{k: v}), POLICY) for k, v in changes.items()]
        self.assertEqual(len({*keys, r.review_key(TARGET, POLICY)}), len(changes) + 1)

    def test_verify_identity_policy_every_field_changes_the_key(self):
        other = dataclasses.replace(MODEL, reasoning_effort="low")
        changes: list[dict[str, Any]] = [
            {"rigor": "high"}, {"ci_policy": "never"}, {"has_ui": True}, {"has_ui": False}, {"diff_mode": "fast_path"},
            {"exploratory_checks": False}, {"specialists": ()},
            {"lanes": (r.ReviewLane(MODEL, None),)}, {"lanes": (r.ReviewLane(other, MODEL),)},
            {"lanes": (r.ReviewLane(MODEL, None), r.ReviewLane(None, MODEL))},
            {"lanes": (r.ReviewLane(MODEL, other),)}, {"lanes": (LANE, LANE)},
            {"lanes": (LANE, r.ReviewLane(other, other))}, {"lanes": (r.ReviewLane(other, other), LANE)},
            *({"specialists": (dataclasses.replace(SPECIALIST, **change),)} for change in (
                {"id": "sec"}, {"role": "required"}, {"brief_sha256": "3" * 64}, {"model": other}))]
        self.assertEqual({k for c in changes for k in c}, {f.name for f in dataclasses.fields(r.ReviewPolicy)})
        keys = [r.review_key(TARGET, dataclasses.replace(POLICY, **change)) for change in changes]
        self.assertEqual(len({*keys, r.review_key(TARGET, POLICY)}), len(changes) + 1)

    def test_verify_identity_target_is_normalized_opaque_and_absent_when_unpinned(self):
        key = r.review_key(TARGET, POLICY)
        self.assertRegex(str(key), r"\Ark1_[0-9a-f]{64}\Z")
        self.assertEqual(r.review_key(dataclasses.replace(TARGET, head_sha=HEAD.upper()), POLICY), key)
        # Recorded keys outlive a release: a change to what or how the key hashes must bump `REVIEW_KEY_VERSION`.
        self.assertEqual(key, "rk1_3e23971893ad81ea2bb6b0043a381fd154b9191333036caf65fdd072283dfbf3")
        for head in (None, "", HEAD[:12], "main"):
            self.assertIsNone(r.review_key(dataclasses.replace(TARGET, head_sha=head), POLICY), head)

    def test_verify_identity_target_and_policy_cannot_change_once_built(self):
        for value in (TARGET, POLICY, LANE, MODEL, SPECIALIST):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(value, dataclasses.fields(value)[0].name, "changed")

    def test_verify_identity_policy_ignores_the_order_of_independent_specialists(self):
        pair = (SPECIALIST, dataclasses.replace(SPECIALIST, id="sec"))
        self.assertEqual(r.review_key(TARGET, dataclasses.replace(POLICY, specialists=pair)),
                         r.review_key(TARGET, dataclasses.replace(POLICY, specialists=pair[::-1])))


def _rows() -> list[dict[str, Any]]:
    """This Workstream's `spawn_verify` rows, newest first, as `hermes factonio trail --json` prints them."""
    code, out, err = _cli()("--json", "trail", "--workstream", WS)
    assert code == 0, err
    return [row for row in json.loads(out)["decisions"] if row["decision"] == "spawn_verify"]


def _key() -> Optional[str]:
    return _rows()[0]["evidence"].get("review_key")


def _settle() -> None:
    """End every active Card, so the next request starts a round of its own instead of getting the active one back."""
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio import ledger
    from factonio.verification.review_record import reviews
    from tests._repo_fixtures import seed_check

    for group in reviews(ledger.read(WS)).values():
        for check in (*group[-1].checks, *group[-1].controlling):
            if not check.report:
                seed_check(WS, check.card, "pass")
    with connect_closing() as conn:
        conn.execute("UPDATE tasks SET status = 'done'")
        conn.commit()


RUN_GH = "factonio.adapters.forges.github.run_gh"


def _gate(head: str, base: str = "main") -> Any:
    return lambda *a, **k: {"ok": True, "head_sha": head, "base_branch": base}


def _answer(payload: Any, returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, json.dumps(payload), "" if returncode == 0 else "offline")


def _pull(head: str, base: str, tip: Any) -> dict[str, Any]:
    """GitHub's answer for a pull request at ``head`` whose base branch ``base`` is at ``tip`` right now."""
    pull = {"headRefOid": head, "baseRefName": base, "baseRef": {"target": {"oid": tip}}}
    return {"data": {"repository": {"pullRequest": pull}}}


class TestVerifyIdentityTarget(unittest.TestCase):
    """The recorded key through the real Mechanical Verification over a real checkout."""

    def _spawn(self, pr: Optional[int] = None, *, base: str = "main", tip: str = "b" * 40, **kw: Any) -> Optional[str]:
        """The new round's key; a Change's forge answers with ``tip`` as the live commit of ``base``."""
        from factonio.orchestrator import spawn_verification_pair

        if pr is not None:
            kw.setdefault("pr_gate_fn", _gate(kw["head_sha"], base))
        with mock.patch(RUN_GH, side_effect=lambda *a, **k: _answer(_pull(kw["head_sha"], base, tip))):
            res = spawn_verification_pair("acme/svc", WS, pr, gate_verify_on_ci="never", **kw)
        self.assertTrue(res["ok"], res)
        self.assertNotIn("review_key", res)
        self.assertNotIn("round_reused", res)
        _settle()
        return _key()

    def test_verify_identity_target_cli_and_tool_defaults_match_and_base_movement_separates(self):
        with isolated_hermes_home(stores=True) as home:
            repo, base, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            code, out, err = _cli()("--json", "verify", "acme/svc", "--workstream", WS, "--branch", "feat",
                                    "--head-sha", head)
            self.assertEqual(code, 0, out + err)
            first = _key()
            self.assertIsNotNone(first)
            request = {"repo": "acme-svc", "workstream": WS, "branch": "feat", "base_branch": "main",
                       "impl_card_id": "", "head_sha": head.upper(), "rigor": "standard", "run_hint": "make run"}
            verify = _tools()["factonio_spawn_verify"]["handler"]
            _settle()
            res = json.loads(verify(request, session_id="other"))
            self.assertTrue(res["ok"], res)
            rows = _rows()
            self.assertEqual([row["evidence"]["review_key"] for row in rows], [first, first])
            self.assertEqual(len({row["id"] for row in rows}), 2)
            self.assertFalse(set(res["spawned_cards"]) & set(json.loads(out)["spawned_cards"]))
            for private in (str(repo), "make run", head):
                self.assertNotIn(private, str(first))
            _write(repo, "base.txt", "moved\n")
            self.assertNotEqual(_commit_all(repo, "move the base"), base)
            self.assertTrue(json.loads(verify(request, session_id="other"))["ok"])
            self.assertNotIn(_key(), (None, first))

    def test_verify_identity_target_tracks_the_base_a_local_branchs_reviewers_diff_against(self):
        with isolated_hermes_home(stores=True) as home:
            repo, base, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            moved = _git(repo, "commit-tree", f"{base}^{{tree}}", "-p", base, "-m", "moved")
            again = _git(repo, "commit-tree", f"{base}^{{tree}}", "-p", moved, "-m", "moved again")
            keys = [self._spawn(branch="feat", head_sha=head)]
            _git(repo, "update-ref", "refs/remotes/origin/main", moved)
            keys.append(self._spawn(branch="feat", head_sha=head))
            origin = home / "origin.git"
            _git(repo, "init", "-q", "--bare", str(origin))
            _git(repo, "remote", "add", "origin", str(origin))
            _git(repo, "push", "-q", "origin", f"{moved}:refs/heads/main")
            self.assertEqual(self._spawn(branch="feat", head_sha=head), keys[1], "the remote is where origin/main is")
            _git(origin, "fetch", "-q", str(repo), again)
            _git(origin, "update-ref", "refs/heads/main", again)
            self.assertEqual(self._spawn(branch="feat", head_sha=head), keys[1], "the reviewers' base did not move")
            self.assertEqual(_git(repo, "rev-parse", "origin/main"), moved, "recording a key updates no ref")
            _git(repo, "fetch", "-q", "origin", "main")  # the default refspec refreshes origin/main
            keys.append(self._spawn(branch="feat", head_sha=head))
            self.assertEqual(_git(repo, "rev-parse", "main"), base)
            self.assertNotIn(None, keys)
            self.assertEqual(len(set(keys)), len(keys))

    def test_verify_identity_target_and_prescribed_diffs_share_one_base_under_a_custom_refspec(self):
        with isolated_hermes_home(stores=True) as home:
            repo, base, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            _set_repo_field("acme-svc", specialist_reviewers=SPECIALISTS)
            origin = home / "origin.git"
            _git(repo, "init", "-q", "--bare", str(origin))
            _git(repo, "remote", "add", "origin", str(origin))
            _git(repo, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/mirror/*")
            _git(repo, "push", "-q", "origin", f"{base}:refs/heads/main")

            def spawn(want: str) -> Optional[str]:
                """The new round's key, once every reviewer's Card prescribes exactly the diff from ``want``."""
                key = self._spawn(branch="feat", head_sha=head)
                evidence = _rows()[0]["evidence"]
                cards = [evidence["verify_code_task_id"], *(r["card_id"] for r in evidence["specialists"]["reviewers"])]
                self.assertEqual(len(cards), 1 + len(SPECIALISTS))
                for card in cards:
                    body = _get_task(card).body
                    self.assertEqual(re.findall(r"^git -C .* (?:diff|fetch) .*$", body, re.MULTILINE),
                                     [f"git -C {repo} diff {want}...{head}"])
                return key

            first = spawn(base)
            self.assertIsNotNone(first)
            _git(repo, "push", "-q", "origin", f"{head}:refs/heads/main")
            self.assertEqual(spawn(base), first, "only the remote moved")
            _git(repo, "fetch", "-q", "origin", "main")
            self.assertEqual(_git(repo, "rev-parse", "mirror/main", "origin/main").split(), [head, base])
            self.assertEqual(spawn(base), first, "this refspec's fetch leaves origin/main alone")
            _git(repo, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
            self.assertNotIn(spawn(head), (None, first))
            self.assertEqual(_git(repo, "rev-parse", "main"), base)

    def test_verify_identity_target_refuses_a_round_whose_review_base_does_not_resolve(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home(stores=True) as home:
            repo, base, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            origin = home / "origin.git"
            _git(repo, "clone", "-q", "--bare", str(repo), str(origin))
            _git(repo, "remote", "add", "origin", str(origin))
            blob = _git(repo, "rev-parse", f"{base}:{_git(repo, 'ls-tree', '--name-only', base).splitlines()[0]}")
            (repo / ".git" / "refs" / "remotes" / "origin" / "main").write_text(f"{blob}\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "review base 'origin/main' does not resolve to a commit"):
                spawn_verification_pair("acme/svc", WS, branch="feat", head_sha=head, gate_verify_on_ci="never")
            self.assertEqual((_rows(), _task_count()), ([], 0))
            _git(repo, "update-ref", "-d", "refs/remotes/origin/main")  # no tracking ref: the local base is prescribed
            self.assertIsNotNone(self._spawn(branch="feat", head_sha=head))
            self.assertIn(f"diff {base}...{head}", _get_task(_rows()[0]["evidence"]["verify_code_task_id"]).body)

    def test_verify_identity_target_binds_change_base_unit_and_build(self):
        from factonio.orchestrator import spawn_build_card

        with isolated_hermes_home(stores=True) as home:
            repo, base, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            _git(repo, "update-ref", "refs/remotes/origin/stack-base", base)
            build = spawn_build_card("acme/svc", WS, "U", "body")["task_id"]
            first = self._spawn(7, head_sha=head)
            self.assertEqual(self._spawn(7, head_sha=head), first)
            _git(repo, "update-ref", "refs/remotes/origin/main", head)
            self.assertEqual(self._spawn(7, head_sha=head), first, "only the cached ref moved, not the forge's base")
            _git(repo, "update-ref", "refs/remotes/origin/main", base)
            keys = [first, self._spawn(8, head_sha=head), self._spawn(branch="feat", head_sha=head),
                    self._spawn(7, base="stack-base", head_sha=head), self._spawn(7, head_sha=head, unit="u1"),
                    self._spawn(7, head_sha=head, unit="u2"), self._spawn(7, head_sha=head, impl_card_id=build)]
            keys.append(self._spawn(7, head_sha=head, tip=head))  # the same base name at another commit
            self.assertNotIn(None, keys)
            self.assertEqual(len(set(keys)), len(keys))
            cards = [row["evidence"]["verify_code_task_id"] for row in _rows()]
            self.assertEqual(len(set(cards)), len(cards))

    def test_verify_identity_target_of_a_change_never_reuses_a_stale_base_when_its_fetch_fails(self):
        for shape in ({"rigor": "standard"}, {"rigor": "high", "panel_models": TWO_VENDORS}):
            with self.subTest(shape["rigor"]), isolated_hermes_home(stores=True) as home:
                self._base_moves_while_the_fetch_fails(home, shape)

    def _base_moves_while_the_fetch_fails(self, home: Path, shape: dict[str, Any]) -> None:
        from factonio.orchestrator import spawn_verification_pair
        from factonio.repos import get_repo
        from factonio.repos.pr_gate import _fetch_gate_refs

        repo, base, head = _feature_repo(home, harness=False)
        _register_repo(repo, specs=(WS,))
        _set_repo_field("acme-svc", specialist_reviewers=SPECIALISTS)
        origin, offline = home / "origin.git", home / "offline.git"
        _git(repo, "clone", "-q", "--bare", str(repo), str(origin))
        _git(repo, "remote", "add", "origin", str(origin))

        def gate(*_a: Any, **_k: Any) -> dict[str, Any]:  # the live gate's own best-effort fetch
            _fetch_gate_refs(repo, head_sha=head, head_branch="feat", base_branch="main",
                             entry=get_repo("acme/svc"), change_id=7, remote="origin")
            return {"ok": True, "head_sha": head, "base_branch": "main"}

        def spawn(forge: Path) -> Optional[str]:
            """The new round's key, with the forge serving the bare repository at ``forge``."""
            def run_gh(*_a: Any, **_k: Any) -> subprocess.CompletedProcess[str]:
                if not forge.is_dir():
                    return _answer({}, 1)
                return _answer(_pull(head, "main", _git(forge, "rev-parse", "refs/heads/main")))

            with mock.patch(RUN_GH, side_effect=run_gh):
                res = spawn_verification_pair("acme/svc", WS, 7, head_sha=head, gate_verify_on_ci="never",
                                              pr_gate_fn=gate, **shape)
            self.assertEqual((res["ok"], len(res["specialist_cards"])), (True, len(SPECIALISTS)), res)
            _settle()
            return _key()

        first = spawn(origin)
        self.assertIsNotNone(first)
        self.assertEqual(spawn(origin), first)
        _git(origin, "update-ref", "refs/heads/main", head)
        origin.rename(offline)
        before = (len(_rows()), _task_count())
        with self.assertRaisesRegex(ValueError, "live base commit of change 7 could not be read"):
            spawn(origin)
        self.assertEqual((len(_rows()), _task_count()), before)
        moved = spawn(offline)  # the forge answers, Git still cannot fetch
        self.assertEqual(_git(repo, "rev-parse", "origin/main"), base)
        self.assertNotIn(moved, (None, first))
        offline.rename(origin)
        self.assertEqual(spawn(origin), moved, "recovering the fetch is not another base change")
        self.assertEqual(_git(repo, "rev-parse", "origin/main"), head)

    def test_verify_identity_target_refuses_a_change_whose_live_base_is_unusable_or_changed(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home(stores=True) as home:
            repo, base, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            unread, changed = "live base commit of change 7 could not be read", "change 7 is now at"
            no_ref = _pull(head, "main", base)
            no_ref["data"]["repository"]["pullRequest"]["baseRef"] = None
            for name, answer, reason in (
                    ("transport", _answer({}, 1), unread), ("not an object", _answer([]), unread),
                    ("errors", _answer({**_pull(head, "main", base), "errors": [{"message": "x"}]}), unread),
                    ("no change", _answer({"data": {"repository": {"pullRequest": None}}}), unread),
                    ("deleted base", _answer(no_ref), unread), ("short", _answer(_pull(head, "main", base[:12])), unread),
                    ("head moved", _answer(_pull(base, "main", base)), changed),
                    ("retargeted", _answer(_pull(head, "stack-base", base)), changed)):
                with self.subTest(name), mock.patch(RUN_GH, return_value=answer), \
                        self.assertRaisesRegex(ValueError, reason):
                    spawn_verification_pair("acme/svc", WS, 7, head_sha=head, gate_verify_on_ci="never",
                                            pr_gate_fn=_gate(head))
            self.assertEqual((_rows(), _task_count()), ([], 0))

    def test_verify_identity_target_of_a_merge_request_binds_its_target_tip_and_stored_diff_base(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home(stores=True) as home:
            repo, base, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            _set_repo_field("acme-svc", forge="gitlab")

            def key(tip: str, diff_base: str) -> Optional[str]:
                mr = {"iid": 7, "sha": head, "target_branch": "main",
                      "diff_refs": {"head_sha": head, "base_sha": diff_base}}
                with mock.patch("factonio.adapters.forges.gitlab.run_glab", side_effect=lambda args, **k: _answer(
                        mr if args[-1].endswith("/merge_requests/7") else {"commit": {"id": tip}})):
                    res = spawn_verification_pair("acme/svc", WS, 7, head_sha=head, gate_verify_on_ci="never",
                                                  pr_gate_fn=_gate(head))
                self.assertTrue(res["ok"], res)
                _settle()
                return _key()

            keys = [key(base, base), key(head, base), key(head, head)]
            self.assertNotIn(None, keys)
            self.assertEqual((len(set(keys)), key(base, base)), (3, keys[0]))


class TestVerifyIdentityCachedUi(unittest.TestCase):
    """The UI choice the key binds is the one the round reviews under, through real passing receipts and their reuse."""

    def _rounds(self, shape: dict[str, Any], head: str, unit: str,
                *choices: tuple[Any, Optional[bool]]) -> list[Optional[str]]:
        """The key of each ``(requested, effective)`` UI choice, in order for ``unit``: every round rests on the first
        one's receipt, and only a standard round effectively without UI is Code-only."""
        from factonio.orchestrator import spawn_verification_pair

        keys, receipts = [], set()
        for requested, effective in choices:
            res = spawn_verification_pair("acme/svc", WS, branch="feat", head_sha=head, unit=unit, has_ui=requested,
                                          gate_verify_on_ci="never", **shape)
            self.assertTrue(res["ok"], res)
            receipts.add(res["mechanical_verify_decision_id"])
            code_only = shape["rigor"] == "standard" and effective is False
            self.assertEqual((res["blackbox_mode"], res["verification_mode"]["diff_mode"]),
                             ("mechanical_only", "fast_path") if code_only else ("full", "full"), (unit, requested))
            keys.append(_key())
            _settle()
        self.assertEqual((len(receipts), None in receipts, None in keys), (1, False, False))
        return keys

    def test_verify_identity_policy_cached_ui_binds_the_effective_choice(self):
        from factonio.config.config import run_data_dir

        for shape in ({"rigor": "standard"}, {"rigor": "high", "panel_models": TWO_VENDORS}):
            with isolated_hermes_home(stores=True) as home:
                repo, _, head = _feature_repo(home, globs=["svc/*.py"])
                _register_repo(repo, specs=(WS,))
                for cached in (False, True):
                    with self.subTest(rigor=shape["rigor"], cached=cached):
                        first, omitted, again, other, after, malformed = self._rounds(
                            shape, head, f"ui-{cached}".lower(), (cached, cached), (None, cached), (cached, cached),
                            (not cached, not cached), (None, cached), ("false", None))
                        self.assertEqual([omitted, again, after], [first] * 3)
                        self.assertEqual(len({first, other, malformed}), 3, "a malformed choice is unknown")
                with self.subTest(rigor=shape["rigor"], cached=None):
                    unknown, again, ui, no_ui, after = self._rounds(
                        shape, head, "ui-unknown", (None, None), (None, None), (True, True), (False, False), (None, None))
                    self.assertEqual([again, after], [unknown] * 2)
                    self.assertEqual(len({unknown, ui, no_ui}), 3)
                with self.subTest(rigor=shape["rigor"], cached=False, design=True):
                    from hermes_cli import kanban_db as kb
                    from hermes_cli.kanban_db_connect import connect_closing
                    from factonio.ledger.observations import assign_design
                    from tests._repo_fixtures import seed_design

                    _write(run_data_dir(WS), "design/DESIGN.md", "# Design\n")
                    with connect_closing() as conn:
                        card = kb.create_task(conn, title="[design] Screen", assignee="factonio", tenant=WS,
                                              body=f"- Repository: `acme/svc`\n- Workstream: `{WS}`\n", skills=["factonio:design"])
                    assign_design(WS, "acme/svc", "define", version=None, key=None)(None, card)
                    seed_design(card)
                    _complete(card, None)
                    omitted, ui, no_ui = self._rounds(shape, head, "ui-false", (None, True), (True, True), (False, False))
                    self.assertEqual(omitted, ui, "design artifacts outrank the receipt")
                    self.assertNotEqual(no_ui, ui, "an explicit False outranks design artifacts")


class TestVerifyIdentityPolicy(unittest.TestCase):
    """The recorded key over resolved review policy, with Mechanical Verification stubbed."""

    def setUp(self) -> None:
        start_legacy_gate_stub()
        self.addCleanup(stop_legacy_gate_stub)

    def _spawn(self, **kw: Any) -> dict[str, Any]:
        from factonio.orchestrator import spawn_verification_pair

        return spawn_verification_pair("acme/svc", WS, 7, **{"head_sha": HEAD, **kw})

    def _key(self, **kw: Any) -> Optional[str]:
        self._spawn(**kw)
        _settle()
        return _key()

    def _home(self, home: Path) -> None:
        _register(home)
        write_spec(WS)

    def test_verify_identity_policy_tracks_models_and_reviewers(self):
        with isolated_hermes_home(stores=True) as home:
            self._home(home)
            _set_repo_field("acme-svc", models={"verify": {"provider": "openai", "model": "gpt-5"}})
            keys = [self._key()]
            split = {"provider": "openai", "model": "gpt-5"}
            _set_repo_field("acme-svc", models={"verify_code": split, "verify_behavior": split})
            self.assertEqual(self._key(), keys[0], "where an equal model is configured does not matter")
            _set_repo_field("acme-svc", specialist_reviewers=SPECIALISTS)
            keys.append(self._key())
            # The required reviewer inherits the Code Check model; the Behavior Check model stays.
            _set_repo_field("acme-svc", models={"verify_code": {**split, "model": "gpt-6"}, "verify_behavior": split})
            keys.append(self._key())
            _set_repo_field("acme-svc", models={"verify_code": split,
                                                "verify_behavior": {**split, "reasoning_effort": "low"}})
            keys.append(self._key())
            for i, brief in ((0, "ADVISORY-BRIEF changed"), (1, "REQUIRED-BRIEF changed")):
                edited = [{**s, "brief": brief} if j == i else s for j, s in enumerate(SPECIALISTS)]
                _set_repo_field("acme-svc", specialist_reviewers=edited)
                keys.append(self._key())
            keys.append(self._key(has_ui=True))
            keys.append(self._key(gate_verify_on_ci="always"))
            self.assertNotIn(None, keys)
            self.assertEqual(len(set(keys)), len(keys))
            text = json.dumps([row["evidence"] for row in _rows()])
            self.assertNotIn("-BRIEF", text)

    def test_verify_identity_policy_ignores_how_a_required_reviewers_model_was_selected(self):
        model = {"provider": "openai", "model": "gpt-5", "reasoning_effort": None}
        required = {**SPECIALISTS[1], "model": None}
        with isolated_hermes_home(stores=True) as home:
            self._home(home)
            _set_repo_field("acme-svc", models={"verify": model})

            def key(**change: Any) -> Optional[str]:
                _set_repo_field("acme-svc", specialist_reviewers=[{**required, **change}])
                return self._key()

            first = key()
            self.assertEqual([key(model=model), key()], [first, first])
            self.assertEqual(len({row["evidence"]["specialists"]["policy_revision"] for row in _rows()}), 2)
            others = [key(model={**model, "model": "gpt-6"}), key(model={**model, "provider": "azure"}),
                      key(model={**model, "reasoning_effort": "low"}), key(role="advisory"), key(brief="Changed.")]
            self.assertNotIn(None, [first, *others])
            self.assertEqual(len({first, *others}), len(others) + 1)

    def test_verify_identity_policy_explicit_panel_matches_the_default_after_the_round_ended(self):
        from factonio.config.config import save_settings

        with isolated_hermes_home(stores=True) as home:
            self._home(home)
            save_settings({"verify_panel": TWO_VENDORS, "default_rigor": "high"})
            first = self._spawn()
            for card in first["spawned_cards"]:
                _complete(card, "pass", head_sha=HEAD)
            key = _key()
            labelled = [{"provider": "anthropic", "model": "claude-opus-4-6", "label": "Opus"}, TWO_VENDORS[1]]
            again = self._spawn(rigor="high", panel_models=labelled)
            self.assertEqual((_key(), key is None), (key, False))
            self.assertEqual(len({row["id"] for row in _rows()}), 2)
            self.assertNotEqual(first["panel"]["panel_id"], again["panel"]["panel_id"])
            self.assertFalse(set(first["spawned_cards"]) & set(again["spawned_cards"]))
            others = [self._key(rigor="standard"), self._key(panel_models=TWO_VENDORS[::-1]),
                      self._key(panel_models=[*TWO_VENDORS, TWO_VENDORS[1]])]
            self.assertEqual(len({key, *others}), 4)
            # The one Behavior Check's model and effort count, wherever they are set; a `verify_behavior` override does not.
            _set_repo_field("acme-svc", models={"verify_behavior": {"provider": "openai", "model": "gpt-6"}})
            self.assertEqual(self._key(), key)
            for model in ({"model": "gpt-6"}, {"model": "gpt-6", "reasoning_effort": "low"}):
                _set_repo_field("acme-svc", models={"verify": {"provider": "openai", **model}})
                others.append(self._key())
            self.assertEqual(len({key, *others}), 6)

    def test_verify_identity_target_without_a_commit_cannot_start_a_round(self):
        from factonio import ledger
        from tests._mechanical_verify import skipped_mechanical_verify

        with isolated_hermes_home(stores=True) as home:
            self._home(home)
            # A caller may omit the head if the live gate supplies it. Here neither can.
            gate = skipped_mechanical_verify("acme/svc", WS, 7)
            before = _task_count()
            with mock.patch("factonio.orchestrator.run_mechanical_verify", return_value={**gate, "head_sha": None}), \
                    self.assertRaisesRegex(ValueError, "exact commit"):
                self._spawn(head_sha=None)
            self.assertEqual(_rows(), [])
            self.assertEqual(_task_count(), before)
            self.assertFalse(any(e.type == "round.opened" for e in ledger.read(WS)))


if __name__ == "__main__":
    unittest.main()
