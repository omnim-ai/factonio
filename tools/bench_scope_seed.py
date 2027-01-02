"""Deterministic synthetic Workstreams with specialist history for `bench_scope.py` (child process only).

Writes only into a disposable home it first claims for itself (`claim_home`): one the parent created, holding no file
yet. Two busy Repositories with a specialist policy share the Workstreams (one in sixteen belongs to a third,
policy-free control Repository). Every Workstream gets `CARDS` Cards and `TRAIL_ROWS` Decision Trail rows: two Verify
rounds each of a numbered Change and of a second target (landed, published local-first, or an unpublished branch), with
required and advisory results, a rejection, an acceptance, a running reviewer or a retargeted base by turn. Change
numbers repeat across the Repositories, and focused Workstreams also build a Change whose evidence another session
recorded. Cards, rosters and round evidence are written by `verify_fixture_store`. Nothing is projected here."""

from __future__ import annotations

import itertools
import json
import os
import random
import sqlite3
import stat
import uuid
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Optional
from unittest.mock import patch

if TYPE_CHECKING:  # the parent process imports this module without the product on its path
    from verify_fixture_seed import Card, Target

CARDS, TRAIL_ROWS = 22, 60
EPOCH = 1796990400
FOCUS = "bench-a"
CLAIM = ".bench-scope-seed"  # left in the home: a claimed (or copied) one is never seeded again
PLAIN = "acme/plain"
REPOS = {"acme/alpha": "acme-alpha", "acme/beta": "acme-beta", PLAIN: "acme-plain"}
POLICY = [{"id": "sdk", "name": "SDK compatibility", "role": "required", "brief": "Flag removed methods.", "model": None},
          {"id": "maint", "name": "Maintainability", "role": "advisory", "brief": "Flag duplication.", "model": None}]
FILLER = "Synthetic benchmark evidence. " * 40


@dataclass(frozen=True)
class Home:
    """The disposable home, as `verify_fixture_store.prove_fresh` checks it."""

    path: Path
    identity: tuple[int, int]

    def intact(self) -> bool:
        st = os.lstat(self.path)
        return stat.S_ISDIR(st.st_mode) and (st.st_dev, st.st_ino) == self.identity


def claim_home() -> None:
    """Own the current ``HOME`` exclusively before anything is written, or refuse it unchanged: a private directory
    that holds no file at all, inside which every store a seed writes (board, Trail, registry with its policies, Merge
    Gate snapshots) resolves and is absent. The claim is one exclusive create, so of two seeders only one proceeds."""
    from verify_fixture_store import SeedSetupError, prove_fresh

    home = Path(os.environ["HOME"])
    st = os.lstat(home)
    prove_fresh(Home(home, (st.st_dev, st.st_ino)))
    if any(path.is_symlink() or not path.is_dir() for path in home.rglob("*")):
        raise SeedSetupError("the disposable home already holds a file")
    try:
        os.close(os.open(home / CLAIM, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
    except FileExistsError:
        raise SeedSetupError("another process is seeding this home") from None


def repo_of(index: int) -> str:
    return PLAIN if index % 16 == 15 else ("acme/alpha", "acme/beta")[index % 2]


def session_of(index: int) -> str:
    return FOCUS if index % 4 == 0 else "bench-b"


class Seeder:
    """The two open stores' writers, one shared clock and one random source."""

    def __init__(self, conn: Any, rng: random.Random) -> None:
        from verify_fixture_seed import Repo

        from factonio.config.config.specialists import required_policy_revision, validate_policy

        self.conn, self.rng = conn, rng
        self.ids, self.ticks = itertools.count(1), itertools.count()
        self.cards = self.rows = 0
        self.ws, self.session = "", ""
        policy = validate_policy(POLICY)
        self.revision = required_policy_revision(policy)
        self.repos = {full: Repo(full, slug, () if full == PLAIN else tuple(policy))
                      for full, slug in REPOS.items()}

    def head(self) -> str:
        return f"{self.rng.getrandbits(160):040x}"

    def now_iso(self) -> str:
        from factonio.foundation.vocabulary import iso

        return iso(datetime.fromtimestamp(EPOCH + next(self.ticks) * 7, timezone.utc))

    def start(self, index: int) -> None:
        self.ws, self.session, self.cards, self.rows = f"bench-{index:04d}", session_of(index), 0, 0
        self.created: list[Card] = []
        from verify_fixture_store import accept

        accept(self.ws, self.repos[repo_of(index)].slug, self.repos[repo_of(index)].full)
        self.rows += 1

    def log(self, decision: str, repo: str, *, evidence: Optional[dict[str, Any]] = None, result: Optional[str] = None,
            workstream: Optional[str] = None) -> str:
        from factonio.trail import log_decision

        self.rows += 1
        if decision in ("land_change", "publish_change"):
            from factonio import ledger
            stream = workstream or self.ws
            data = dict(kind=decision.removesuffix("_change"), slug=REPOS[repo], surface="cli",
                        workstream=stream, card_id="", initial={})
            facts = {str(result): True, **(evidence or {})}
            events = ledger.append(stream, lambda _: [
                ledger.New("action.requested", "orchestrator", data),
                ledger.New("action.settled", "system", dict(outcome="done", result=facts), cause=ledger.PREVIOUS),
            ])
            return events[-1].id
        row = log_decision(decision, workstream=workstream or self.ws, repo_slug=REPOS[repo], phase="verify",
                           actor="cli", why="Synthetic benchmark history", evidence=evidence, result=result)
        return str(row["id"])

    def workstream(self, repo: str) -> Any:
        from verify_fixture_seed import Workstream

        return Workstream(self.ws, self.repos[repo], (), (), ())

    def card(self, phase: str, repo: str, *, running: bool = False, meta: Optional[dict[str, Any]] = None,
             **facts: Any) -> Card:
        """One Card of the current Workstream, finished or ``running``; ``meta`` adds to its run's metadata."""
        from verify_fixture_seed import Card
        from verify_fixture_store import insert_card

        self.cards += 1
        found = {"verdict": None, "target": None, **facts}
        card = Card(id=f"t_{next(self.ids):08x}", phase=phase, status="running" if running else "done",
                    title=f"[{phase}] Synthetic {self.cards}", unit=None, parents=(), repo=repo, **found)
        self.created.append(card)
        insert_card(self.conn, self.workstream(repo), card, None, EPOCH + next(self.ticks) * 7)
        self.conn.execute("UPDATE tasks SET session_id = ?, body = body || ? WHERE id = ?", (self.session, FILLER, card.id))
        self.conn.execute("UPDATE task_runs SET metadata = json_patch(metadata, ?) WHERE task_id = ?",
                          (json.dumps(meta or {}), card.id))
        return card


class Reviewed(NamedTuple):
    """One recorded Verify round: its Build, id and roster rows (none without a policy)."""

    build: Card
    round_id: str
    roster: list[dict[str, Any]]


def specialist_card(seed: Seeder, repo: str, target: Target, reviewer: str, verdict: Optional[str]) -> str:
    from verify_fixture_seed import Lane

    findings = [] if verdict in ("pass", None) else [f"synthetic {reviewer} finding", "/home/synthetic/private.txt"]
    return seed.card("verify-specialist", repo, target=target, lane=Lane("specialist", reviewer=reviewer), verdict=verdict,
                     running=verdict is None, meta={"findings": findings} if findings else None).id


def verify_round(seed: Seeder, repo: str, target: Target, results: dict[str, Optional[str]]) -> Reviewed:
    """A Build and its Verify round; ``results`` gives each specialist's verdict (``None``: still running)."""
    from verify_fixture_seed import Lane, Plan, Round
    from verify_fixture_store import record_rounds, spawn_evidence

    built = seed.card("build", repo, target=target)
    code, behavior = (seed.card(f"verify-{check}", repo, target=target, lane=Lane(check), verdict="pass").id
                      for check in ("code", "behavior"))
    cards = tuple((rid, specialist_card(seed, repo, target, rid, results[rid])) for rid in seed.repos[repo].round_order())
    rnd = Round(built.id, None, target, (code,), (behavior,), (), None, cards)
    ws = replace(seed.workstream(repo), cards=tuple(seed.created), rounds=(rnd,))
    evidence = spawn_evidence(ws, rnd)
    seed.rows += 1
    [round_id] = record_rounds(Plan((seed.repos[repo],), (ws,)))
    return Reviewed(built, round_id, evidence.get("specialists", {}).get("reviewers", []))


def gate(seed: Seeder, repo: str, target: Target, *, base: str = "main", state: str = "OPEN") -> None:
    """The stored Merge Gate snapshot at the seeded clock: long expired, so no served label changes during a run."""
    from factonio.trail import capture_gate_snapshot

    result = {"ok": True, "repo": repo, "state": state, "head_sha": target.head_sha, "base_branch": base,
              "head_rollup_state": "SUCCESS", "review_decision": None, "unresolved_threads": [],
              "mergeable": "MERGEABLE", "merge_state_status": "CLEAN", "ready_to_merge": True, "check_details": []}
    if capture_gate_snapshot(result, repo_slug=REPOS[repo], forge="github", change_id=target.pr_number,
                             url=f"https://github.com/{repo}/pull/{target.pr_number}", source="change_gate",
                             now=datetime.fromisoformat(seed.now_iso())) is None:
        raise RuntimeError("a synthetic Merge Gate snapshot was not recorded")


def specialist_question(seed: Seeder, repo: str, target: Target, done: Reviewed, *, accept: bool) -> None:
    from factonio import ledger
    from factonio.orchestrator import decisions, review_questions
    from factonio.verification.decision_host import Caller

    failures = [{"id": r["id"], "card_id": r["card_id"], "verdict": "reject", "brief_sha256": r["brief_sha256"]}
                for r in done.roster if r["role"] == "required"]
    review = dict(repo=repo, forge="github", change_id=target.pr_number, base_branch="main", head_sha=target.head_sha,
                  policy_revision=seed.revision, round_id=done.round_id, reviewers=failures, attempts=None)
    facts = dict(repository=repo, slug=REPOS[repo], scope="specialist", after="", review=review, reruns={}, unit=None,
                 round=done.round_id, change_id=target.pr_number, card_id=failures[0]["card_id"], before_publication=False,
                 findings=["Synthetic failure."])
    # The board is still being seeded. Supply its synthetic facts, not an actual forge or a live session.
    ask = review_questions._data(facts, "")
    [asked] = ledger.append(seed.ws, lambda _: [ledger.New("decision.asked", "system", ask)])
    if accept:
        with patch.object(review_questions, "_read", return_value=[facts]), patch.object(decisions, "finished", return_value=False), \
                patch.object(decisions, "require_known_state"):
            decisions.decide(seed.ws, asked.id, "accept_review", "Synthetic benchmark acceptance.", ask["digest"],
                             Caller("desktop", False, (), True))


REJECTED: dict[str, Optional[str]] = {"sdk": "reject", "maint": "pass"}
PASSED: dict[str, Optional[str]] = {"sdk": "pass", "maint": "reject"}
PENDING: dict[str, Optional[str]] = {"sdk": None, "maint": "pass"}
# The numbered Change's second round by turn: passed, rejected, running, passed but retargeted, then accepted.
TURNS = (PASSED, REJECTED, PENDING, PASSED, REJECTED)


def reviewed_twice(seed: Seeder, repo: str, target: Target, last: dict[str, Optional[str]]) -> tuple[Target, Reviewed]:
    """A rejected round of ``target``, then one with the ``last`` results at a new head; returns that newest one."""
    verify_round(seed, repo, target, REJECTED)
    current = replace(target, head_sha=seed.head())
    return current, verify_round(seed, repo, current, last)


def numbered_unit(seed: Seeder, repo: str, number: int, turn: int, focused: Optional[str]) -> None:
    """``focused``: a Workstream of the focused session that also builds this Change, whose evidence stays here."""
    from verify_fixture_seed import Target

    current, done = reviewed_twice(seed, repo, Target(number, None, "main", seed.head()), TURNS[turn])
    if done.roster and turn in (1, 4):
        specialist_question(seed, repo, current, done, accept=turn == 4)
    if focused is not None:
        own, seed.ws, seed.session = (seed.ws, seed.session, seed.cards), focused, FOCUS
        from factonio.foundation import store_kanban
        from verify_fixture_seed import Round
        from verify_fixture_store import _reviewed_build
        built = seed.card("build", repo, target=current)
        # The board alone no longer establishes that a second Workstream built this Change.
        ws = replace(seed.workstream(repo), cards=tuple(seed.created))
        _reviewed_build(ws, Round(built.id, None, current, (), (), (), None, ()), store_kanban.board_id(None))
        seed.ws, seed.session, seed.cards = own
    gate(seed, repo, current, base="release" if turn == 3 else "main")


def second_unit(seed: Seeder, repo: str, number: int, kind: int) -> None:
    """Landed (0), published local-first (1) or an unpublished branch (2)."""
    from verify_fixture_seed import Target

    branch = f"feat/{seed.ws}" if kind else None
    target, done = reviewed_twice(seed, repo, Target(None if kind else number, branch, "main", seed.head()), PASSED)
    change = replace(target, pr_number=number, branch=None)
    if kind == 1:
        seed.log("publish_change", repo, result="published", evidence={
            "branch": branch, "change_id": number, "head_sha": target.head_sha, "base_branch": "main"})
        seed.card("build", repo, target=change, meta={"branch": branch})
        gate(seed, repo, change)
    if kind == 0:
        review = {"specialist_review": {"state": "pass", "round_id": done.round_id, "policy_revision": seed.revision,
                                        "reviewers": [{k: r[k] for k in ("id", "role", "card_id")} for r in done.roster]}}
        seed.log("land_change", repo, result="merged", evidence={
            "change_id": number, "repo": repo, "head_sha": target.head_sha, "landed_sha": seed.head(),
            **(review if done.roster else {})})
        gate(seed, repo, change, state="MERGED")


def pad(seed: Seeder, index: int, repo: str) -> None:
    """Fill the Workstream's Card and Trail quota; landings and links of archived Workstreams grow the history."""
    while seed.cards < CARDS:
        seed.card("define", repo, meta={"phase": "define"})
    archived = f"archived-{index:04d}"
    for n in range(TRAIL_ROWS - seed.rows):
        number = 100000 + index * 100 + n
        evidence = {"repo": repo, "change_id": number, "head_sha": seed.head(), "base_branch": "main",
                    "branch": f"old/{number}", "synthetic": FILLER[:220]}
        decision, result, owner = (("harness_check", "pass", None), ("owner_note", None, None),
                                   ("publish_change", "published", archived), ("land_change", "merged", archived))[n % 4]
        seed.log(decision, repo, evidence=evidence, result=result, workstream=owner)


def seed_workstreams(seed: Seeder, count: int) -> None:
    for index in range(count):
        repo, pair = repo_of(index), index // 2
        seed.start(index)
        focused = f"bench-{index - 2:04d}" if index >= 2 and session_of(index - 2) == FOCUS else None
        numbered_unit(seed, repo, 1000 + pair, pair % len(TURNS), focused)
        second_unit(seed, repo, 5000 + pair, pair % 3)
        pad(seed, index, repo)


def facts(count: int) -> dict[str, Any]:
    """The seeded sizes, counted in the stores themselves."""
    from factonio.foundation.store_kanban import resolve_kanban_db_path
    from collections import Counter
    from factonio.ledger.reviews import review_rows
    from factonio import ledger

    with closing(sqlite3.connect(f"file:{resolve_kanban_db_path()}?mode=ro", uri=True)) as conn:
        cards = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        focus = conn.execute("SELECT COUNT(DISTINCT tenant) FROM tasks WHERE session_id = ?", (FOCUS,)).fetchone()[0]
    families: Counter[str] = Counter()
    for history in ledger.histories(tuple(ledger.TYPES)).values():
        for event in history:
            data = event.data
            name = data.get("code")
            if event.type == "action.requested" and data["kind"] in ("land", "publish"):
                name = data["kind"] + "_change"
            elif event.type in ("round.opened", "request.accepted"):
                name = event.type
            if name:
                families[f"{data.get('slug') or data['repo']}:{name}"] += 1
    accepted = Counter(f"{row['repo_slug']}:review_rejected" for row in review_rows(specialists=True))
    return {"workstreams": count, "cards": cards, "trail_rows": sum(families.values()), "focus": focus,
            "families": {**families, **accepted}}


def checkpoint() -> None:
    """Fold each WAL into its database, so the image is two plain files."""
    from factonio.foundation.store_kanban import resolve_kanban_db_path

    # The ledger closes its last connection after each append, checkpointing the WAL.
    with closing(sqlite3.connect(resolve_kanban_db_path())) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def seed_home(count: int, seed: int) -> dict[str, Any]:
    """Claim the home (`claim_home`), then write the ``count`` Workstreams; the sizes read back from the stores."""
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio.config.config import save_repos_store
    from hermes_filter import bind_filter

    bind_filter()
    claim_home()
    rng = random.Random(seed)
    save_repos_store({slug: {"repo": repo, "forge": "github", "default_branch": "main",
                             **({} if repo == PLAIN else {"specialist_reviewers": POLICY})}
                      for repo, slug in REPOS.items()})
    with connect_closing() as conn:
        seeder = Seeder(conn, rng)
        with patch("uuid.uuid4", side_effect=lambda: uuid.UUID(int=rng.getrandbits(128))), \
                patch("factonio.ledger.store.now_iso", side_effect=seeder.now_iso), \
                patch("factonio.ledger.store.secrets.token_hex", side_effect=lambda n: rng.randbytes(n).hex()):
            seed_workstreams(seeder, count)
        conn.commit()
    checkpoint()
    return facts(count)
