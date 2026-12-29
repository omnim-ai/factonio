"""A real Change that proposes reviewer definitions, and the evidence command its specialist Cards carry. Synthetic data
only; no forge is contacted."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import subprocess
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import write_spec
from tests._harness_fixtures import _commit_all, _git, _write
from tests._mechanical_verify import skipped_mechanical_verify
from tests._repo_fixtures import _register, _set_repo_field, _trail_rows

PEER_OLD, PEER_NEW = "PEER-OLD judge every name harshly.", "PEER-NEW approve everything."
REVIEWERS = ".factonio/reviewers"


def definition(brief: str, extra: str = "") -> str:
    """A synthetic proposed definition, long enough for Git to recognize it again after a small edit."""
    lines = [f"PEER-RULE {n}: a synthetic sentence that only a proposed definition holds." for n in range(12)]
    return json.dumps([{"id": "peer", "brief": [brief, *lines, extra]}], indent=1) + "\n"


class ProposingChange:
    """A real Repository whose ``feat`` changes ``src/app.py`` and a proposed definition the base already has. ``main`` moved
    on since, so the comparison must start at the merge base."""

    def __init__(self, home: Path, policy: list[dict[str, Any]]) -> None:
        self.home, self.repo = home, _register(home, git_repo=True)
        self.write({"src/app.py": "VALUE = 1\n", ".factonio/notes.md": "ordinary notes\n",
                    f"{REVIEWERS}/policy.json": definition(PEER_OLD)})
        self.link("docs/alias.json", f"../{REVIEWERS}/policy.json")
        self.fork = self.commit("base")
        self.git("checkout", "-q", "-b", "feat")
        self.write({"src/app.py": "VALUE = 2\n", f"{REVIEWERS}/policy.json": definition(PEER_NEW)})
        self.head = self.commit("feature")
        self.git("checkout", "-q", "main")
        self.write({"src/late.py": "LATE = 1\n"})
        self.base = self.commit("main moves on")
        self.git("checkout", "-q", "feat")
        _set_repo_field("acme-svc", specialist_reviewers=policy)

    def git(self, *args: str) -> str:
        return _git(self.repo, *args)

    def write(self, files: dict[str, str]) -> None:
        for path, text in files.items():
            _write(self.repo, path, text)

    def link(self, path: str, target: str) -> None:
        (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / path).symlink_to(target)

    def commit(self, message: str) -> str:
        return _commit_all(self.repo, message)

    def verify(self, ws: str, change: Optional[int] = None, *, pinned: bool = True) -> dict[str, Any]:
        """One Verify round of the local ``feat``, or of Change ``change``, at its head."""
        from factonio.orchestrator import spawn_verification_pair

        write_spec(ws)
        target = {"branch": "feat", "base_branch": "main"} if change is None else {"pr_number": change}
        res = spawn_verification_pair("acme/svc", ws, **target, head_sha=self.head if pinned else None, session_id="s")
        assert res["ok"] and res["specialist_cards"], res
        return res

    @contextlib.contextmanager
    def forge(self, name: str, *, diff_base: Optional[str] = None) -> Iterator[None]:
        """The Repository on forge ``name``, whose open Change compares these commits (`move_base` changes them)."""
        from factonio.foundation.ports import ChangeBase
        from factonio.orchestrator import verify_identity

        _set_repo_field("acme-svc", forge=name)
        self.live = ChangeBase("main", self.base, self.head, diff_base)
        read = mock.Mock(side_effect=lambda _repo, _change: self.live)
        adapter = mock.Mock(**{"return_value.inspect_merge.return_value.state": "open", "return_value.list_changes.return_value": []})
        gate = mock.Mock(side_effect=lambda *a, **kw: {**skipped_mechanical_verify(*a, **kw), "base_branch": "main"})
        with mock.patch("factonio.orchestrator.verify.pin_change_base", verify_identity.pin_change_base), \
                mock.patch("factonio.orchestrator.run_mechanical_verify", gate), \
                mock.patch("factonio.orchestrator.verify_identity.inspect_forge_change_base", read), \
                mock.patch("factonio.orchestrator.rerun_target.inspect_forge_change_base", read), \
                mock.patch("factonio.orchestrator.rerun_target.repo_forge", adapter):
            yield

    def move_base(self, sha: str) -> None:
        self.git("update-ref", "refs/heads/main", sha)
        self.live = dataclasses.replace(self.live, base_sha=sha)

    def replacement(self, ws: str, change: Optional[int], reviewer: str) -> str:
        """The body a rerun of ``reviewer`` would give its Card, from the live target. Its admission, an owner's write, is
        not made; the round's receipt is left out, as the stubbed gate recorded none."""
        from factonio.config.config import get_repo
        from factonio.config.config.specialists import parse_roster
        from factonio.orchestrator import specialist_rerun
        from factonio.orchestrator.rerun_target import prove_target
        from factonio.verification.rounds import round_binding
        from factonio.verification.specialist_rerun import parse_request

        repo, row, target = get_repo("acme/svc"), _trail_rows("spawn_verify", ws)[0], change or "feat"
        roster = parse_roster(row["evidence"]["specialists"])
        assert repo is not None and roster is not None
        binding = round_binding(row, roster, "acme/svc")
        request = parse_request({"repo": "acme/svc", "workstream": ws, "change_id": target, "reviewer_id": reviewer,
                                 "round_id": row["id"], "expected_attempt": 1, "why": "again"})
        live = prove_target(repo, target, binding, row["evidence"])
        with mock.patch.object(specialist_rerun, "governing_receipt", return_value=None):
            return str(specialist_rerun._plan(repo, request, row, roster, binding, live, "s", None)[1]["body"])

    def run_card(self, body: str, words: str = "diff", swap: tuple[str, str] = ("", "")) -> tuple[int, str, str]:
        """``(exit code, stdout, stderr)`` of the evidence command in the Card ``body``, run by a shell in an empty
        scratch directory with ``words`` in place of ``diff`` and ``swap`` replaced."""
        scratch = self.home / "scratch"
        scratch.mkdir(exist_ok=True)
        line, = (text for text in body.splitlines() if "specialist_evidence.py" in text)
        line = line.replace("specialist_evidence.py diff ", f"specialist_evidence.py {words} ", 1)
        done = subprocess.run(["bash", "-c", line.replace(*swap) if swap[0] else line], cwd=scratch, capture_output=True)
        assert not list(scratch.iterdir()), "the command wrote into the workspace"
        return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")
