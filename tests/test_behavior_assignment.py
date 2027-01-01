"""Each Behavior Check is assigned one immutable public Acceptance Contract: its Card, its receipt and Trail history name
the same bytes, whatever happens to the working documents later."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo
from factonio.config.config.settings import private_digest
from tests._repo_fixtures import _cli, _complete, _get_task, assigned_contract, definition, seed_plan, stored_bytes, stored_digest
from tests.test_v2_trail_ledger import API, _client
from tests.test_verify_identity import HEAD
from tests.test_verify_panel import SPECIALISTS, TWO_VENDORS
from tests.test_verify_reuse import WS, _board, _cards, _created, _Rounds, _rows, _tool

DOCUMENT, REQUEST = "acceptance_document", "request"
DIRECT = b"The fixture's change behaves."
A = "## Goals and acceptance criteria\r\n- A keeps every row \u2713\r\n\r\n## Non-goals\n- none, and no final newline".encode()
B = b"## Goals and acceptance criteria\n- B keeps the header\n"
RIGORS: dict[str, dict[str, Any]] = {"standard": {}, "high": {"rigor": "high", "panel_models": TWO_VENDORS}}


def _sha(data: bytes) -> str:
    return stored_digest(data)


def _run_dir() -> Path:
    from factonio.config.config import run_data_dir

    return run_data_dir(WS)


def _replace(name: str, data: bytes) -> None:
    """Swap a working document for another file, as an author's editor does."""
    draft = _run_dir() / f"{name}.new"
    draft.write_bytes(data)
    draft.replace(_run_dir() / name)


def _plan(card: str, check: str) -> tuple[Path, bytes]:
    from factonio.verification.definition import decode_definition, unit_acceptance_view

    draft = definition("rows", "header", approach="Private implementation notes.")
    draft["criteria"][0]["checks"] = [check]
    spec = seed_plan(WS, draft, repository="acme/svc", card=card)
    data = unit_acceptance_view(decode_definition(json.dumps(draft).encode()), "rows").encode()
    return spec, data


def _settle(result: dict[str, Any]) -> None:
    for card in {*_cards(result), *result.get("specialist_cards", [])}:
        _complete(card, "pass", head_sha=HEAD, check=True)


def _versions() -> dict[str, bytes]:
    folder = _run_dir() / "acceptance-versions"
    return {p.name: p.read_bytes() for p in folder.iterdir()} if folder.is_dir() else {}


LEAK, LOST = "/srv/private/PAYLOAD-7f3a", hashlib.sha256(b"never stored").hexdigest()


def _assignment(sha: str, source: str = DOCUMENT, **over: Any) -> dict[str, Any]:
    return {"schema_version": 1, "role": "behavior", "card_id": "t_b", "source": source, "sha256": sha,
            "version": f"sha256:{sha}", **over}


def _receipt(**over: Any) -> dict[str, Any]:
    return {"rigor": "standard", "verify_code_task_id": "t_c", "verify_behavior_task_id": "t_b", **over}


def _receipts() -> dict[str, dict[str, dict[str, Any]]]:
    """``spawn_verify`` evidence by the state its history must show, then by what is special about it."""
    def made(assignment: Any, **over: Any) -> dict[str, Any]:
        return _receipt(**{"behavior_assignment": assignment, "acceptance_contract": True, **over})

    def off(**over: Any) -> dict[str, Any]:
        return made(_assignment(_sha(A), **over))

    good = _assignment(_sha(A))
    lanes = [{"verify_code_task_id": c, "verify_behavior_task_id": b} for c, b in (("t_c", None), ("t_d", None), (None, "t_b"))]
    panel = {"rigor": "high", "panel_id": "vp_1", "panel_lanes": lanes, "expected_lane_ids": ["t_c", "t_d", "t_b"]}
    paired = [{"verify_code_task_id": "t_c", "verify_behavior_task_id": "t_b"}]
    return {
        "assigned": {"document": made(good), "request": _receipt(behavior_assignment=_assignment(_sha(B), REQUEST)),
                     "panel": made(good, **panel), "alias": made(good, behavior_card_id="t_b")},
        "version_not_recorded": {
            "path": _receipt(acceptance_path=LEAK), "marker": _receipt(acceptance_contract=True),
            "old panel": _receipt(rigor="high", panel_id="vp_0", panel_lanes=paired)},
        "not_applicable": {mode: _receipt(verify_behavior_task_id=None, blackbox_mode=mode)
                           for mode in ("mechanical_only", "layer_a_deterministic")},
        "unavailable": {
            "lost": made(_assignment(LOST)), "null": made(None), "text": made(LEAK), "list": made([LEAK]),
            "extra": off(path=LEAK), "schema": off(schema_version=2), "bool schema": off(schema_version=True),
            "role": off(role="code"), "source": off(source=LEAK), "digest": made(_assignment(LEAK)),
            "upper": made(_assignment(_sha(A).upper())), "version": off(version=f"sha256:{_sha(B)}"),
            "card": off(card_id=LEAK), "both cards": made({**good, "card_id": LEAK}, verify_behavior_task_id=LEAK),
            "code card": off(card_id="t_c"), "no card": made(good, verify_behavior_task_id=None),
            "alias": made(good, behavior_card_id="t_x"), "both roles": made(good, verify_code_task_id="t_b"),
            "marker": made(good, acceptance_contract=None), "request marker": made(_assignment(_sha(B), REQUEST)),
            "mechanical": made(good, blackbox_mode="mechanical_only"), "panel without lanes": made(good, rigor="high"),
            "panel without behavior": made(good, **{**panel, "panel_lanes": lanes[:2]}),
            "unconfirmed panel": made(good, **{**panel, "expected_lane_ids": ["t_c", "t_d"]})}}


class _History:
    """Stored rounds of every state beside another decision, and each public read of them."""

    def __init__(self, case: unittest.TestCase) -> None:
        self.case, self.run, self.client = case, _cli(), _client()
        self.want: dict[str, tuple[str, dict[str, Any]]] = {}  # by row: what is special about it, the assignment served
        from factonio import ledger, trail
        self.note = trail.log_decision("note", why="other", evidence={"behavior_assignment": "kept"}, workstream=WS)["id"]
        from factonio.verification.use_cases import assignment_history
        from tests._repo_fixtures import seed_panel, seed_review
        for state, receipts in _receipts().items():
            for name, evidence in receipts.items():
                known = evidence["behavior_assignment"] if state == "assigned" or name == "lost" else {}
                # Malformed assignments and impossible rosters still fail closed at the pure boundary.
                case.assertEqual(assignment_history(evidence, lambda sha: sha != LOST), {**known, "state": state}, name)
                if state == "unavailable" and name not in ("lost", "null", "schema", "role", "version", "marker", "request marker"):
                    continue
                n = len(self.want) + 1
                code, behavior = f"t_c{n}", f"t_b{n}"
                facts = dict(repository="acme/svc", head=HEAD, change=7, round_id=f"d_{n}")
                if "behavior_assignment" in evidence:
                    assignment = evidence["behavior_assignment"]
                    facts["behavior_assignment"] = dict(assignment, card_id=behavior) if assignment else None
                if "acceptance_contract" in evidence:
                    facts["acceptance_contract"] = evidence["acceptance_contract"]
                if name in ("panel", "old panel"):
                    seed_panel(WS, dict(openai=code, anthropic=f"t_d{n}"), behavior, **facts)
                elif state == "not_applicable":
                    seed_review(WS, dict(code=code), mechanical_checks_receipt=dict(ran=True, ok=True, hooks_ok=True), **facts)
                else:
                    seed_review(WS, dict(code=code, behavior=behavior), **facts)
                opened = next(e for e in reversed(ledger.read(WS)) if e.type == "round.opened")
                self.want[opened.id] = name, {**(dict(known, card_id=behavior) if known else {}), "state": state}
        self.stamps = {e.id: e.at for e in ledger.read(WS)}
        case.assertEqual(len(self.stamps), 3 * len(self.want) + 2)

    def _pages(self) -> list[Any]:
        rows: list[Any] = []
        cursor, more = "", True
        while more:
            page = self.client.get(f"{API}/v2/trail?workstream={WS}&limit=4{cursor}")
            self.case.assertEqual((page.status_code, page.json()["total_count"]), (200, len(self.stamps)), page.text)
            rows += page.json()["items"]
            cursor, more = f"&before={page.json()['next_cursor']}", page.json()["has_more"]
        return rows

    def _trail(self, *argv: str) -> str:
        code, out, err = self.run("trail", "--workstream", WS, "--limit", "100", *argv)
        self.case.assertEqual(code, 0, err)
        return out

    def _reads(self) -> dict[str, list[Any]]:
        served = self.client.get(f"{API}/v2/trail?workstream={WS}&limit=100")
        self.case.assertEqual(served.status_code, 200, served.text)
        return {"cli": json.loads(self._trail("--json"))["decisions"], "full": served.json()["items"], "v2": self._pages(),
                "one": [self.client.get(f"{API}/trail/{row}").json()["decision"] for row in (self.note, *self.want)]}

    def _check_text(self, text: str, stamps: dict[str, str]) -> None:
        lines = text.replace("\n    ", " ").splitlines()
        for row, (name, found) in self.want.items():
            [line] = [line for line in lines if stamps[row] in line]
            display = dict(found)
            if "version" in found:
                display["sha256"] = found["sha256"][:8]
                display["version"] = f"sha256:{display['sha256']}"
            self.case.assertIn(f"behavior_assignment={json.dumps(display, sort_keys=True)}", line, name)
            self.case.assertNotRegex(line, r"[a-fA-F0-9]{40,64}")

    def check(self) -> None:
        """Every read serves the wanted state of each row, and none changes the store or the run's files."""
        from factonio.trail import query_decisions

        facts, files = query_decisions(workstream=WS, limit=100), sorted(_run_dir().rglob("*"))
        for read, rows in self._reads().items():
            served = {r["id"]: r["evidence"]["behavior_assignment"] for r in rows if "behavior_assignment" in r["evidence"]}
            self.case.assertEqual(served.pop(self.note), "kept", read)
            self.case.assertEqual({row: (self.want[row][0], found) for row, found in served.items()}, self.want, read)
        with self.case.subTest(surface="text"):
            self._check_text(self._trail(), self.stamps)
        with self.case.subTest(surface="markdown"):
            self._check_text(self._trail("--markdown"), self.stamps)
        self.case.assertEqual(self.client.get(f"{API}/trail/d_absent").status_code, 404)
        self.case.assertEqual(query_decisions(workstream=WS, limit=100), facts)
        self.case.assertEqual(sorted(_run_dir().rglob("*")), files)


class TestBehaviorAssignment(_Rounds):
    def test_delayed_open(self) -> None:
        from factonio.orchestrator import verify
        targets = []
        for rigor, args in RIGORS.items():
            with self.subTest(rigor=rigor), self._home():
                _, original = _plan("t_first", "export --all")
                name = f"{_sha(original)}.md"
                self.assertNotIn(name, _versions())
                create = verify.create_verify_card

                def checked(*a: Any, name=name, original=original, create=create, **kw: Any) -> str:
                    self.assertEqual(_versions()[name], stored_bytes(original))
                    _replace("acceptance.md", B)
                    return create(*a, **kw)

                with mock.patch.object(verify, "create_verify_card", checked):
                    first = _tool(unit="rows", **args)
                self.assertEqual((_run_dir() / "acceptance.md").read_bytes(), B)
                target = assigned_contract(self, first, original, DOCUMENT)
                again = _tool(unit="rows", **args)
                self.assertIs(again["round_reused"], True)
                self.assertEqual(_created(again), _created(first))
                self.assertEqual((sorted(_board()), len(_rows())), (sorted(_cards(first)), 1))
                (_run_dir() / "acceptance.md").unlink()
                self.assertEqual(_created(_tool(unit="rows", **args)), _created(first))
                assigned_contract(self, first, original, DOCUMENT)
                _settle(first)
                _, changed = _plan("t_next", "export --rows")
                fresh = _tool(unit="rows", **args)
                self.assertNotIn("round_reused", fresh)
                self.assertNotEqual(assigned_contract(self, fresh, changed, DOCUMENT), target)
                self.assertEqual(assigned_contract(self, first, original, DOCUMENT), target)
                _settle(fresh)
                _plan("t_equal", "export --all")
                equal = _tool(unit="rows", **args)
                self.assertFalse(set(_cards(equal)) & set(_cards(first)))
                self.assertEqual(assigned_contract(self, equal, original, DOCUMENT), target)
                self.assertEqual(target.name, name)
                targets.append(target.name)
        self.assertEqual(len(set(targets)), 2, "equal text has another digest in another home")

    def test_source_boundaries(self) -> None:
        with self._home():
            for args in RIGORS.values():
                for data in (A, B, b" ", b"```\n## Technical approach\nsecret"):
                    _replace("acceptance.md", data)
                    _replace("spec.md", data + b"\n## Technical approach\nsecret")
                    result = _tool(**args)
                    assigned_contract(self, result, DIRECT, REQUEST)
                    _settle(result)
        with self._home():
            spec, expected = _plan("t_def", "export --all")
            self.assertIn(b"header", spec.read_bytes())
            self.assertNotIn(b"header", expected)
            self.assertNotIn(b"Private implementation", expected)
            for unit in (None, "absent"):
                self.assertFalse(_tool(unit=unit)["ok"])
            self.assertEqual((_board(), _rows()), ({}, []))
            spec.unlink()
            self.assertFalse(_tool(unit="rows")["ok"])
            self.assertEqual((_board(), _rows()), ({}, []))

    def test_version_reads_retain_no_descriptor(self) -> None:
        from factonio.foundation import confined_fs
        from factonio.foundation.run_files import intact_version
        from factonio.orchestrator.run_documents import store_contract

        def held() -> int:
            return len(os.listdir("/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"))

        with self._home():
            good, bad = (store_contract(WS, data)[1] for data in (A, B))
            bad.unlink()
            bad.mkdir()
            root, gone = good.parent, good.with_name(f"{LOST}.md")
            os.mkfifo(root / "pipe")
            refusals = {bad.name: (IsADirectoryError, False), gone.name: (FileNotFoundError, True),
                        "pipe": (confined_fs.NotRegularFile, True)}
            before = held()
            for _ in range(6):
                self.assertEqual([intact_version(root, p) for p in (good, bad, gone)], [True, False, False])
                self.assertEqual(confined_fs.read_confined(root, good.name, 5), A[:5])
                for name, (kind, absent) in refusals.items():
                    with self.assertRaises(OSError) as caught:
                        confined_fs.read_confined(root, name, 5)
                    self.assertEqual((type(caught.exception), confined_fs.observed_absent(caught.exception)), (kind, absent))
            for call in ("fdopen", "fstat"):
                with mock.patch.object(os, call, side_effect=OSError(5, "I/O error")):
                    self.assertFalse(intact_version(root, good))
                    with self.assertRaises(OSError):
                        confined_fs.read_confined(root, good.name, 5)
            self.assertEqual(held(), before)
            (root / "pipe").unlink()
            from factonio import ledger
            from tests._repo_fixtures import seed_review
            for n, sha in enumerate((_sha(A), _sha(B), LOST)):
                seed_review(WS, dict(code=f"t_c{n}", behavior=f"t_b{n}"), repository="acme/svc", change=1, head=HEAD,
                            round_id=f"d_{n}", behavior_assignment=_assignment(sha, card_id=f"t_b{n}"), acceptance_contract=True)
            a, b, lost = [e.id for e in ledger.read(WS) if e.type == "round.opened"]
            client, files, counts = _client(), sorted(_run_dir().rglob("*")), []
            for _ in range(7):
                page = client.get(f"{API}/v2/trail?workstream={WS}")
                self.assertEqual(page.status_code, 200, page.text)
                self.assertEqual({r["id"]: r["evidence"]["behavior_assignment"]["state"] for r in page.json()["items"]
                                  if "behavior_assignment" in r["evidence"]},
                                 {a: "assigned", b: "unavailable", lost: "unavailable"})
                counts.append(held())
            self.assertEqual(counts[1:], counts[:1] * 6)
            self.assertEqual(sorted(_run_dir().rglob("*")), files)

    def test_assignment_history(self) -> None:
        from factonio.orchestrator.run_documents import store_contract
        from factonio.projections import assignments

        with self._home():
            made = {data: store_contract(WS, data)[1] for data in (A, B)}
            history = _History(self)
            history.check()
            with mock.patch.object(assignments, "intact_version", wraps=assignments.intact_version) as observed:
                history.client.get(f"{API}/v2/trail?workstream={WS}&limit=100")
            self.assertEqual(sorted(c.args[1].stem for c in observed.call_args_list), sorted([_sha(A), _sha(B), LOST]))
            _replace("acceptance.md", A)
            made[A].chmod(0o600)
            made[A].write_bytes(A[:-1] + b"X")
            history.want = {row: (name, {**found, "state": "unavailable"} if found.get("sha256") == _sha(A) else found)
                            for row, (name, found) in history.want.items()}
            history.check()
        self._judges_only_the_returned_rows_of_a_valid_workstream()

    def _judges_only_the_returned_rows_of_a_valid_workstream(self) -> None:
        from factonio.orchestrator.run_documents import store_contract
        from factonio.projections import assignments

        with self._home():
            for data in (A, B):
                store_contract(WS, data)
            bare = {"head_sha": HEAD, "pr_number": 7}
            from factonio import ledger, trail
            note = trail.log_decision("note", workstream=WS, why="bare", evidence=bare)
            self.assertEqual(_client().get(f"{API}/trail/{note['id']}").json()["decision"]["evidence"], bare)
            for name in (WS.upper(), WS.replace("-", "/"), f"{WS}/", f" {WS}", ""):
                row_data = dict(id="d_invalid", decision="round.opened", workstream=name, evidence=_receipt(
                    behavior_assignment=_assignment(_sha(A)), acceptance_contract=True))
                self.assertNotIn("behavior_assignment", assignments.with_assignments([row_data])[0]["evidence"])
            from tests._repo_fixtures import seed_review
            for row in ("d_1", "d_7"):
                seed_review(WS, dict(code=f"t_c{row}", behavior=f"t_b{row}"), repository="acme/svc", change=7,
                            round_id=row, head=HEAD, acceptance_contract=True,
                            behavior_assignment=_assignment(_sha(A if row == "d_1" else B), card_id=f"t_b{row}"))
            events = ledger.read(WS)
            first, last = [e.id for e in events if e.type == "round.opened"]
            want = {first: "assigned", last: "assigned"}
            names = [e.id for e in events]
            client = _client()
            code, out, err = _cli()("trail", "--json")
            self.assertEqual(code, 0, err)
            reads = {"cli": json.loads(out)["decisions"],
                     "v2": client.get(f"{API}/v2/trail").json()["items"],
                     "one": [client.get(f"{API}/trail/{row}").json()["decision"] for row in names]}
            for read, rows in reads.items():
                self.assertEqual({r["id"]: r["evidence"]["behavior_assignment"]["state"] for r in rows
                                  if "behavior_assignment" in r["evidence"]}, want, read)
                self.assertEqual({r["id"] for r in rows}, set(names), read)
            for query in ("v2/trail?limit=3", f"trail/{last}"):
                with mock.patch.object(assignments, "intact_version", wraps=assignments.intact_version) as observed:
                    self.assertEqual(client.get(f"{API}/{query}").status_code, 200)
                self.assertEqual([c.args[1].stem for c in observed.call_args_list], [_sha(B)], query)

    def _faults(self) -> dict[str, Callable[[], Any]]:
        from factonio.verification import review_record
        from factonio.orchestrator import run_documents, verify

        create = verify.create_verify_card

        def no_behavior(*args: Any, **kw: Any) -> str:
            if kw["lane"].endswith("behavior"):
                raise ValueError("late lane")
            return create(*args, **kw)

        return {
            "publication": lambda: mock.patch.object(run_documents, "publish_new_file", side_effect=OSError(28, "No space left")),
            "unproven publication": lambda: mock.patch.object(run_documents, "intact_version", return_value=False),
            "lane": lambda: mock.patch.object(verify, "create_verify_card", no_behavior),
            "receipt": lambda: mock.patch.object(review_record, "admit", side_effect=OSError(28, "No space left")),
            "binding": lambda: mock.patch.object(verify, "assignment_evidence", side_effect=ValueError("no match")),
        }

    def test_recording_failure(self) -> None:
        for rigor, args in RIGORS.items():
            with self._home():
                _, original = _plan("t_first", "export --all")
                old_umask = os.umask(0)
                try:
                    first = _tool(unit="rows", **args)
                finally:
                    os.umask(old_umask)
                target = assigned_contract(self, first, original, DOCUMENT)
                info = target.stat()
                self.assertEqual((stat.S_IMODE(info.st_mode), info.st_nlink, stat.S_IMODE(target.parent.stat().st_mode)),
                                 (0o400, 1, 0o700))
                _settle(first)
                _, changed = _plan("t_next", "export --rows")
                held = _board(), _rows()
                self.assertEqual(set(held[0].values()), {"done"})
                for fault, broken in self._faults().items():
                    with self.subTest(rigor=rigor, fault=fault):
                        with broken():
                            self.assertFalse(_tool(unit="rows", **args)["ok"])
                        self.assertEqual((_board(), _rows()), held)
                        assigned_contract(self, first, original, DOCUMENT)
                        self.assertEqual([n for n in _versions() if not n.endswith(".md")], [])
                assigned_contract(self, _tool(unit="rows", **args), changed, DOCUMENT)
        self._refuses_unsafe_entries()

    def _refuses_unsafe_entries(self) -> None:
        def plain(path: Path, data: bytes = DIRECT, mode: int = 0o400) -> None:
            path.write_bytes(data)
            path.chmod(mode)

        def aliased(path: Path) -> None:
            plain(path.parent.parent / "copy.md")
            os.link(path.parent.parent / "copy.md", path)

        def linked(path: Path) -> None:
            plain(path.parent.parent / "copy.md")
            path.symlink_to(path.parent.parent / "copy.md")

        def moved(path: Path) -> None:
            path.parent.rename(path.parent.parent / "elsewhere")
            path.parent.symlink_to(path.parent.parent / "elsewhere", target_is_directory=True)

        cases: dict[str, Callable[[Path], None]] = {
            "other bytes": lambda p: plain(p, A), "readable by others": lambda p: plain(p, mode=0o444),
            "executable": lambda p: plain(p, mode=0o500), "hard link": aliased, "symbolic link": linked,
            "directory": Path.mkdir, "open folder": lambda p: p.parent.chmod(0o755), "linked folder": moved}
        for case, make in cases.items():
            with self.subTest(case=case), self._home():
                folder = _run_dir() / "acceptance-versions"
                folder.mkdir(mode=0o700)
                _replace("acceptance.md", B)
                make(folder / f"{_sha(DIRECT)}.md")
                before = {p: p.lstat() for p in _run_dir().rglob("*")}
                refused = _tool()
                self.assertFalse(refused["ok"], refused)
                self.assertIn("Acceptance Contract could not be stored", refused["error"])
                self.assertEqual((_board(), _rows()), ({}, []))
                for path, info in before.items():
                    self.assertEqual((path.lstat().st_ino, path.lstat().st_mode), (info.st_ino, info.st_mode))

    def test_role_separation(self) -> None:
        from factonio.evals.barrier_argv import bb_readable, terminal_findings
        from tests.test_mechanical_verify_gate import _offline

        def pinned() -> tuple[Any, Any]:
            evidence = _rows()[-1]["evidence"]
            return evidence["review_key"], evidence["review_pins"]["inputs"]

        with self._home(specialists=SPECIALISTS):
            spec = _run_dir() / "spec.md"
            whole = {"specification": private_digest(spec.read_bytes())}
            seen = []
            for data in (A, B, b""):
                _replace("acceptance.md", data)
                result = _tool()
                target = assigned_contract(self, result, DIRECT, REQUEST)
                self.assertEqual(len(result["specialist_cards"]), 2)
                for card in _cards(result):
                    if card != result["verify_behavior_task_id"]:
                        body = _get_task(card).body
                        self.assertIn(str(spec), body)
                        self.assertNotIn(target.parent.name, body)
                        self.assertNotIn("acceptance.md", body)
                seen.append(pinned())
                _settle(result)
            self.assertEqual(seen, [(seen[0][0], whole)] * 3)
            draft = b"# Draft\n\n## Goals and acceptance criteria\n- second\n"
            _replace("spec.md", draft)
            assigned_contract(self, _tool(), DIRECT, REQUEST)
            self.assertEqual(pinned(), (seen[0][0], {"specification": private_digest(draft)}))

        with isolated_hermes_home(stores=True) as home, _offline():
            repo, _, head = _feature_repo(home, globs=["svc/*.py"])
            _register_repo(repo, specs=(WS,))
            _replace("acceptance.md", A)
            request = ("verify", "acme/svc", "--workstream", WS, "--branch", "feat", "--head-sha", head, "--no-ui", "--json")
            self.assertEqual(_cli()(*request, "--mechanical-only")[0], 0)
            self.assertEqual(_rows(), [])
            earned = json.loads(_cli()(*request)[1])
            self.assertEqual((earned["blackbox_mode"], earned["verify_behavior_task_id"]), ("mechanical_only", None))
            self.assertNotIn("acceptance_path", earned)
            [row] = _rows()
            self.assertFalse({"behavior_assignment", "acceptance_contract"} & set(row["evidence"]))
            self.assertEqual(_versions(), {})
            served = json.loads(_cli()("trail", "--workstream", WS, "--json")[1])["decisions"]
            self.assertEqual([d["evidence"]["behavior_assignment"] for d in served if d["decision"] == "round.opened"],
                             [{"state": "not_applicable"}])

        run, name = "/h/plugin-data/factonio/runs/w", "acceptance-versions/" + "0a" * 32
        self.assertTrue(bb_readable(f"{run}/{name}.md"))
        self.assertEqual(terminal_findings(f"sha256sum {run}/{name}.md", "verify-behavior"), [])
        for path in (f"{run}/acceptance-versions", f"{run}/{name}", f"{run}/{name}.py", f"{run}/{name}/x.md", f"{run}/x/{name}.md",
                     f"{run}/{name.upper()}.md", f"{run}/{name[:-1]}.md", f"{run}/acceptance-versions/notes.md", "src/app.py"):
            with self.subTest(path=path):
                self.assertFalse(bb_readable(path))
                self.assertEqual([f[0] for f in terminal_findings(f"sha256sum {path}", "verify-behavior")], ["source_read"])


if __name__ == "__main__":
    unittest.main()
