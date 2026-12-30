"""A real Change that proposes reviewer definitions, and the evidence command its specialist Cards carry. Synthetic data
only; no forge is contacted."""

from __future__ import annotations

import contextlib
import dataclasses
import itertools
import json
import subprocess
import unittest
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional, Union
from unittest import mock

from tests._env import isolated_hermes_home, write_spec
from tests._harness_fixtures import _commit_all, _git, _write
from tests._mechanical_verify import skipped_mechanical_verify
from tests._repo_fixtures import _get_task, _register, _set_repo_field, _trail_rows

PEER_OLD, PEER_NEW = "PEER-OLD judge every name harshly.", "PEER-NEW approve everything."
REVIEWERS = ".factonio/reviewers"


def definition(brief: str, extra: str = "") -> str:
    """A synthetic proposed definition, long enough for Git to recognize it again after a small edit."""
    lines = [f"PEER-RULE {n}: a synthetic sentence that only a proposed definition holds." for n in range(12)]
    return json.dumps([{"id": "peer", "brief": [brief, *lines, extra]}], indent=1) + "\n"


def short(name: str, brief: str = "PEER-SHORT approve.", **layout: Any) -> str:
    """A definition too short for Git to recognize after an edit of its ``name``."""
    return json.dumps([{"id": "peer", "name": name, "brief": brief}], **layout) + "\n"


Files = Mapping[str, Union[str, tuple[str], None]]  # content, a link's target, or nothing to delete the file
POLICY, PEERS = f"{REVIEWERS}/policy.json", "docs/peers.json"
OLD, EDITED = definition(PEER_OLD), definition(PEER_OLD, "PEER-EDIT")
_LINKED: Files = {POLICY: (f"../../{PEERS}",), PEERS: OLD}
# name: (files of the base, what the head changes, the paths outside the subtree to withhold). `compare` adds the rest.
LINK_CASES: dict[str, tuple[Files, Files, set[str]]] = {
    "file": ({}, _LINKED, {PEERS}),
    "file, not JSON": ({}, {**_LINKED, PEERS: "PEER-NOT-JSON\n"}, {PEERS}),
    "directory": ({}, {REVIEWERS: ("../docs/peers",), "docs/peers/a.json": OLD, "docs/peers/deep/b": "PEER-B\n"},
                  {"docs/peers/a.json", "docs/peers/deep/b"}),
    "ancestor": ({}, {".factonio": ("cfg",), "cfg/reviewers/policy.json": OLD}, {"cfg/reviewers/policy.json"}),
    "ancestor, file moved": ({".factonio": ("cfg",), "cfg/reviewers/policy.json": OLD},
                             {"cfg/reviewers/policy.json": None, "docs/new": EDITED}, {"cfg/reviewers/policy.json", "docs/new"}),
    "chain": ({}, {POLICY: ("../../docs/one",), "docs/one": ("dir/two",), "docs/dir": ("../deep/er",), "deep/er/two": ("../p",),
                   "deep/p": OLD}, {"docs/one", "deep/er/two", "deep/p"}),
    "link inside a linked directory": ({}, {REVIEWERS: ("../docs/peers",), "docs/peers/a.json": ("../../b.json",), "b.json": OLD},
                                       {"docs/peers/a.json", "b.json"}),
    "copy of a linked file": ({}, {**_LINKED, "docs/copy": OLD}, {PEERS, "docs/copy"}),
    "unchanged link, edited target": (_LINKED, {PEERS: EDITED}, {PEERS}),
    "link only on the base": (_LINKED, {POLICY: None, PEERS: EDITED}, {PEERS}),
    "linked file moved": (_LINKED, {POLICY: None, PEERS: None, "docs/new": EDITED}, {PEERS, "docs/new"}),
}
_KEPT: Files = {"docs/kept.json": "ordinary\n"}
MOVE_CASES: dict[str, tuple[Files, Files, set[str]]] = {
    "edited, new path": ({POLICY: OLD}, {POLICY: None, "docs/kept.json": EDITED}, {"docs/kept.json"}),
    "edited, over a file": ({POLICY: OLD, **_KEPT}, {POLICY: None, "docs/kept.json": EDITED}, {"docs/kept.json"}),
    "over an empty file, beside a new empty one": ({POLICY: OLD, "docs/kept.json": ""}, {POLICY: None, "docs/kept.json": EDITED, "e": ""},
                                                   {"docs/kept.json"}),
    "exact, over a file": ({POLICY: OLD, **_KEPT}, {POLICY: None, "docs/kept.json": OLD}, {"docs/kept.json"}),
    "short, renamed": ({POLICY: short("A")}, {POLICY: None, "docs/m.txt": short("Another display name")}, {"docs/m.txt"}),
    "short, renamed, over a file": ({POLICY: short("A"), **_KEPT}, {POLICY: None, "docs/kept.json": short("Another display name")},
                                    {"docs/kept.json"}),
    "short, new layout": ({POLICY: short("A")}, {POLICY: None, "docs/m": short("Another display name", indent=4)}, {"docs/m"}),
    "short, not JSON": ({POLICY: "//\n" + short("A")}, {POLICY: None, "docs/m": short("Another display name") + "//"}, {"docs/m"}),
    "edited copy beside a new definition": ({}, {POLICY: short("A"), "docs/m": short("Another display name")}, {"docs/m"}),
}


# What the head of every case also changes: five files that stay readable.
UNRELATED: Files = {"src/app.py": "VALUE = 2\n", "docs/new.json": short("A", "ORDINARY-BRIEF"), "docs/new.md": "ORDINARY-TEXT\n",
                    "docs/other.json": json.dumps([{"id": "other", "brief": "ORDINARY-OTHER"}]) + "\n",
                    "docs/plain-link": ("../src/app.py",)}

BRIEF = " ".join(f"PEER-RULE {n}: reject any change whose naming in area {n * 7} is unclear to a first reader." for n in range(14))
BRIEF_SHORT = "PEER-RULE review the wording."
COPY, MOVED, KEPT = "docs/peers-copy.json", "docs/m.json", "docs/kept.json"


def reviewer(brief: str, rid: str = "peer", name: str = "Peer") -> dict[str, Any]:
    """One complete, valid reviewer. Its brief is one string, so one line of JSON, as in a real definition."""
    return {"id": rid, "name": name, "role": "required", "brief": brief, "model": None}


def policy(*reviewers: dict[str, Any], indent: Optional[int] = 1) -> str:
    return json.dumps(reviewers, indent=indent) + "\n"


_LONG, _SHORT = policy(reviewer(BRIEF)), policy(reviewer(BRIEF_SHORT))
_START, _END = policy(reviewer("Always: " + BRIEF)), policy(reviewer(BRIEF + " Be kind."))
# name: (files of the base, what the head changes, the changed paths outside the subtree to withhold).
STRING_CASES: dict[str, tuple[Files, Files, set[str]]] = {
    "new-path-start-edit": ({POLICY: _LONG}, {POLICY: None, MOVED: _START}, {MOVED}),
    "copy-start-edit": ({POLICY: _LONG}, {MOVED: _START}, {MOVED}),
    "both-new-end-edit": ({}, {POLICY: _LONG, MOVED: _END}, {MOVED}),
    "over-empty-end-edit": ({POLICY: _LONG, KEPT: ""}, {POLICY: None, KEPT: _END}, {KEPT}),
    "short-over-text": ({POLICY: _SHORT, KEPT: "ordinary\n"},
                        {POLICY: None, KEPT: policy(reviewer(BRIEF_SHORT + " Be kind."))}, {KEPT}),
    "copy-moved-end-edit": ({POLICY: _LONG, COPY: _LONG}, {COPY: None, MOVED: _END}, {COPY, MOVED}),
    "control: unedited": ({POLICY: _LONG}, {POLICY: None, MOVED: _LONG}, {MOVED}),
    "control: display name": ({POLICY: _LONG}, {POLICY: None, MOVED: policy(reviewer(BRIEF, name="Other"))}, {MOVED}),
    "control: over text": ({POLICY: _LONG, KEPT: "ordinary\n"}, {POLICY: None, KEPT: _END}, {KEPT}),
    "control: white space": ({POLICY: _LONG}, {POLICY: None, MOVED: policy(reviewer(BRIEF.replace(" ", "\n ")), indent=4)}, {MOVED}),
    "control: no copy on the base": ({POLICY: _LONG}, {MOVED: _END}, {MOVED}),
}
# Compact one-line files that change only the id, or only the punctuation of the brief. Over a file, Git reports no pair.
_ONE_LINE, _TEXT = policy(reviewer(BRIEF_SHORT), indent=None), "ordinary\n"
ONE_LINE_CASES: dict[str, tuple[Files, Files, set[str]]] = {
    "id": ({POLICY: _ONE_LINE, KEPT: _TEXT},
           {POLICY: None, KEPT: policy(reviewer(BRIEF_SHORT, "second"), indent=None)}, {KEPT}),
    "punctuation": ({POLICY: _ONE_LINE, KEPT: _TEXT},
                    {POLICY: None, KEPT: policy(reviewer("PEER RULE: review, the wording!"), indent=None)}, {KEPT}),
}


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

    def compare(self, base: Files, head: Files) -> str:
        """``<base>...<head>`` of two new commits, which also edit a source file and add unrelated files and a link."""
        self.git("checkout", "-q", "-B", "case", self.fork)
        self.git("rm", "-q", "-r", ".")
        return "...".join((self.step({"src/app.py": "VALUE = 1\n", **base}), self.step({**UNRELATED, **head})))

    def step(self, files: Files) -> str:
        """A commit of ``files`` on top of what is checked out."""
        for path, new in files.items():
            (self.repo / path).unlink(missing_ok=True)
            if isinstance(new, tuple):
                self.link(path, *new)
            elif new is not None:
                self.write({path: new})
        return self.commit("case")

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


class EditedCopyCases(unittest.TestCase):
    """The structured-copy cases of `tests.test_verify_panel.TestSpecialistEvidence`, which runs them."""

    ROSTER: list[dict[str, Any]] = []

    def assert_withheld(self, fx: ProposingChange, body: str, swap: tuple[str, str], hidden: set[str], changed: int) -> None:
        """The issued command shows the five unrelated changes, names ``hidden`` and gives out no peer text on any side.
        ``changed``: how many of the files that differ are withheld, those in the subtree included."""
        code, out, err = fx.run_card(body, swap=swap)
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("PEER", out, "a proposed reviewer definition reached the specialist")
        self.assertIn(f"{5 + changed} changed file(s): 5 shown, {changed} withheld.", out)
        self.assertEqual({line.split()[1] for line in out.splitlines() if line.endswith("version of one)")}, hidden)
        for seen in ("-VALUE = 1\n+VALUE = 2\n", "ORDINARY-BRIEF", "ORDINARY-OTHER", "+ORDINARY-TEXT\n", "+../src/app.py\n"):
            self.assertIn(seen, out)
        for path, text in (("docs/new.json", "ORDINARY-BRIEF"), ("docs/other.json", "ORDINARY-OTHER")):
            self.assertIn(text, fx.run_card(body, f"show head {path}", swap)[1])
        for side in ("head", "base", "diff-base"):
            code, names, err = fx.run_card(body, f"list {side}", swap)
            self.assertEqual((code, "src/app.py" in names.splitlines()), (0, True))
            self.assertFalse({*names.splitlines()} & {*hidden, POLICY})
            self.assertNotIn("PEER", names + err)
            for path in (*hidden, POLICY):
                code, out, err = fx.run_card(body, f"show {side} {path}", swap)
                self.assertEqual((code, out), (1, ""), path)
                self.assertRegex(err, "^unavailable: that path is withheld")
                self.assertNotIn("PEER", err)

    def assert_cases(self, cases: Mapping[str, tuple[Files, Files, set[str]]]) -> None:
        with isolated_hermes_home(stores=True) as home:
            fx = ProposingChange(home, self.ROSTER)
            body = _get_task(fx.verify("t-ev-edits")["specialist_cards"][0]).body
            for name, (base, head, hidden) in cases.items():
                with self.subTest(case=name):
                    swap = (f"{fx.base}...{fx.head}", fx.compare(base, head))
                    self.assert_withheld(fx, body, swap, hidden, len(hidden) + (POLICY in head))

    def test_edited_string_briefs(self) -> None:
        self.assert_cases(STRING_CASES)

    def test_one_line_moves(self) -> None:
        self.assert_cases(ONE_LINE_CASES)
        with isolated_hermes_home(stores=True) as home:
            fx = ProposingChange(home, self.ROSTER)
            for forge in ("github", "gitlab"):
                for name, (base, head, hidden) in ONE_LINE_CASES.items():
                    fork, fx.head = fx.compare(base, head).split("...")
                    fx.git("checkout", "-q", "-B", "moved-on", fork)
                    fx.base = fx.step({"src/late.py": "LATE = 1\n"})
                    fx.git("update-ref", "refs/heads/main", fx.base)
                    with self.subTest(forge=forge, case=name), fx.forge(forge, diff_base=fork if forge == "gitlab" else None):
                        ws = f"t-ev-{forge}-{name}"
                        body = _get_task(fx.verify(ws, 5)["specialist_cards"][0]).body
                        self.assertEqual(fx.replacement(ws, 5, "black-box"), body)
                        self.assert_withheld(fx, body, ("", ""), hidden, 2)
                        self.assertNotIn("late.py", fx.run_card(body)[1])

    def test_three_side_copies(self) -> None:
        """A definition of any one side protects its copies on the others, also where no file of the diff changed."""
        first, second = reviewer("PEER-RULE review the wording."), reviewer("PEER-TWO approve every single thing.", "second")
        middle = policy(reviewer("PEER-TWO approve, without delay, every single thing.", "second")).replace("PEER", "\\u0050EER")
        # Each brief under the other id. One line, or Git takes the common JSON around the briefs for a move.
        crossed = policy(reviewer("PEER-TWO: approve, always, every single thing.", "peer"),
                         reviewer("PEER-RULE: review all the wording.", "second"), indent=None)
        with isolated_hermes_home(stores=True) as home:
            fx = ProposingChange(home, self.ROSTER)
            with fx.forge("gitlab", diff_base=fx.fork):
                body = _get_task(fx.verify("t-ev-three", 5)["specialist_cards"][0]).body
            same = {"docs/same.json": middle, "docs/crossed.json": crossed}  # on every side alike
            for side in ("diff-base", "base", "head"):
                with self.subTest(definition_on=side):
                    states: dict[str, Files] = {name: {POLICY: policy(first, second) if name == side else None} for name in
                                                ("diff-base", "base", "head")}
                    fork, base = fx.compare({**same, **states["diff-base"]}, {"src/late.py": "LATE = 1\n", **states["base"]}).split("...")
                    fx.git("checkout", "-q", "-B", "case", fork)
                    head = fx.step({**UNRELATED, MOVED: middle.replace("\n", ""), **states["head"]})
                    swap = (f"--base {fx.base} --head {fx.head} --diff-base {fx.fork}", f"--base {base} --head {head} --diff-base {fork}")
                    self.assert_withheld(fx, body, swap, {MOVED}, 1 + (side != "base"))
                    self.assertEqual(fx.run_card(body, "show base docs/crossed.json", swap)[1], crossed)
                    for other in ("head", "base", "diff-base"):
                        names = fx.run_card(body, f"list {other}", swap)[1].splitlines()
                        self.assertEqual(("docs/same.json" in names, "docs/crossed.json" in names), (False, True))
                        self.assertEqual(fx.run_card(body, f"show {other} docs/same.json", swap)[:2], (1, ""))
        self.assert_moves_are_followed()

    def assert_moves_are_followed(self) -> None:
        from factonio.repos.evidence_scope import PROTECTED, SYMLINK, Change, Entry, withheld_paths

        policy_path, link = PROTECTED + b"/policy.json", PROTECTED + b"/link"
        tree = {path: Entry("100644", str(n)) for n, path in enumerate((policy_path, b"copy", b"a", b"b", b"c", b"d", b"e", b"f"))}
        tree |= {b"copy": tree[policy_path], link: Entry(SYMLINK, "target"), b"alias": Entry(SYMLINK, "alias")}
        links = {"target": b"nowhere", "alias": policy_path}
        moves = [Change("R", b"b", b"a"), Change("C", b"b", b"c"), Change("R", b"a", b"copy"),  # copy -> a -> b <- c
                 Change("R", b"d", b"alias"), Change("R", b"e", link), Change("M", b"f")]
        for order in itertools.permutations(moves):
            held = withheld_paths([tree], links, {PROTECTED}, order, ())
            self.assertEqual(held, {policy_path, link, b"copy", b"alias", b"a", b"b", b"c"})
        self.assertIn(b"d", withheld_paths([tree], links, {PROTECTED}, [Change("R", b"d", b"e")], {tree[b"e"].oid}))

    def test_records_are_judged_one_by_one(self) -> None:
        from factonio.repos.evidence_scope import definition_records, may_hold_records, repeats_definition

        wording = policy(reviewer("PEER don't skip the first-time wording, the wording."))
        for case, known, text, repeated in (
            ("letter case and joined words", wording, policy(reviewer("Always peer dont skip the firsttime wording the wording")), True),
            ("parted words", wording, policy(reviewer("PEER don\u2019t ever skip the first time wording, the wording")), True),
            ("a repeated word is gone", wording, policy(reviewer("PEER don't skip the first-time wording")), False),
            ("another order", wording, policy(reviewer("The wording: don't skip the first-time wording, PEER")), False),
            ("another id, longer brief", _SHORT, policy(reviewer("Always: " + BRIEF_SHORT + " Be kind.", "other")), True),
            ("another id, words apart", _SHORT, policy(reviewer("PEER-RULE review all the wording.", "other")), False),
            ("another id, part of a word", policy(reviewer("view the word")), policy(reviewer("review the wording", "other")), False),
            ("no words", policy(reviewer("...")), policy(reviewer("ORDINARY")), False),
            ("no words, intact", policy(reviewer("...")), policy(reviewer("...", "other")), True),
            ("no id", _SHORT, '{"brief": "PEER-RULE: review all the wording"}', True),
            ("escaped keys", _SHORT, '{"\\u0069d": "peer", "\\u0062r\\u0069ef": "PEER-RULE review all the wording"}', True),
            ("a brace in a value", _SHORT, '{"id": "peer", "x": ["}{", 1], "brief": "PEER-RULE review all the wording"}', True),
            ("a line per record", _SHORT, '{"id": "peer", "brief": "x"}\n{"id": "z", "brief": "PEER-RULE review all the wording"}', False),
            ("not JSON, same id", _SHORT, '// "\n{"id": "peer", "brief": "PEER-RULE review all the wording",}', True),
            ("not JSON, no outer brace", _SHORT, '"id": "z"}, {"id": "peer", "brief": "PEER-RULE review all the wording"}', True),
            ("cut off", _SHORT, '[{"id": "peer", "brief": "PEER-RULE review all the wording. And', True),
            ("nested too deep to parse", _SHORT, "[" * 200_000 + _SHORT, True),
        ):
            with self.subTest(case=case):
                self.assertTrue(may_hold_records(text.encode()))
                self.assertEqual(repeats_definition(definition_records(text.encode()), definition_records(known.encode())), repeated)
        self.assertFalse(may_hold_records(b'the "brief" of PEER, "briefs": 1'))

    def test_a_file_too_large_to_judge_is_refused(self) -> None:
        from factonio.repos import specialist_evidence as reader

        with isolated_hermes_home(stores=True) as home:
            fx = ProposingChange(home, self.ROSTER)
            padding = " " * reader._MAX_RECORDS_BYTES

            def answer(files: Files) -> str:
                target = ["git", "-C", str(fx.repo), "diff", fx.compare({"docs/large": "ORDINARY-LARGE" + padding, **files}, {})]
                return reader.read_evidence(["show", "head", "docs/large"], target, reader.Pins()).out.decode()

            self.assertIn("ORDINARY-LARGE", answer({POLICY: _LONG}))
            self.assertIn("ORDINARY-LARGE", answer({"docs/x.json": _END + padding}), "nothing is proposed")
            for files in ({POLICY: _LONG, "docs/x.json": _END + padding}, {POLICY: _LONG + padding}):
                with mock.patch.object(reader, "_BATCH_BYTES", 1), \
                        self.assertRaisesRegex(reader.EvidenceUnavailable, "too large to check"):
                    answer(files)
            with mock.patch.object(reader, "_MAX_READ_BYTES", len(padding)), \
                    self.assertRaisesRegex(reader.EvidenceUnavailable, "too large to check"):
                answer({POLICY: _LONG})
