"""Deterministic synthetic Workstreams with specialist history for `bench_scope.py` (child process only).

Writes into the Hermes home the current environment names, which the parent created and nothing has read. Two busy
Repositories with a specialist policy share the Workstreams (one in sixteen belongs to a third, policy-free control
Repository). Every Workstream gets `CARDS` Cards and `TRAIL_ROWS` Decision Trail rows: two Verify rounds each of a
numbered Change and of a second target (landed, published local-first, or an unpublished branch), with required and
advisory results, a rejection, a countersign, a running reviewer or a retargeted base by turn. Change numbers repeat
across the Repositories, and focused Workstreams also build a Change whose evidence another session recorded.
Nothing is projected here."""

from __future__ import annotations

import itertools
import json
import random
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Optional
from unittest.mock import patch

CARDS, TRAIL_ROWS = 22, 60
EPOCH = 1796990400
FOCUS = "bench-a"
PLAIN = "acme/plain"
REPOS = {"acme/alpha": "acme-alpha", "acme/beta": "acme-beta", PLAIN: "acme-plain"}
POLICY = [{"id": "sdk", "name": "SDK compatibility", "role": "required", "brief": "Flag removed methods.", "model": None},
          {"id": "maint", "name": "Maintainability", "role": "advisory", "brief": "Flag duplication.", "model": None}]
FILLER = "Synthetic benchmark evidence. " * 40


@dataclass(frozen=True)
class Target:
    repo: str
    head: str
    pr: Optional[int] = None
    branch: Optional[str] = None

    @property
    def ref(self) -> dict[str, Any]:
        return {"pr_number": self.pr} if self.branch is None else {"branch": self.branch}

    @property
    def lines(self) -> str:
        if self.branch is not None:
            return f"- Local branch target: `{self.branch}` (base=`main`, head=`{self.head}`)\n"
        return f"- Pull Request: `{self.repo}#{self.pr}`\n- Expected HEAD SHA: `{self.head}`\n"


def repo_of(index: int) -> str:
    return PLAIN if index % 16 == 15 else ("acme/alpha", "acme/beta")[index % 2]


def session_of(index: int) -> str:
    return FOCUS if index % 4 == 0 else "bench-b"


class Seeder:
    """The two open stores' writers, one shared clock and one random source."""

    def __init__(self, conn: Any, rng: random.Random) -> None:
        from factonio.config.config.specialists import required_policy_revision, validate_policy

        self.conn, self.rng = conn, rng
        self.ids, self.ticks = itertools.count(1), itertools.count()
        self.cards = self.rows = 0
        self.ws, self.session = "", ""
        self.revision = required_policy_revision(validate_policy(POLICY))

    def head(self) -> str:
        return f"{self.rng.getrandbits(160):040x}"

    def now_iso(self) -> str:
        return datetime.fromtimestamp(EPOCH + next(self.ticks) * 7, timezone.utc).isoformat()

    def start(self, index: int) -> None:
        self.ws, self.session, self.cards, self.rows = f"bench-{index:04d}", session_of(index), 0, 0
        self.log("start_workstream", repo_of(index), result="spawned")

    def log(self, decision: str, repo: str, *, evidence: Optional[dict[str, Any]] = None, result: Optional[str] = None,
            workstream: Optional[str] = None) -> str:
        from factonio.trail import log_decision

        self.rows += 1
        row = log_decision(decision, workstream=workstream or self.ws, repo_slug=REPOS[repo], phase="verify",
                           actor="cli", why="Synthetic benchmark history", evidence=evidence, result=result)
        return str(row["id"])

    def card(self, phase: str, repo: str, *, meta: Optional[dict[str, Any]], lines: str = "") -> str:
        """One Card, finished with ``meta`` as its run's metadata, or running without one."""
        self.cards += 1
        cid, at = f"t_{next(self.ids):08x}", EPOCH + next(self.ticks) * 7
        done = meta is not None
        body = f"## Factonio Card\n- Repository: `{repo}`\n{lines}\n## Seeded\n{FILLER}"
        self.conn.execute(
            "INSERT INTO tasks (id, title, body, assignee, status, created_by, created_at, started_at, completed_at, "
            "workspace_kind, tenant, session_id, skills) VALUES (?, ?, ?, 'factonio', ?, 'bench', ?, ?, ?, 'scratch', "
            "?, ?, ?)", (cid, f"[{phase}] Synthetic {self.cards}", body, "done" if done else "running", at, at,
                         at + 5 if done else None, self.ws, self.session, json.dumps([f"factonio:{phase}"])))
        self.conn.execute(
            "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
            "VALUES (?, 'factonio', ?, ?, ?, ?, ?)", (cid, "done" if done else "running", at, at + 5 if done else None,
                                                      "completed" if done else None, json.dumps(meta or {})))
        return cid


def build(seed: Seeder, target: Target, **meta: Any) -> str:
    return seed.card("build", target.repo, lines=f"- Workstream: `{seed.ws}`\n",
                     meta={"repo": target.repo, **target.ref, "head_sha": target.head, "base_branch": "main", **meta})


def verify_round(seed: Seeder, target: Target, results: dict[str, Optional[str]]) -> tuple[str, list[dict[str, Any]]]:
    """A Build and its Verify round; ``results`` gives each specialist's verdict (``None``: still running) and is
    empty for a Repository without specialists. Returns the round id and its roster rows."""
    from factonio.config.config.specialists import brief_sha256
    from factonio.verification.panel_parts.stamps import specialist_stamp_line

    build(seed, target)
    tail = f"{target.lines}- Workstream: `{seed.ws}`\n"
    passed = {"verdict": "pass", "head_sha": target.head, "reason": "checked", "findings": []}
    code, behavior = (seed.card(phase, target.repo, lines=tail, meta=passed) for phase in ("verify-code", "verify-behavior"))
    roster: list[dict[str, Any]] = []
    for reviewer in POLICY if results else ():
        rid, role, digest = reviewer["id"], reviewer["role"], brief_sha256(str(reviewer["brief"]))
        verdict = results[str(rid)]
        findings = [] if verdict == "pass" else [f"synthetic {rid} finding", "/home/synthetic/private.txt"]
        card = seed.card("verify-specialist", target.repo,
                         lines=tail + specialist_stamp_line(str(rid), str(role), seed.revision, digest),
                         meta=None if verdict is None else {**passed, "verdict": verdict, "reviewer_id": rid,
                                                            "findings": findings})
        roster.append({"id": rid, "name": reviewer["name"], "role": role, "brief_sha256": digest,
                       "model_selection": "inherit", "model": {}, "card_id": card, "start_error": None})
    local = target.branch is not None
    specialists = {"specialists": {"schema_version": 1, "policy_revision": seed.revision, "base_branch": "main",
                                   "reviewers": roster}} if roster else {}
    round_id = seed.log("spawn_verify", target.repo, result="spawned", evidence={
        "pr_number": target.pr if not local else None, "branch": target.branch, "head_sha": target.head,
        "base_branch": "main" if local else None, "target_mode": "local" if local else "pr",
        "verify_code_task_id": code, "verify_behavior_task_id": behavior, "rigor": "standard", **specialists})
    return round_id, roster


def gate(seed: Seeder, target: Target, *, base: str = "main", state: str = "OPEN") -> None:
    """The stored Merge Gate snapshot at the seeded clock: long expired, so no served label changes during a run."""
    from factonio.trail import capture_gate_snapshot

    result = {"ok": True, "repo": target.repo, "state": state, "head_sha": target.head, "base_branch": base,
              "head_rollup_state": "SUCCESS", "review_decision": None, "unresolved_threads": [],
              "mergeable": "MERGEABLE", "merge_state_status": "CLEAN", "ready_to_merge": True, "check_details": []}
    if capture_gate_snapshot(result, repo_slug=REPOS[target.repo], forge="github", change_id=target.pr,
                             url=f"https://github.com/{target.repo}/pull/{target.pr}", source="change_gate",
                             now=datetime.fromisoformat(seed.now_iso())) is None:
        raise RuntimeError("a synthetic Merge Gate snapshot was not recorded")


def countersign(seed: Seeder, target: Target, round_id: str, roster: list[dict[str, Any]]) -> None:
    from factonio.trail.countersign import build_specialist_countersign_evidence

    seed.log("countersign_specialist", target.repo, result="countersigned", evidence=build_specialist_countersign_evidence(
        repo=target.repo, forge="github", change_id=target.pr, base_branch="main", head_sha=target.head,
        policy_revision=seed.revision, round_id=round_id,
        reviewers=[{"id": r["id"], "card_id": r["card_id"], "verdict": "reject", "brief_sha256": r["brief_sha256"]}
                   for r in roster if r["role"] == "required"]))


REJECTED: dict[str, Optional[str]] = {"sdk": "reject", "maint": "pass"}
PASSED: dict[str, Optional[str]] = {"sdk": "pass", "maint": "reject"}
PENDING: dict[str, Optional[str]] = {"sdk": None, "maint": "pass"}
# The numbered Change's second round by turn: passed, rejected, running, passed but retargeted, then countersigned.
TURNS = (PASSED, REJECTED, PENDING, PASSED, REJECTED)


def numbered_unit(seed: Seeder, repo: str, number: int, turn: int, focused: Optional[str]) -> None:
    """``focused``: a Workstream of the focused session that also builds this Change, whose evidence stays here."""
    reviewed = repo != PLAIN
    first = Target(repo, seed.head(), pr=number)
    verify_round(seed, first, REJECTED if reviewed else {})
    current = replace(first, head=seed.head())
    round_id, roster = verify_round(seed, current, TURNS[turn] if reviewed else {})
    if roster and turn == 4:
        countersign(seed, current, round_id, roster)
    if focused is not None:
        own, seed.ws, seed.session = (seed.ws, seed.session, seed.cards), focused, FOCUS
        build(seed, current)
        seed.ws, seed.session, seed.cards = own
    gate(seed, current, base="release" if turn == 3 else "main")


def second_unit(seed: Seeder, repo: str, number: int, kind: int) -> None:
    """Landed (0), published local-first (1) or an unpublished branch (2)."""
    reviewed = repo != PLAIN
    target = Target(repo, seed.head(), pr=number, branch=f"feat/{seed.ws}" if kind else None)
    verify_round(seed, target, REJECTED if reviewed else {})
    target = replace(target, head=seed.head())
    round_id, roster = verify_round(seed, target, PASSED if reviewed else {})
    change = replace(target, branch=None)
    if kind == 1:
        seed.log("publish_change", repo, result="published", evidence={
            "branch": target.branch, "change_id": number, "head_sha": target.head, "base_branch": "main"})
        build(seed, change, branch=target.branch)
        gate(seed, change)
    if kind == 0:
        review = {"specialist_review": {"state": "pass", "round_id": round_id, "policy_revision": seed.revision,
                                        "reviewers": [{k: r[k] for k in ("id", "role", "card_id")} for r in roster]}}
        seed.log("land_change", repo, result="merged", evidence={
            "change_id": number, "repo": repo, "head_sha": target.head, "landed_sha": seed.head(),
            **(review if roster else {})})
        gate(seed, change, state="MERGED")


def pad(seed: Seeder, index: int, repo: str) -> None:
    """Fill the Workstream's Card and Trail quota; landings and links of archived Workstreams grow the history."""
    while seed.cards < CARDS:
        seed.card("define", repo, lines=f"- Workstream: `{seed.ws}`\n", meta={"phase": "define"})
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
    from factonio.trail.store import trail_db_path

    with closing(sqlite3.connect(f"file:{resolve_kanban_db_path()}?mode=ro", uri=True)) as conn:
        cards = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        focus = conn.execute("SELECT COUNT(DISTINCT tenant) FROM tasks WHERE session_id = ?", (FOCUS,)).fetchone()[0]
    with closing(sqlite3.connect(f"file:{trail_db_path()}?mode=ro", uri=True)) as conn:
        families = {f"{slug}:{decision}": n for slug, decision, n in conn.execute(
            "SELECT repo_slug, decision, COUNT(*) FROM decisions GROUP BY 1, 2 ORDER BY 1, 2")}
    return {"workstreams": count, "cards": cards, "trail_rows": sum(families.values()), "focus": focus,
            "families": families}


def checkpoint() -> None:
    """Fold each WAL into its database, so the image is two plain files."""
    from factonio.foundation.store_kanban import resolve_kanban_db_path
    from factonio.trail.store import trail_db_path

    for path in (resolve_kanban_db_path(), trail_db_path()):
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def seed_home(count: int, seed: int) -> dict[str, Any]:
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio.config.config import save_repos_store
    from factonio.trail.store import connect

    rng = random.Random(seed)
    save_repos_store({slug: {"repo": repo, "forge": "github", "default_branch": "main",
                             **({} if repo == PLAIN else {"specialist_reviewers": POLICY})}
                      for repo, slug in REPOS.items()})
    connect(create=True).close()  # the store a Workstream start creates; Trail writers never create it
    with connect_closing() as conn:
        seeder = Seeder(conn, rng)
        with patch("uuid.uuid4", side_effect=lambda: uuid.UUID(int=rng.getrandbits(128))), \
                patch("factonio.trail.decisions.now_iso", side_effect=seeder.now_iso):
            seed_workstreams(seeder, count)
        conn.commit()
    checkpoint()
    return facts(count)
