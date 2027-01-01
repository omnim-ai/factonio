"""Materialize a validated `--seed` plan (`verify_fixture_seed.Plan`) into the fixture's own disposable home, once,
before the session serves.

Every destination is first proven fresh inside the run directory this process created (`prove_fresh`), the stores are
initialized through the product's own schema, and the plan is written as the stored facts the product itself records:
Card rows (stamped headers, run metadata and parent links) in `kanban.db`, `start_workstream` / `spawn_verify` /
note rows through `trail.log_decision`, Design questions and answers through the ledger, registration (`add_repo`, no clone and no
forge call) and an open Merge Gate snapshot per numbered Change. The specialist reviewer policy is written here by a
fixture-local writer into this run's own `repos.json`: no product writer gains a path around its owner gate. Nothing
is projected or decided here; the Dashboard computes counts, decisions and action pins from these rows.
"""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional, Protocol

from verify_fixture_seed import Card, Plan, Repo, Round, TrailEntry, Workstream, pr_builds, target_ref

from factonio import ledger, trail
from factonio.arena.arena.manifests import runs_root
from factonio.foundation.validators import safe_workstream_dirname
from factonio.config.config import repos_store_file
from factonio.config.config.specialists import POLICY_KEY, ROSTER_SCHEMA_VERSION, SpecialistReviewer, brief_sha256
from factonio.foundation import store_kanban
from factonio.orchestrator.build import stack_sections
from factonio.orchestrator.common import unit_line
from factonio.orchestrator.verify_cards import local_target_lines, panel_card_line
from factonio.trail.gate_snapshots import gate_snapshots_dir
from factonio.trail.store import trail_db_path
from factonio.verification.panel_parts.stamps import specialist_stamp_line

WORKER_PROFILE = "factonio"
SEEDED_BY = "Seeded by tools/verify_fixture.py; never dispatched."
SKILLS = {phase: f"factonio:{phase}" for phase in (
    "define", "design", "build", "verify-code", "verify-behavior", "verify-formal", "verify-specialist")}
HEADINGS = {"define": "Define", "design": "Design", "build": "Build", "verify-code": "Code Check",
            "verify-behavior": "Behavior Check", "verify-formal": "Formal Check",
            "verify-specialist": "Specialist Review"}
# Card status -> (run status, run outcome); statuses without an attempt get no run row.
RUNS = {"running": ("running", None), "blocked": ("blocked", "blocked"), "review": ("done", "completed"),
        "done": ("done", "completed"), "archived": ("done", "completed")}
STEP_S = 60  # seconds between consecutive seeded Cards, so creation order survives every `created_at` sort


class SeedSetupError(RuntimeError):
    """A destination is not this run's own fresh store, or a seeded write did not land."""


class Owned(Protocol):
    """The run directory this process created exclusively (`verify_fixture.OwnedDir`): its path, the identity it
    had when created, and whether it is still that directory at that path."""

    path: Path
    identity: tuple[int, int]

    def intact(self) -> bool: ...


# --- destinations ------------------------------------------------------------------------------------------------

def destinations() -> dict[str, Path]:
    """Every store a seed writes, as the product resolves it in this process."""
    return {"board": store_kanban.resolve_kanban_db_path(), "Decision Trail": trail_db_path(),
            "ledger": ledger.ledger_path(), "run files": runs_root(),
            "Repository registry": repos_store_file(), "Merge Gate snapshots": gate_snapshots_dir()}


def _components(run: Path, path: Path) -> Iterator[Path]:
    """``run`` and every existing path from it down to ``path`` (spelled, never resolved)."""
    rel = path.relative_to(run)
    current = run
    yield current
    for part in rel.parts:
        current = current / part
        if not os.path.lexists(current):
            return
        yield current


def _owned(st: os.stat_result, *, leaf: bool) -> bool:
    """A directory (or, as the leaf, a single-link regular file) of this user; never a symlink."""
    if leaf and stat.S_ISREG(st.st_mode):
        return st.st_nlink == 1 and st.st_uid == os.getuid()
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()


def _contained(owned: Owned, label: str, path: Path, *, fresh: bool) -> None:
    """``path`` lies inside the run directory this process created (still that 0700 directory, by identity) by
    spelling and resolution, through non-symlinked directories this user owns; ``fresh``: it does not exist yet, else
    it is a single-link regular file (or a directory) of this user."""
    run = owned.path
    if not (path.is_absolute() and path.is_relative_to(run) and path.resolve().is_relative_to(run.resolve())):
        raise SeedSetupError(f"cannot prove the {label} is inside the disposable home")
    st = os.lstat(run)
    if not owned.intact() or (st.st_dev, st.st_ino) != owned.identity or stat.S_IMODE(st.st_mode) != 0o700:
        raise SeedSetupError("the run directory is no longer this run's private directory")
    parts = list(_components(run, path))
    for part in parts:
        if not _owned(os.lstat(part), leaf=part == path):
            raise SeedSetupError(f"cannot prove the {label} is a store of this run")
    if fresh and os.path.lexists(path):
        raise SeedSetupError(f"the {label} already exists before this run seeded it")
    if not fresh and parts[-1] != path:
        raise SeedSetupError(f"the seeded {label} is missing")


def prove_fresh(owned: Owned) -> None:
    """Before any seeded write: every destination is absent and would be created inside the run directory."""
    for label, path in destinations().items():
        _contained(owned, label, Path(path), fresh=True)


def prove_seeded(owned: Owned, plan: Plan) -> None:
    """After the seeded writes: each written store is a single-link object of the run directory."""
    written = destinations()
    if not any(ws.design_review for ws in plan.workstreams):
        written.pop("ledger")
        written.pop("run files")
    if not plan.repos:
        written.pop("Repository registry")
    if not any(pr_builds(ws) for ws in plan.workstreams):
        written.pop("Merge Gate snapshots")
    for label, path in written.items():
        _contained(owned, label, Path(path), fresh=False)


# --- Repositories ------------------------------------------------------------------------------------------------

def register_repos(repos: Iterable[Repo], owned: Owned) -> None:
    """Register each Repository offline (no clone, no forge call; its checkout an absent path in ``run``), then write
    its policy with the fixture-local registry writer."""
    from factonio.repos.registry import add_repo

    policies = {}
    for repo in repos:
        entry = add_repo(repo.full, local_path=str(owned.path / "checkouts" / repo.slug), clone=False,
                         inspect_remote=False)
        if entry["repo"]["slug"] != repo.slug:
            raise SeedSetupError("a seeded Repository registered under another identity")
        if repo.reviewers:
            policies[repo.slug] = [dict(r) for r in repo.reviewers]
    if policies:
        write_policies(owned, policies)


def write_policies(owned: Owned, policies: dict[str, list[dict[str, Any]]]) -> None:
    """Set each ``{slug: reviewers}`` policy in this run's own `repos.json` (proven fresh before registration, a
    private single-link file of ``run`` now) and atomically replace it through a new exclusive sibling."""
    path = Path(repos_store_file())
    _contained(owned, "Repository registry", path, fresh=False)
    registry = json.loads(path.read_text(encoding="utf-8"))
    for slug, reviewers in policies.items():
        registry[slug][POLICY_KEY] = reviewers
    tmp = path.with_name(f".{path.name}.seed")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(registry, fh, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


# --- Cards -------------------------------------------------------------------------------------------------------

def _policy(repo: Optional[Repo]) -> dict[str, SpecialistReviewer]:
    return {r["id"]: r for r in (repo.reviewers if repo else ())}


def _design_dir(ws: Workstream) -> Path:
    return runs_root() / safe_workstream_dirname(ws.name) / "designs" / "000000000001"


def card_body(ws: Workstream, card: Card, panel_id: Optional[str]) -> str:
    """The trusted header the product stamps on such a Card, rendered by its own stamp builders from the plan's
    validated tokens (free text never reaches it), then the seeded note below the first heading."""
    lines = f"## Factonio {HEADINGS[card.phase]} Card\n"
    if ws.design_review and ws.design_review[0] == card and ws.repo:
        lines += f"- Repository: `{ws.repo.full}`\n- Design output directory: `{_design_dir(ws)}`\n"
    elif card.repo is not None:
        lines += f"- Repository: `{card.repo}`\n"
    if card.lane is not None and card.target is not None:
        t = card.target
        lines += local_target_lines({"branch": t.branch, "base_branch": t.base_branch, "head_sha": t.head_sha}) \
            if t.branch else f"- Pull Request: `{target_ref(t, str(card.repo))}`\n- Expected HEAD SHA: `{t.head_sha}`\n"
    lines += f"- Workstream: `{ws.name}`\n{unit_line(card.unit)}"
    if card.phase == "build" and card.target is not None and card.target.stack_parent_pr is not None:
        lines += stack_sections(full_repo=str(card.repo), target_base=card.target.base_branch, default_branch="main",
                                stack_parent_pr=card.target.stack_parent_pr, publish_policy="auto")[0]
    if card.lane is not None and card.lane.vendor is not None and panel_id is not None:
        lines += panel_card_line(panel_id, {"vendor": card.lane.vendor, "label": card.lane.vendor})
    if card.lane is not None and card.lane.reviewer is not None:
        reviewer = _policy(ws.repo)[card.lane.reviewer]
        revision = ws.repo.revision if ws.repo else None
        lines += specialist_stamp_line(reviewer["id"], reviewer["role"], revision, brief_sha256(reviewer["brief"]))
    return f"{lines}\n## Seeded\n{SEEDED_BY}\n"


def run_metadata(card: Card) -> dict[str, Any]:
    """The completion metadata the product reads back: a Build's target, a check's verdict (and reviewer)."""
    t = card.target
    if card.phase == "build" and t is not None:
        where = {"pr_number": t.pr_number} if t.pr_number is not None else {"branch": t.branch}
        return {"repo": card.repo, **where, "base_branch": t.base_branch, "head_sha": t.head_sha}
    if card.verdict is None:
        return {}
    meta: dict[str, Any] = {"verdict": card.verdict, "reason": SEEDED_BY, "findings": []}
    if t is not None:
        meta["head_sha"] = t.head_sha
    if card.lane is not None and card.lane.reviewer is not None:
        meta["reviewer_id"] = card.lane.reviewer
        if card.verdict == "reject":
            meta["findings"] = [SEEDED_BY]
    return meta


def _panel_ids(ws: Workstream) -> dict[str, Optional[str]]:
    return {lane: rnd.panel_id for rnd in ws.rounds for lane in (*rnd.code, *rnd.behavior)}


def insert_cards(plan: Plan, board: Path) -> None:
    """Every Card row of ``plan`` in one transaction, in plan order and one `STEP_S` apart, with its run and links."""
    from hermes_cli.kanban_db_connect import connect_closing

    created = int(time.time()) - (plan.card_count() + 2) * STEP_S
    with connect_closing(db_path=board) as conn:
        for ws in plan.workstreams:
            panels = _panel_ids(ws)
            for card in ws.cards:
                insert_card(conn, ws, card, panels.get(card.id), created)
                created += STEP_S
        conn.commit()


def insert_card(conn: Any, ws: Workstream, card: Card, panel_id: Optional[str], created: int) -> None:
    """One Card row with its parent links and run (also the writer of `bench_scope_seed`)."""
    run = RUNS.get(card.status)
    started = created if run else None
    ended = created + STEP_S // 2 if run and run[1] is not None else None
    conn.execute(
        "INSERT INTO tasks (id, title, body, assignee, status, created_by, created_at, started_at, completed_at, "
        "workspace_kind, tenant, skills) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'scratch', ?, ?)",
        (card.id, card.title, card_body(ws, card, panel_id), WORKER_PROFILE, card.status, "verify_fixture", created,
         started, ended if card.status in ("done", "archived") else None, ws.name, json.dumps([SKILLS[card.phase]])))
    for parent in card.parents:
        conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", (parent, card.id))
    if run is not None:
        cursor = conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                              "VALUES (?, ?, ?, ?, ?, ?, ?)",
                              (card.id, WORKER_PROFILE, run[0], created, ended, run[1], json.dumps(run_metadata(card))))
        if ws.design_review and ws.design_review[0] == card:
            # Keep the assignment live until its files have been handed over.
            conn.execute("UPDATE tasks SET status='running', current_run_id=? WHERE id=?", (cursor.lastrowid, card.id))


# --- Trail -------------------------------------------------------------------------------------------------------

def _log(decision: str, ws: Workstream, **fields: Any) -> str:
    row = trail.log_decision(decision, workstream=ws.name, repo_slug=ws.repo.slug if ws.repo else None, **fields)
    if not row or not row.get("id"):
        raise SeedSetupError(f"the seeded {decision} decision of {ws.name!r} was not recorded")
    return str(row["id"])


def accept(name: str, repo: str = "", repository: str = "", *, began: bool = True) -> None:
    """The recorded start that makes ``name`` a Workstream of this board. One that never ``began`` got no Card and is not listed."""
    request = dict(repo=repo, repository=repository, board=store_kanban.board_id(None), mode="quick", title=name,
                   request="A seeded change.", skip_define=began, card_id=None)
    ledger.append(name, lambda _: [ledger.New("request.accepted", "orchestrator", request)])


def start_workstreams(plan: Plan) -> None:
    for ws in plan.workstreams:
        accept(ws.name, ws.repo.slug if ws.repo else "", ws.repo.full if ws.repo else "", began=bool(ws.cards))
        _log("start_workstream", ws, phase="build", result="spawned",
             why=f"{ws.name}: seeded by the disposable Verify fixture (tools/verify_fixture.py)")


def roster(ws: Workstream, rnd: Round) -> dict[str, Any]:
    """The `spawn_verify` ``specialists`` roster (`orchestrator.specialists.spawn_specialist_cards`)."""
    assert ws.repo is not None  # the validator admits specialist lanes only against the Workstream's repo policy
    policy, cards = _policy(ws.repo), dict(rnd.specialists)
    rows = [{"id": rid, "name": policy[rid]["name"], "role": policy[rid]["role"],
             "brief_sha256": brief_sha256(policy[rid]["brief"]), "model_selection": "inherit", "model": {},
             "card_id": cards[rid], "start_error": None} for rid in ws.repo.round_order()]
    return {"schema_version": ROSTER_SCHEMA_VERSION, "policy_revision": ws.repo.revision,
            "base_branch": rnd.target.base_branch, "reviewers": rows}


def spawn_evidence(ws: Workstream, rnd: Round) -> dict[str, Any]:
    """The round's `spawn_verify` evidence, as `orchestrator.verify.record_spawn_verify` records it (a panel in the
    historical shape: one Code and Behavior Check pair per vendor)."""
    t = rnd.target
    ev: dict[str, Any] = {
        "pr_number": t.pr_number, "target_mode": "local" if t.branch else "pr", "branch": t.branch,
        "base_branch": t.base_branch if t.branch else None, "reviewed_base_branch": t.base_branch, "head_sha": t.head_sha,
        "verify_code_task_id": rnd.code[0], "verify_behavior_task_id": rnd.behavior[0], "code_model": None,
        "behavior_model": None, "blackbox_card_id": rnd.behavior[0], "blackbox_mode": "full",
        "rigor": "high" if rnd.panel_id else "standard", "harness_present": False}
    if rnd.panel_id:
        ev.update({"panel_id": rnd.panel_id, "vendors": list(rnd.vendors), "panel_source": "verify_fixture",
                   "panel_lanes": [{"vendor": v, "label": v, "verify_code_task_id": c, "verify_behavior_task_id": b,
                                    "code_model": None, "behavior_model": None}
                                   for v, c, b in zip(rnd.vendors, rnd.code, rnd.behavior, strict=True)]})
    if rnd.specialists:
        ev["specialists"] = roster(ws, rnd)
    if rnd.unit is not None:
        ev["unit"] = rnd.unit
    return ev


def _round_why(ws: Workstream, rnd: Round) -> str:
    t = rnd.target
    why = f"Local branch {t.branch} (base {t.base_branch}) at {t.head_sha[:12]}" if t.branch \
        else f"PR #{t.pr_number} opened at {t.head_sha[:12]}"
    return why + (f"; high-rigor panel {rnd.panel_id} ({', '.join(rnd.vendors)})" if rnd.panel_id else "")


def _reviewed_build(ws: Workstream, rnd: Round, board: str) -> None:
    from factonio.ledger import builds
    from factonio.verification.panel import BuildCharge

    assert ws.repo is not None
    target = rnd.target
    index = [c.id for c in ws.cards].index(rnd.build_id) + 1
    receipt = dict(build_card_id=rnd.build_id, seq=index, created_at=index)
    repo = ws.repo

    def deliver(events: list[Any]) -> list[Any]:
        previous = builds.builds(events).get(rnd.unit, builds.UnitBuilds()).ordinary
        if any(a.card_id == rnd.build_id for a in previous):
            return []
        charge = BuildCharge("no_pass" if previous else "first_build")
        facts = dict(repo=repo.full, slug=repo.slug, base=target.base_branch, kind="build", decision_id=None,
                     seed_branch=None, mandatory=[], sources={}, reason=charge.reason, charge=charge.retries, check_ids=[])
        writes = builds.admit(events, unit=rnd.unit, board=board, facts=facts, automatic=False)
        return [*writes, ledger.New("action.settled", "system", dict(result=receipt, outcome="done"), cause=ledger.PREVIOUS)]

    ledger.append(ws.name, deliver)
    result = dict(head=target.head_sha, branch=target.branch, base=target.base_branch, change_id=target.pr_number, corrections=[])
    ledger.append(ws.name, lambda rows: builds.report(rows, rnd.build_id, result, closed=False))


def record_rounds(plan: Plan) -> list[str]:
    from factonio.verification.pause import round_lane_ids
    from factonio.verification.review_record import admit, handoff, reviews

    ids = []
    for ws in plan.workstreams:
        if not ws.rounds:
            continue
        assert ws.repo is not None
        board = store_kanban.board_id(None)
        with store_kanban.open_board_ro() as db:
            mark = store_kanban.board_mark(db)
        by_id = {card.id: card for card in ws.cards}
        for rnd in ws.rounds:
            evidence = spawn_evidence(ws, rnd)
            rid = _log("spawn_verify", ws, phase="verify", card_id=rnd.build_id, why=_round_why(ws, rnd),
                       evidence=evidence, result="spawned")
            ids.append(rid)
            target = rnd.target
            _reviewed_build(ws, rnd, board)
            data = dict(evidence, repo=ws.repo.full, slug=ws.repo.slug, parent=rnd.build_id, unit=rnd.unit, version=None, board_mark=mark,
                        round_id=rid, head=target.head_sha, base=target.base_branch, review_key="rk1_" + "0" * 64,
                        lane_vendors={"code": None, "behavior": None}, prior={"code": None, "behavior": None},
                        code_model={}, behavior_model={})
            if rnd.panel_id:
                data["panel_lanes"] = [dict(lane, code_model={}, behavior_model={}) for lane in evidence["panel_lanes"]]

            def record(events: list[Any], data: dict[str, Any] = data, board: str = board) -> list[Any]:
                writes = admit(events, data, board=board, cards=round_lane_ids(data), automatic=False)
                return [*writes, ledger.New("action.settled", "system", {"outcome": "done"}, cause=ledger.PREVIOUS)]

            ledger.append(ws.name, record)
            review = reviews(ledger.read(ws.name))[rnd.unit][-1]
            for check in (*review.checks, *review.specialists):
                card = by_id[check.card]
                if card.verdict:
                    report: dict[str, Any] = dict(run_metadata(card), coverage={"checked": [SEEDED_BY], "unchecked": []}, prior_findings=[])

                    def complete(_: list[Any], r: Any = review, c: Any = check, facts: dict[str, Any] = report) -> list[Any]:
                        return handoff(r, c, facts, closed=False)

                    ledger.append(ws.name, complete)
    return ids


def _entry_fields(entry: TrailEntry) -> dict[str, Any]:
    fields: dict[str, Any] = {"phase": entry.phase, "why": entry.why}
    for key in ("card_id", "result", "evidence"):
        if getattr(entry, key) is not None:
            fields[key] = getattr(entry, key)
    return fields


def _review_design(conn: Any, ws: Workstream, card: Card, approval: str | None) -> None:
    """Before serving, seed a real file and handoff. Only a fixed approval can be seeded, never a dispatch."""
    from factonio.ledger.questions import questions
    from factonio.orchestrator.decisions import decide
    from factonio.orchestrator.handoffs import handoff_question
    from factonio.verification.decision_host import Caller

    if not ws.repo:
        raise SeedSetupError("a Design review needs a Repository")
    directory = _design_dir(ws)
    directory.mkdir(parents=True)
    (directory / "DESIGN.md").write_text(f"# {card.title}\n", encoding="utf-8")
    from factonio.ledger.observations import assign_design
    from factonio.orchestrator.plan_design import record_design
    from factonio.verification.plan_review import DEFINE

    assign_design(ws.name, ws.repo.full, DEFINE, version=None, key=directory.name)(conn, card.id)
    run = conn.execute("SELECT current_run_id FROM tasks WHERE id=?", (card.id,)).fetchone()[0]
    record_design(card.id, run)
    conn.execute("UPDATE tasks SET status='done', current_run_id=NULL WHERE id=?", (card.id,))
    conn.commit()
    handoff_question(task_id=card.id)
    pending = list(questions(ledger.read(ws.name)).values())
    if len(pending) != 1 or pending[0].asked.data["facts"]["card_id"] != card.id:
        raise SeedSetupError("the completed Design did not ask for review")
    if approval is not None:
        asked = pending[0].asked
        decide(ws.name, asked.id, "approve_design", approval, asked.data["digest"], Caller("desktop", False, (), True))


def record_trail(plan: Plan) -> None:
    for ws in plan.workstreams:
        for entry in ws.trail:
            _log(entry.decision, ws, **_entry_fields(entry))


# --- Merge Gate evidence -----------------------------------------------------------------------------------------

def open_gate(full: str, build: Card) -> dict[str, Any]:
    """An offline, open Merge Gate result at the Build's head and base (no checks reported, nothing ready)."""
    assert build.target is not None
    return {"ok": True, "repo": full, "state": "OPEN", "head_sha": build.target.head_sha,
            "base_branch": build.target.base_branch, "head_rollup_state": None, "review_decision": None,
            "unresolved_threads": [], "mergeable": "MERGEABLE", "merge_state_status": "CLEAN",
            "ready_to_merge": False, "check_details": []}


def capture_gates(plan: Plan) -> None:
    from factonio.trail import capture_gate_snapshot

    for ws in plan.workstreams:
        for number, build in pr_builds(ws).items():
            assert ws.repo is not None  # a target needs the Workstream's repo
            url = f"https://github.com/{ws.repo.full}/pull/{number}"
            if capture_gate_snapshot(open_gate(ws.repo.full, build), repo_slug=ws.repo.slug, forge="github",
                                     change_id=number, url=url, source="change_gate") is None:
                raise SeedSetupError(f"the Merge Gate snapshot of {ws.repo.full}#{number} was not recorded")


# --- the one entry point -----------------------------------------------------------------------------------------

def materialize(plan: Plan, owned: Owned) -> None:
    """Write ``plan`` into the disposable home of the run directory ``owned`` (its `hermes/` home already in this
    process's environment): prove every destination fresh, initialize the stores, write, then prove what was written.
    Only a directory this process created can be ``owned``: no destination is ever taken from a caller."""
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio.trail.store import connect as trail_connect

    prove_fresh(owned)
    with connect_closing():
        pass
    trail_connect(create=True).close()
    register_repos(plan.repos, owned)
    start_workstreams(plan)
    insert_cards(plan, Path(store_kanban.resolve_kanban_db_path()))
    record_rounds(plan)
    record_trail(plan)
    for ws in plan.workstreams:
        if ws.design_review:
            with connect_closing() as conn:
                _review_design(conn, ws, *ws.design_review)
    capture_gates(plan)
    from factonio.orchestrator.decisions import finished
    from factonio.orchestrator.review_questions import sync
    for ws in plan.workstreams:
        if ws.rounds:
            sync(ws.name, finished)
    prove_seeded(owned, plan)
