"""Thin shell (read-only): the one evidence reader of the required specialist review of a target.

`specialist_review` reads the current policy (registry), the target's Verify rounds, publication links and owner
``countersign_specialist`` rows (`trail.db`, one read snapshot) and the rostered Cards (`kanban.db`), then calls the
pure `verification.land_gate.specialist_gate` (again with ``countersigned`` only when an active owner countersign
covers exactly the failing set, `trail.countersign.specialist_countersign_covers`). Each Card is bound to the one
round rostering it through its trusted
header (Repository, Change or branch, base, head, Workstream); a gate also binds the review to the round its
built-in checks judged. Publication (`publish_change`), every landing path
(`publish_merge`) and `hermes factonio specialists status` call this function and nothing else decides it. Strictly
read-only: an unreadable store, an invalid policy or a malformed roster is a ``blocked`` review, never "no policy".
The `/v2` projection reads a merged target's review through `landed_review`, pinned to its landing's record.
Reserved ``rerun_specialist`` rows replace one reviewer's attempt inside its round: `RepoRounds` folds them into each
roster (`verification.rounds.effective_roster`), so every reader here sees only the controlling attempt.
"""

from __future__ import annotations

import re
import sqlite3
import subprocess
from contextlib import closing
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from ..config.config import get_repo
from ..config.config.specialists import brief_sha256, parse_roster, required_policy_revision, stored_policy, validate_policy
from ..foundation.store_kanban import chunked_in_query, load_runs_by_task, open_kanban_ro, resolve_kanban_db_path, select_list, table_columns
from ..foundation.vocabulary import DECIDING_RUNS, MECHANICAL_VERIFY_DECISION, RERUN_SPECIALIST_DECISION
from ..foundation.validators import (
    FULL_SHA_LOWER_PATTERN, validate_branch_field, validate_full_sha, validate_pr_number, validate_unit_slug,
    validate_workstream_slug,
)
from ..metrics.card_scope import load_card_parents
from ..trail.audit import ACTIVE_DV_SQL, evidence_rowids
from ..trail.countersign import (
    SPECIALIST_COUNTERSIGN_DECISION,
    build_specialist_countersign_evidence,
    covering_specialist_countersign_id,
)
from ..trail.gate_snapshots import read_gate_snapshot
from ..trail import specialist_reruns_on
from ..trail.store import (
    decode_evidence, query_trail_ro, read_trail_snapshot, resolve_db_path, row_to_dict, trail_db_exists,
)
from .forge import entry_checkout, repo_forge_id
from .roster_index import GoverningRound, RosterIndex, index_rosters, repo_spellings
from .round_scope import LandingRound, read_landing_round, round_matches as _round_matches
from .verify_stage import fork_unit_round, local_tip
from ..verification.land_gate import (
    SPECIALIST_ACTIONS,
    SPECIALIST_VERDICTS,
    SpecialistDecision,
    specialist_gate,
    specialist_reviewer_state,
)
from ..verification.panel import local_target_from_body, parse_json_dict, parse_unit_slug
from ..verification.pause import round_lane_ids
from ..verification.panel_parts.stamps import REPO_LINE_RE, card_header_block, classify_phase, parse_specialist_stamp
from ..verification.rounds import (
    UNREADABLE_RERUN, SubjectClaim, build_result_evidence, compared_pins, effective_roster, pinned_roster,
    recorded_pins, required_attempts, rerun_round_id, review_generation, round_binding, unplaced_rerun_seq,
)

Target = Mapping[str, Any]  # {"pr_number": int} or {"branch": str}
_UNBOUND: Any = object()  # `specialists status`: no built-in round to bind to
_OWN: Any = object()  # no lent connection: the reader opens (and closes) its own
_WORKSTREAM_RE = re.compile(r"^- Workstream: `([^`\n]+)`$", re.MULTILINE)
_PR_LINE_RE = re.compile(r"^- Pull Request: `([^`\n]+)#([1-9][0-9]*)`$", re.MULTILINE)
_HEAD_LINE_RE = re.compile(r"^- Expected HEAD SHA: `(" + FULL_SHA_LOWER_PATTERN + r")`$", re.MULTILINE)
_CARD_COLUMNS = ("id", "title", "status", "skills", "body")
_ROUND_SQL = ACTIVE_DV_SQL.format(decisions="?, ?, ?", where="AND d.repo_slug IN (?, ?, ?)").replace(
    "SELECT d.*", "SELECT d.*, d.rowid AS seq", 1)
_RECORDED_SQL = "SELECT d.rowid, d.evidence_json FROM decisions d WHERE d.decision IN (?, ?) AND d.repo_slug IN (?, ?, ?)"


class SpecialistStoreUnavailableError(RuntimeError):
    """The registry, `trail.db` or `kanban.db` holding a specialist review's evidence could not be read (raised by
    `specialist_review` only with ``raise_unavailable``; otherwise that review is ``blocked``)."""


def _policy(entry: Optional[Mapping[str, Any]]) -> tuple[Optional[str], list[dict[str, Any]], Optional[str]]:
    """``(error, reviewers, required revision)`` of the stored policy (an invalid one is an error, never empty)."""
    try:
        reviewers = validate_policy(stored_policy(entry))
    except ValueError as exc:
        return f"the stored specialist reviewer policy is invalid: {exc}", [], None
    return None, [dict(r) for r in reviewers], required_policy_revision(reviewers)


def _trail_rows(entry: Mapping[str, Any], conn: Any = _OWN) -> list[dict[str, Any]]:
    """Every active ``spawn_verify``, ``publish_change`` and ``countersign_specialist`` row of the Repository, newest
    first, then its ``rerun_specialist`` rows (superseded too) in append order, from one snapshot (``[]`` without a `trail.db`; read errors propagate). A lent ``conn`` (inside the
    caller's read snapshot; ``None``: no `trail.db`) serves the read and is never closed."""
    if conn is not _OWN:
        return [] if conn is None else _query_rows(conn, entry)
    path = resolve_db_path(None)
    if not trail_db_exists(path):
        return []
    with closing(query_trail_ro(path)) as own, read_trail_snapshot(own):
        return _query_rows(own, entry)


def _entry(full_repo: str) -> dict[str, Any]:
    """The registry entry of ``full_repo``; one the registry does not list has only its recorded rounds."""
    return get_repo(full_repo) or {"repo": full_repo, "slug": ""}


def verify_trail_rows(full_repo: str) -> list[dict[str, Any]]:
    """`_trail_rows` of ``full_repo`` for the store loss and deferral reads of a landing (`land_evidence`)."""
    return _trail_rows(_entry(full_repo))


def round_recorded(full_repo: str, target: Target, links: Mapping[str, list[tuple[str, str]]]) -> bool:
    """Whether any ``spawn_verify`` / ``mechanical_verify`` row of the Repository (superseded too) binds ``target``
    (`round_matches`); a row whose evidence is not a JSON object binds nothing (`evidence_rowids`)."""
    entry = _entry(full_repo)
    repo = str(entry.get("repo") or "")
    with closing(query_trail_ro(resolve_db_path(None))) as conn, read_trail_snapshot(conn):
        return bool(evidence_rowids(conn, _RECORDED_SQL, ["spawn_verify", MECHANICAL_VERIFY_DECISION,
                                                          str(entry.get("slug") or ""), repo, repo.lower()],
                                    lambda ev: ev is not None and _round_matches(ev, target, links)))


def _query_rows(conn: sqlite3.Connection, entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    try:
        cursor = conn.execute(_ROUND_SQL, ["spawn_verify", "publish_change", SPECIALIST_COUNTERSIGN_DECISION,
                                           *repo_spellings(entry)])
    except sqlite3.OperationalError as exc:
        # A `trail.db` whose schema is not created yet holds no round; any other error is unreadable.
        if str(exc) == "no such table: decisions":
            return []
        raise
    return [*({**row_to_dict(r), "seq": r["seq"]} for r in cursor), *specialist_reruns_on(conn, repo_spellings(entry))]


# Only a row that may carry a roster or a published link (`index_rosters` checks each exactly).
_INDEX_SQL = ("SELECT repo_slug, decision, result, evidence_json FROM decisions WHERE rowid > ? AND rowid <= ? AND "
              "(decision = 'spawn_verify' AND instr(evidence_json, '\"specialists\"') > 0 OR "
              "decision = 'publish_change' AND result = 'published')")


def roster_index(conn: Optional[sqlite3.Connection], *, after: int = 0, upto: int) -> RosterIndex:
    """The `RosterIndex` of every Repository's `trail.db` rows ``after < rowid <= upto``, in one read over the
    caller's lent connection inside its read snapshot (``None`` or no ``decisions`` table: empty); read errors
    propagate. ``decisions`` is append-only, so an index of the rows up to ``after`` plus this one is the whole."""
    if conn is None:
        return RosterIndex()
    try:
        rows = conn.execute(_INDEX_SQL, (after, upto)).fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc) == "no such table: decisions":
            return RosterIndex()
        raise
    return index_rosters((str(r[0] or ""), r[1], r[2], decode_evidence(r[3])) for r in rows)


def _hashable(value: Any) -> bool:
    try:
        hash(value)
    except TypeError:
        return False
    return True


def _index_by_round(index: dict[str, list[Any]], countersign: Mapping[str, Any]) -> None:
    """File ``countersign`` under its ``evidence.round_id`` in ``index``; one without a string round id is skipped."""
    ev = countersign.get("evidence")
    if isinstance(ev, Mapping) and isinstance(rid := ev.get("round_id"), str):
        index.setdefault(rid, []).append(countersign)


class RepoRounds:
    """One pass over a Repository's active rows (`_trail_rows`): its rounds by Change number and by local branch, its
    ``published`` links by Change and its owner countersign rows; each round's roster is parsed at most once. A batch
    looks every target up here, so it scans the Repository's rows once however many targets it decides."""

    repo = ""  # the Repository the rows belong to (`_repo_index`), which every rerun record names

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.countersigns: list[dict[str, Any]] = []  # `_ROUND_SQL` reads only unsuperseded rows
        self._countersigns_by_round: dict[str, list[dict[str, Any]]] = {}
        self._rounds: list[int] = []
        self._by_pr: dict[Any, list[int]] = {}
        self._by_branch: dict[str, list[int]] = {}
        self._links: dict[Any, dict[str, list[tuple[str, str]]]] = {}
        self._rosters: dict[int, Any] = {}
        self._owners: Optional[dict[str, set[str]]] = None
        self._reruns_by_round: dict[Optional[str], list[dict[str, Any]]] = {}  # append order, as `_query_rows` reads them
        for at, row in enumerate(rows):
            if row["decision"] == RERUN_SPECIALIST_DECISION:
                self._reruns_by_round.setdefault(rerun_round_id(row), []).append(row)
                continue
            ev = row["evidence"]
            pr, branch = ev.get("pr_number"), ev.get("branch")
            if row["decision"] == "spawn_verify":
                self._rounds.append(at)
                if pr is None and isinstance(branch, str):
                    self._by_branch.setdefault(branch, []).append(at)
                elif pr is not None and _hashable(pr):
                    self._by_pr.setdefault(pr, []).append(at)
            elif row["decision"] == "publish_change" and row.get("result") == "published" \
                    and isinstance(branch, str) and _hashable(ev.get("change_id")):
                self._links.setdefault(ev.get("change_id"), {}).setdefault(branch, []).append(
                    (str(ev.get("head_sha") or "").lower(), str(ev.get("base_branch") or "")))
            elif row["decision"] == SPECIALIST_COUNTERSIGN_DECISION:
                cs = {**row, "is_superseded": False}
                self.countersigns.append(cs)
                _index_by_round(self._countersigns_by_round, cs)

    def countersigns_for(self, rounds: Sequence[tuple[dict[str, Any], Any]]) -> list[dict[str, Any]]:
        """Active countersign rows whose ``evidence.round_id`` names one of ``rounds``, in repository order."""
        return [cs for row, _ in rounds for cs in self._countersigns_by_round.get(str(row["id"]), ())]

    def _roster(self, at: int) -> Any:
        if at not in self._rosters:
            self._rosters[at] = self.roster_of(self.rows[at])
        return self._rosters[at]

    def roster_of(self, row: Mapping[str, Any]) -> Optional[dict[str, Any]]:
        """``row``'s parsed roster with the attempts its recorded reruns make (`effective_roster`), ``None`` when it is
        malformed. A rerun that names no round counts against every earlier round of its Workstream, so a fresh Verify
        recovers from it."""
        roster = parse_roster(row["evidence"].get("specialists"))
        if roster is None:
            return None
        lost = unplaced_rerun_seq(self._reruns_by_round.get(None, ()), row.get("workstream")) > (row.get("seq") or 0)
        out = effective_roster(row, roster, self._reruns_by_round.get(str(row["id"]), ()), repo=self.repo)
        return {**out, "attempts_error": UNREADABLE_RERUN} if lost and roster["reviewers"] else out

    def rounds_of(self, target: Target) -> list[tuple[dict[str, Any], Any]]:
        """``[(round row, parsed roster)]`` of ``target`` (the rows `_round_matches` finds), newest first."""
        links: Mapping[str, list[tuple[str, str]]] = {}
        if "branch" in target:
            found = self._by_branch.get(target["branch"], []) if _hashable(target["branch"]) else []
        else:
            number = target["pr_number"]
            own = self._by_pr.get(number, []) if _hashable(number) else []
            links = self._links.get(number, {}) if _hashable(number) else {}
            found = sorted({*own, *(at for branch in links for at in self._by_branch.get(branch, []))})
        return [(self.rows[at], self._roster(at)) for at in found
                if _round_matches(self.rows[at]["evidence"], target, links)]

    def owners(self) -> dict[str, set[str]]:
        """Card id -> the ids of every active ``spawn_verify`` round of the Repository whose roster names it."""
        if self._owners is None:
            self._owners = round_owners([(self.rows[at], self._roster(at)) for at in self._rounds])
        return self._owners

    def rostering(self, card_id: str) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
        """``(round row, roster)`` of the one round naming ``card_id``; ``None`` when none or several do."""
        named = self.owners().get(card_id)
        return next(((self.rows[at], self._roster(at)) for at in self._rounds if {str(self.rows[at]["id"])} == named), None)


def round_owners(rounds: Iterable[tuple[Mapping[str, Any], Any]]) -> dict[str, set[str]]:
    """Card id -> the ids of the ``rounds`` (``[(round row, parsed roster)]``) whose roster or reruns name it."""
    owners: dict[str, set[str]] = {}
    for row, roster in rounds:
        for card_id in _card_ids([(row, roster)]):
            owners.setdefault(card_id, set()).add(str(row["id"]))
    return owners


def card_identity(body: Any, round_id: Optional[str]) -> Optional[dict[str, Any]]:
    """The identity a specialist Card's trusted header binds it to (``None`` when any part is missing, repeated or
    inconsistent): Repository, Workstream, ``target`` (``("change", number, None, head)`` or ``("branch", branch,
    base, head)``) and ``round_id``, the one round rostering it."""
    text = card_header_block(body)

    def one(rx: re.Pattern[str]) -> Any:
        found = rx.findall(text)
        return found[0] if len(found) == 1 else None

    repo, workstream, pr, head = one(REPO_LINE_RE), one(_WORKSTREAM_RE), one(_PR_LINE_RE), one(_HEAD_LINE_RE)
    local = local_target_from_body(body)
    if repo is None or workstream is None or (pr is None) == (local is None):
        return None
    if local is not None:
        target: tuple[Any, ...] = ("branch", local["branch"], local["base_branch"], local["head_sha"])
    elif pr[0].lower() != repo.lower() or head is None:
        return None
    else:
        target = ("change", int(pr[1]), None, head)
    return {"repo": repo.lower(), "workstream": workstream, "target": target, "round_id": round_id}


def round_identity(repo: str, row: Mapping[str, Any], roster: Mapping[str, Any]) -> dict[str, Any]:
    """The identity every Card a round rosters must carry (`card_identity`)."""
    ev = row["evidence"]
    head = str(ev.get("head_sha") or "").lower()
    pr = ev.get("pr_number")
    target = ("change", pr, None, head) if pr is not None else ("branch", ev.get("branch"), roster["base_branch"], head)
    return {"repo": repo.lower(), "workstream": row.get("workstream"), "target": target, "round_id": str(row["id"])}


def _read_cards(card_ids: list[str], owners: Mapping[str, set[str]], conn: Any = _OWN) -> dict[str, dict[str, Any]]:
    """``{card_id: {status, phase, stamp, identity, outcome, metadata}}`` of the rostered Cards still on the board
    (latest run only); read errors propagate. A lent ``conn`` (``None``: no `kanban.db`) is never closed."""
    if not card_ids or conn is None:
        return {}
    if conn is _OWN:
        own = open_kanban_ro(resolve_kanban_db_path(), strict=True)
        if own is None:
            return {}
        with closing(own):
            tasks, runs = _card_rows(own, card_ids)
    else:
        tasks, runs = _card_rows(conn, card_ids)
    return _cards_of(tasks, runs, owners)


def _cards_of(tasks: list[dict[str, Any]], runs: Mapping[str, Any], owners: Mapping[str, set[str]]
              ) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for task in tasks:
        owner = owners.get(str(task["id"])) or set()
        out[str(task["id"])] = card_facts(task, runs.get(task["id"]) or [],
                                          round_id=next(iter(owner)) if len(owner) == 1 else None)
    return out


def _card_rows(conn: sqlite3.Connection, card_ids: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    available = table_columns(conn, "tasks", strict=True)
    tasks = [dict(r) for r in chunked_in_query(
        conn, f"SELECT {select_list(_CARD_COLUMNS, available)} FROM tasks WHERE id IN ({{placeholders}})", card_ids)]
    ids = [t["id"] for t in tasks]
    parents = load_card_parents(conn, ids, strict=True) if table_columns(conn, "task_links") else None
    linked = tasks if parents is None else [{**t, "parents": parents.get(t["id"], [])} for t in tasks]
    return linked, load_runs_by_task(conn, ids)


def card_facts(task: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], *, round_id: Optional[str]) -> dict[str, Any]:
    """The facts `land_gate.specialist_reviewer_state` reads from one Card: its status, skill-decided phase, trusted
    header stamp and identity (``round_id``: the one round rostering it, ``None`` when reused or unrostered) and
    latest run's id, outcome and metadata; its ``unit`` stamp and ``parents`` (``None``: unknown) bind only a
    replacement attempt (`_attempt_state`). The title is never read."""
    last = runs[-1] if runs else {}
    return {"status": task.get("status"), "phase": classify_phase({"skills": task.get("skills")}),
            "stamp": parse_specialist_stamp(task.get("body")), "identity": card_identity(task.get("body"), round_id),
            "unit": parse_unit_slug(task.get("body")), "parents": task.get("parents"),
            "run_id": last.get("id"), "outcome": last.get("outcome"), "metadata": parse_json_dict(last.get("metadata"))}


def _round_view(row: Mapping[str, Any], roster: Mapping[str, Any], index: Optional[int] = None) -> dict[str, Any]:
    """One round of a target; ``index`` is its 1-based position among the target's rounds, oldest first."""
    ev = row["evidence"]
    return {"id": row["id"], "index": index, "ts": row.get("ts"), "head_sha": ev.get("head_sha"), "base_branch": roster["base_branch"],
            "policy_revision": roster["policy_revision"], "pr_number": ev.get("pr_number"), "branch": ev.get("branch"),
            "workstream": row.get("workstream"), "unit": ev.get("unit"), "rostered": bool(roster["reviewers"]),
            **recorded_pins(ev)}


def _attempt_state(entry: Mapping[str, Any], attempt: Mapping[str, Any], card: Optional[Mapping[str, Any]],
                   row: Mapping[str, Any], *, role: str, revision: Optional[str], identity: Mapping[str, Any]) -> str:
    """`specialist_reviewer_state` of one attempt on the round ``row``. A replacement's Card must also carry the
    round's Unit stamp and have exactly the round's Build as its parent."""
    if attempt["attempt"] > 1 and card is not None and card["identity"] is not None:
        parent, linked = row.get("card_id"), card["parents"]
        identity = {**identity, "unit": row["evidence"].get("unit"), "parents": [parent] if parent else []}
        card = {**card, "identity": {**card["identity"], "unit": card["unit"], "parents": linked}}
    return specialist_reviewer_state({**entry, "card_id": attempt["card_id"]}, card, role=role, policy_revision=revision,
                                     head_sha=row["evidence"].get("head_sha"), round_identity=identity)


def _reviewer_row(entry: Mapping[str, Any], cards: Mapping[str, Any], row: Mapping[str, Any], roster: Mapping[str, Any],
                  *, role: str, revision: Optional[str], identity: Mapping[str, Any]) -> dict[str, Any]:
    """One rostered reviewer: its controlling attempt judged for ``role`` under ``revision``, and every attempt as
    recorded (the round's own role and revision). Contradictory recorded attempts are ``malformed``: none controls."""
    def result(attempt: Mapping[str, Any], **as_: Any) -> tuple[str, Mapping[str, Any]]:
        card = cards.get(str(attempt["card_id"]))
        state = _attempt_state(entry, attempt, card, row, identity=identity, **as_)
        return state, ((card or {}).get("metadata") or {}) if state in SPECIALIST_VERDICTS else {}

    attempts = []
    for attempt in entry["attempts"]:
        state, meta = result(attempt, role=str(entry["role"]), revision=roster["policy_revision"])
        attempts.append({**{k: attempt[k] for k in ("attempt", "card_id", "ts", "actor", "why")}, "state": state,
                         **{k: meta.get(k) for k in ("verdict", "reason")}, "findings": meta.get("findings") or []})
    broken = entry["attempts_error"] is not None
    state, meta = ("malformed", {}) if broken else result(entry["attempts"][-1], role=role, revision=revision)
    return {"id": entry.get("id"), "name": entry.get("name"), "role": role, "state": state,
            "verdict": meta.get("verdict"),
            "reason": meta.get("reason"), "findings": meta.get("findings") or [], "model": entry.get("model"),
            "card_id": entry.get("card_id"), "head_sha": meta.get("head_sha"), "brief_sha256": entry.get("brief_sha256"),
            "controlling_attempt": None if broken else attempts[-1]["attempt"], "attempts": attempts}


def attempt_result(conn: sqlite3.Connection, card_id: str, run_id: Optional[int] = None) -> Optional[dict[str, Any]]:
    """``{workstream, repo_slug, evidence}`` of the ``specialist_result`` row of one ended run of a rostered Card
    (``run_id``; default: its newest) on the lent `kanban.db` ``conn``: which attempt of which round it was and how
    that run ended, judged by the gate's own rule. ``None``: no ended run, or no one round names the Card. Audit only."""
    tasks, runs = _card_rows(conn, [card_id])
    ended = [r for r in runs.get(card_id) or () if r.get("outcome") and run_id in (None, r.get("id"))]
    identity = card_identity(tasks[0].get("body"), None) if tasks else None
    if not ended or identity is None:
        return None
    entry = _entry(identity["repo"])
    found = _repo_index(entry, _trail_rows(entry)).rostering(card_id)
    if found is None:
        return None
    row, roster = found
    reviewer, attempt = next((r, a) for r in roster["reviewers"] for a in r["attempts"] if a["card_id"] == card_id)
    # The run is over even when a crash already made its Card ready again.
    card = card_facts({**tasks[0], "status": "done"}, ended[-1:], round_id=str(row["id"]))
    state = _attempt_state(reviewer, attempt, card, row, role=str(reviewer["role"]), revision=roster["policy_revision"],
                           identity=round_identity(str(entry["repo"]), row, roster))
    return {"workstream": row.get("workstream"), "repo_slug": row.get("repo_slug"), "evidence": build_result_evidence(
        round_id=str(row["id"]), reviewer_id=str(reviewer["id"]), attempt=attempt, run_id=ended[-1].get("id"),
        outcome=ended[-1].get("outcome"), state=state,
        reported=card["metadata"] if state in SPECIALIST_VERDICTS else {})}


def _history(repo: str, rounds: list[tuple[dict[str, Any], dict[str, Any], int]],
             cards: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Rounds of the target with each rostered reviewer's result as reviewed (its own identity, head, revision and
    brief digest), so a late advisory result or a Verdict of a removed reviewer stays visible under its round."""
    return [{**_round_view(row, roster, index), "reviewers": [
        _reviewer_row(r, cards, row, roster, role=str(r["role"]), revision=roster["policy_revision"],
                      identity=round_identity(repo, row, roster))
        for r in roster["reviewers"]]}
        for row, roster, index in rounds]


def round_reviewers(entry: Mapping[str, Any], rows: Iterable[Mapping[str, Any]], tasks: list[dict[str, Any]],
                    runs: Mapping[str, Any]) -> dict[str, Optional[list[dict[str, Any]]]]:
    """``{round id: its rostered reviewers as reviewed (`_history`)}`` of ``spawn_verify`` ``rows`` over already read
    Cards and runs (``None``: a malformed roster or unreadable reruns), required and advisory alike; `trail.db` read
    errors propagate."""
    index = _repo_index(entry, _trail_rows(entry))
    cards = _cards_of(tasks, runs, index.owners())
    recorded = {str(row["id"]): row for row in index.rows}
    rosters = {rid: (row, index.roster_of(recorded.get(rid, row))) for row in rows if (rid := str(row["id"]))}
    return {rid: None if roster is None or roster["attempts_error"] is not None else _history(str(entry["repo"]), [(dict(row), roster, 0)], cards)[0]["reviewers"]
            for rid, (row, roster) in rosters.items()}


Gathered = tuple[Optional[str], bool, list[tuple[dict[str, Any], Any]], dict[str, Any], list[dict[str, Any]]]
_TRAIL_UNREADABLE = "trail.db could not be read"
# Private `specialist_reviews` key (never served): the recorded rounds an active owner countersign covers.
SIGNED_ROUNDS = "_signed_round_ids"
UNSHOWN_HISTORY = "_unshown_history"  # Private `landed_review` key: earlier rounds of a malformed recorded round.
_KANBAN_UNREADABLE = "kanban.db could not be read"
_MALFORMED_ROSTER = "the newest Verify round's specialist roster is malformed"
_UNREADABLE_RERUNS = f"{UNREADABLE_RERUN}, so which attempts of the newest Verify round count is unknown; run a fresh full Verify"


def _repo_index(entry: Mapping[str, Any], rows: list[dict[str, Any]]) -> RepoRounds:
    index = RepoRounds(rows)
    index.repo = str(entry.get("repo") or "")
    return index


def _card_ids(rounds: Iterable[tuple[Mapping[str, Any], Any]]) -> list[str]:
    """The Card of every attempt of every reviewer the ``rounds`` roster."""
    return sorted({str(a["card_id"]) for _, roster in rounds if roster for r in roster["reviewers"]
                   for a in r["attempts"] if a["card_id"]})


def _roster_error(rounds: list[tuple[dict[str, Any], Any]]) -> Optional[str]:
    """Why the deciding (first) round's roster cannot be judged; earlier rounds never matter."""
    if not rounds:
        return None
    roster = rounds[0][1]
    return _MALFORMED_ROSTER if roster is None else _UNREADABLE_RERUNS if roster["attempts_error"] else None


def _gathered(index: RepoRounds, rounds: list[tuple[dict[str, Any], Any]], cards: dict[str, Any]) -> Gathered:
    return _roster_error(rounds), False, rounds, cards, index.countersigns_for(rounds)


def _gather(entry: Mapping[str, Any], target: Target) -> Gathered:
    """``(evidence error, whether a store was unreadable, [(round row, parsed roster)] newest first, rostered Cards,
    active countersign rows)``."""
    try:
        index = _repo_index(entry, _trail_rows(entry))
        rounds = index.rounds_of(target)
    except (sqlite3.Error, OSError, ValueError):
        return _TRAIL_UNREADABLE, True, [], {}, []
    try:
        cards = _read_cards(_card_ids(rounds), index.owners())
    except (sqlite3.Error, OSError):
        return _KANBAN_UNREADABLE, True, rounds, {}, []
    return _gathered(index, rounds, cards)


def _repo_policy(repo_spec: str) -> tuple[Optional[dict[str, Any]], Optional[str], list[dict[str, Any]],
                                          Optional[str]]:
    """``(entry, error, reviewers, required revision)``. An unreadable registry is an error. A Repository the readable
    registry does not list has no stored policy, so only its recorded rounds can require a review."""
    try:
        entry = _entry(repo_spec)
    except ValueError:
        return None, "the Repository registry is unreadable", [], None
    return (entry, *_policy(entry))


def _round_drift(target: Target, newest: Optional[tuple[dict[str, Any], Any]], verify_round_id: Any) -> Optional[str]:
    """Why the deciding specialist round is not the round the built-in checks judged (``verify_round_id``; ``None``:
    none, so only a local-first round a published Change links to may decide), else ``None``."""
    if newest is None:
        return None
    rid = str(newest[0]["id"])
    keyed = "branch" in target or newest[0]["evidence"].get("pr_number") is not None
    if rid == verify_round_id or verify_round_id is None and not keyed:
        return None
    return f"the newest specialist round {rid} is not the Verify round the built-in checks judged " \
           f"({verify_round_id or 'none'}); retry once the rounds settle"


def _unit_gathered(gathered: Gathered, repo: str, target: Target, claim: SubjectClaim, found: Optional[LandingRound] = None) -> Gathered:
    """``gathered`` narrowed to the rounds of the Unit a landing's ``claim`` names, its governing round first: another
    Unit's round neither clears nor blocks it, and an unknown Unit or round is an evidence error. So is a round of the
    Unit recorded after ``gathered`` was read: no older round is judged in its place."""
    found = found or read_landing_round(repo, target, claim)
    if not found.readable:
        return "trail.db or kanban.db could not be read", True, [], {}, []
    by_id = {str(row["id"]): (row, roster) for row, roster in gathered[2]}
    late = next((i for i in found.round_ids if i not in by_id), None)
    rounds = [] if late is not None else [by_id[i] for i in found.round_ids]
    error = found.refusal or found.problem or (
        f"Verify round {late} was recorded while the review was read; retry once the rounds settle" if late is not None
        else _roster_error(rounds))
    return error, False, rounds, gathered[3], gathered[4]


def _owed(entry: Optional[Mapping[str, Any]], gathered: Gathered, target_base: Any, reviewers: list[dict[str, Any]],
          revision: Optional[str], trail_conn: Any = None) -> tuple[list[dict[str, Any]], Optional[str]]:
    """The reviewers and revision the target owes: none when its deciding round is a proven fork Unit's."""
    rounds = gathered[2]
    exempt = entry is not None and bool(rounds) and fork_unit_round(entry, rounds[0][0], target_base, trail_conn)
    return ([], None) if exempt else (reviewers, revision)


def recorded_subject(entry: Mapping[str, Any], target: Target, claim: SubjectClaim, found: Optional[LandingRound] = None
                     ) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """``(row, roster, reviewers as reviewed)`` of the round that decides for the Unit ``claim`` names on ``target``,
    under the round's own policy; ``ValueError`` when it has none or it cannot be judged. ``found``: already read."""
    repo = str(entry["repo"])
    gathered = _gather(entry, target)
    error, lost, rounds, cards, _ = gathered if gathered[1] else _unit_gathered(gathered, repo, target, claim, found)
    if lost:
        raise SpecialistStoreUnavailableError(str(error))
    if error is not None or not rounds:
        raise ValueError(error or "this Unit has no Verify round on this target")
    row, roster = rounds[0]
    return row, roster, _history(repo, [(row, roster, 1)], cards)[0]["reviewers"]


def specialist_review(repo_spec: str, target: Target, *, live_head: Any, target_base: Any,
                      verify_round_id: Any = _UNBOUND, raise_unavailable: bool = False,
                      claim: Optional[SubjectClaim] = None) -> dict[str, Any]:
    """The required specialist review of ``target`` at ``live_head`` against ``target_base``: ``state``
    (`land_gate.SPECIALIST_STATES`), ``reason``, ``policy_revision``, the deciding ``round`` (the target's newest,
    never an older passing one), ``countersignable``, ``failing_reviewer_ids``, ``countersign_id``, every current
    policy reviewer's row and, in ``history``, the earlier rounds plus the deciding one while any of its recorded
    reviewers is not shown fresh in ``reviewers`` (stale or removed). A gate passes ``verify_round_id``, the
    `VerifyOutcome.round_id` its built-in checks judged: a different deciding round blocks while a review applies.
    A landing passes its ``claim`` too, so only its own Unit's rounds are read (``None``: every Unit's, for status).
    With ``raise_unavailable``, an unreadable store raises `SpecialistStoreUnavailableError` instead. Strictly
    read-only."""
    entry, error, reviewers, revision = _repo_policy(repo_spec)
    gathered: Gathered = (error, entry is None, [], {}, [])  # `_repo_policy` returns no entry only when unreadable
    if error is None and entry is not None:
        gathered = _gather(entry, target)
        if claim is not None and not gathered[1]:
            gathered = _unit_gathered(gathered, str(entry.get("repo") or repo_spec), target, claim)
    if gathered[1] and raise_unavailable:
        raise SpecialistStoreUnavailableError(f"specialist review evidence is unavailable: {gathered[0]}")
    reviewers, revision = _owed(entry, gathered, target_base, reviewers, revision)
    return _assemble(entry or {"repo": repo_spec}, target, reviewers, revision, gathered, live_head=live_head,
                     target_base=target_base, verify_round_id=verify_round_id)


def rostered_claims(repo_spec: str, target: Target) -> list[Optional[SubjectClaim]]:
    """The `specialist_review` claim of each Unit with a rostered round on ``target``, the most recently reviewed Unit
    first; ``[None]`` when no round rosters a Card or the evidence is unusable, which the review then reports."""
    entry, error, _, _ = _repo_policy(repo_spec)
    named: dict[tuple[str, str], str] = {}  # (Workstream, Unit) -> a Card its round rosters, which names that Unit
    for row, roster in _gather(entry, target)[2] if entry is not None and error is None else []:
        # A round's own lanes name its Unit; a replacement's Card is on no recorded round.
        for card_id in round_lane_ids(row["evidence"])[:1] if _card_ids([(row, roster)]) else ():
            named.setdefault((str(row.get("workstream") or ""), repr(row["evidence"].get("unit"))), card_id)
    return [SubjectClaim(card_id=card_id) for card_id in named.values()] or [None]


def specialist_reviews(requests: Mapping[str, Mapping[str, Any]], registry: Mapping[str, Any], *, trail_conn: Any,
                       kanban_conn: Any, scopes: Optional[Mapping[str, str]] = None,
                       governing: Optional[dict[str, GoverningRound]] = None) -> dict[str, dict[str, Any]]:
    """`specialist_review` (no built-in round binding) of each request ``{repo, target, live_head, target_base}``
    over an already read ``registry`` and lent `trail.db` / `kanban.db` connections inside the caller's read
    snapshots (``None``: that store is absent): one row read and index per Repository and family, and one Card read,
    however many requests, so every review of a read describes one store state. An unreadable store blocks the
    reviews it feeds; an unreadable Card only the requests of the ``scopes`` entry (a Workstream; default: one for
    all) that rosters it. A request with ``landed`` gets the read-only `landed_review` of its merged target instead;
    ``governing`` receives the `GoverningRound` of every other one that has one."""
    policies = {}
    for spec in {str(req["repo"]) for req in requests.values()}:
        entry = get_repo(spec, dict(registry)) or {"repo": spec, "slug": ""}
        policies[spec] = (entry, *_policy(entry))
    plans = {key: policies[str(req["repo"])] for key, req in requests.items()}
    landed = [plans[k][0] for k, req in requests.items() if req.get("landed")]
    rows_by_repo = _repo_trail_rows([*(p[0] for p in plans.values() if p[1] is None), *landed], trail_conn)
    entries = {_repo_key(entry): entry for entry, *_ in plans.values()}
    indexes = {key: _repo_index(entries[key], rows) for key, rows in rows_by_repo.items() if rows is not None}
    landings = {repo: None if rows is None else _landing_index(rows)
                for repo, rows in _repo_trail_rows(landed, trail_conn, read=_landing_rows).items()}
    rounds = {key: index.rounds_of(requests[key]["target"]) for key, (entry, error, _, _) in plans.items()
              if (error is None or requests[key].get("landed")) and (index := indexes.get(_repo_key(entry))) is not None}
    for key in rounds.keys() & {k for k, req in requests.items() if req.get("landed")}:  # the landing before Cards
        rounds[key] = _pinned_rounds(rounds[key], _landing(requests[key]["target"], landings[_repo_key(plans[key][0])]))
    cards = _lent_cards(kanban_conn, {key: _card_ids(r) for key, r in rounds.items()}, scopes or {})
    out: dict[str, dict[str, Any]] = {}
    for key, (entry, error, reviewers, revision) in plans.items():
        req = requests[key]
        lent = (indexes.get(_repo_key(entry)), rounds.get(key, []), *cards.get(key, _NO_CARDS))
        if req.get("landed"):  # a landed review reads neither the current policy nor the newest round's roster
            recorded = _recorded_evidence(*lent, owners=round_owners(lent[1]))
            out[key] = landed_review(entry, req["target"], recorded, landings[_repo_key(entry)])
            if recorded[0] is None and (index := lent[0]) is not None:
                if signed := signed_rounds(entry, req["target"],
                                           (*recorded[:4], index.countersigns_for(recorded[2]))):
                    out[key][SIGNED_ROUNDS] = signed
            continue
        out[key], ask = _live_review(entry, error, reviewers, revision, req, lent, trail_conn)
        if governing is not None and ask is not None:
            governing[key] = ask
    return out


def _live_review(entry: dict[str, Any], error: Optional[str], reviewers: list[dict[str, Any]], revision: Optional[str],
                 req: Mapping[str, Any], lent: tuple[Any, ...], trail_conn: Any) -> tuple[dict[str, Any], Optional[GoverningRound]]:
    """One unlanded request's review with its private keys, and its `GoverningRound` when a readable round has a reviewer."""
    gathered: Gathered = _request_gathered(*lent) if error is None else (error, False, [], {}, [])
    reviewers, revision = _owed(entry, gathered, req["target_base"], reviewers, revision, trail_conn)
    review = _assemble(entry, req["target"], reviewers, revision, gathered, live_head=req["live_head"],
                       target_base=req["target_base"])
    if deciding := _deciding_runs(review, gathered[3]):
        review[DECIDING_RUNS] = deciding
    if signed := signed_rounds(entry, req["target"], gathered):
        review[SIGNED_ROUNDS] = signed
    if gathered[0] is not None or not gathered[2] or not gathered[2][0][1]["reviewers"]:
        return review, None
    row, roster = gathered[2][0]
    return review, GoverningRound(entry, reviewers, revision, req, row, roster, round_binding(row, roster, str(entry["repo"])))


def _deciding_runs(review: Mapping[str, Any], cards: Mapping[str, Any]) -> dict[str, Any]:
    """``{reviewer id: run id}`` of ``review``'s failing reviewers, read from the Cards that decided it (whichever
    Workstream they belong to); a reviewer whose run is unknown is left out."""
    failing = set(review["failing_reviewer_ids"])
    runs = {r["id"]: (cards.get(str(r["card_id"])) or {}).get("run_id") for r in review["reviewers"] if r["id"] in failing}
    return {rid: run for rid, run in runs.items() if run is not None}


def _repo_key(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    """The rows a Repository's read selects: one key per registered Repository, while two unregistered spellings that
    read different rows never share them."""
    return repo_spellings(entry)


def _repo_trail_rows(entries: Sequence[Mapping[str, Any]], trail_conn: Any,
                     read: Optional[Callable[..., list[dict[str, Any]]]] = None,
                     ) -> dict[tuple[str, str, str], Optional[list[dict[str, Any]]]]:
    """One ``read`` (default `_trail_rows`) per Repository of ``entries`` (``None``: that read failed)."""
    rows_by_repo: dict[tuple[str, str, str], Optional[list[dict[str, Any]]]] = {}
    for entry in entries:
        if _repo_key(entry) not in rows_by_repo:
            try:
                rows_by_repo[_repo_key(entry)] = (read or _trail_rows)(entry, trail_conn)
            except (sqlite3.Error, OSError, ValueError):
                rows_by_repo[_repo_key(entry)] = None
    return rows_by_repo


_LANDED_SQL = ACTIVE_DV_SQL.format(decisions="?", where="AND d.result = 'merged' AND d.repo_slug IN (?, ?, ?)")
LANDED_REASON = "the Change landed on this review; results that arrive later are shown read-only"
NOT_RECORDED_REASON = "the landing recorded no specialist review; none is inferred"
UNAVAILABLE_REASON = ("the landing's recorded specialist round is missing, superseded or malformed; no other round is "
                      "shown in its place")


def _landing_rows(entry: Mapping[str, Any], conn: Optional[sqlite3.Connection]) -> list[dict[str, Any]]:
    """Every active merged ``land_change`` row of the Repository on the lent ``conn``, newest first."""
    if conn is None:
        return []
    try:
        cursor = conn.execute(_LANDED_SQL, ["land_change", *repo_spellings(entry)])
    except sqlite3.OperationalError as exc:
        if str(exc) == "no such table: decisions":
            return []
        raise
    return [row_to_dict(r) for r in cursor]


def _landed_round(rounds: list[tuple[dict[str, Any], Any]], recorded: Mapping[str, Any]) -> Optional[int]:
    """Position (newest first) of the round, rostered or malformed, the landing's ``recorded`` review names."""
    return next((i for i, (row, _) in enumerate(rounds) if str(row["id"]) == recorded.get("round_id")), None)


Landings = dict[tuple[type, Any], Mapping[str, Any]]  # (type, change_id) -> its newest merged row's evidence


def _landing_index(rows: Iterable[Mapping[str, Any]]) -> Landings:
    """`_landing_rows` (newest first) by exact Change: a number never equals a boolean, a float or a branch."""
    out: Landings = {}
    for ev in (row["evidence"] for row in rows):
        if isinstance(cid := ev.get("change_id"), (int, str)):
            out.setdefault((type(cid), cid), ev)
    return out


def _landing(target: Target, landings: Optional[Landings]) -> Mapping[str, Any]:
    """The evidence of ``target``'s newest merged ``land_change`` row among ``landings`` (``{}``: none)."""
    key = target.get("pr_number", target.get("branch"))
    return (landings or {}).get((type(key), key), {})


def _pinned_rounds(rounds: list[tuple[dict[str, Any], Any]], landing: Mapping[str, Any]
                   ) -> list[tuple[dict[str, Any], Any]]:
    """The rounds a ``landing`` may read, newest first: its recorded round (even malformed: its earlier rounds keep
    their retry history) and the target's earlier rounds; none when it recorded no review or that round is missing or superseded."""
    recorded = landing.get("specialist_review")
    at = _landed_round(rounds, recorded) if isinstance(recorded, Mapping) else None
    if at is None or not isinstance(recorded, Mapping):
        return []
    row, roster = rounds[at]
    listed = recorded.get("reviewers")
    cards = {r.get("id"): r.get("card_id") for r in listed if isinstance(r, Mapping)} if isinstance(listed, list) else {}
    return [(row, None if roster is None else pinned_roster(roster, cards)), *rounds[at + 1:]]


def landed_review(entry: Mapping[str, Any], target: Target, gathered: Gathered,
                  landings: Optional[Landings]) -> dict[str, Any]:
    """The read-only review of a merged ``target`` from its newest merged ``land_change`` row among ``landings``
    (``None``: unreadable): the round, revision, state and countersign that row recorded, that round's reviewers as
    reviewed (a result arriving after landing included; its Cards bound only by the rounds `_pinned_rounds` keeps)
    and the earlier rounds in ``history``. A landing that recorded no review is ``not_recorded``: no round is inferred
    from its head, the current policy or a later round. A recorded round that is missing, superseded or malformed is
    ``blocked``, never replaced by another round (a malformed one's earlier rounds go only to the unserved
    `UNSHOWN_HISTORY`, for retry history). Never a live head; never countersignable."""
    error, _, rounds, cards, _ = gathered
    error = error or (_TRAIL_UNREADABLE if landings is None else None)
    review: dict[str, Any] = {"state": "not_applicable", "reason": "no specialist reviewer is required",
                              "policy_revision": None, "round": None, "countersignable": False,
                              "failing_reviewer_ids": [], "countersign_id": None, "reviewers": [], "history": []}
    if error is not None:
        return {**review, "state": "blocked", "reason": f"specialist review evidence is unusable: {error}"}
    landing = _landing(target, landings)
    recorded = landing.get("specialist_review")
    if not isinstance(recorded, Mapping):
        return {**review, "state": "not_recorded", "reason": NOT_RECORDED_REASON}
    at, repo = _landed_round(rounds, recorded), str(entry.get("repo") or "")
    indexed = [(row, roster, len(rounds) - i) for i, (row, roster) in enumerate(rounds)]
    history = [] if at is None else _history(repo, [r for r in indexed[at + 1:] if r[1] is not None], cards)
    if at is None or rounds[at][1] is None:  # none shown in its place; retry history still marks the earlier rounds
        return {**review, "state": "blocked", "reason": UNAVAILABLE_REASON, UNSHOWN_HISTORY: history}
    state = recorded.get("state")
    review.update(state=state if isinstance(state, str) else "blocked", reason=LANDED_REASON,
                  policy_revision=recorded.get("policy_revision"),
                  countersign_id=landing.get("specialist_countersign_decision_id"))
    row, roster, index = indexed[at]
    shown, decision = _recorded_decision(repo, indexed[at], cards)
    return {**review, "round": _round_view(row, roster, index), "failing_reviewer_ids": list(decision.failing),
            "reviewers": [{**r, "action": None} for r in shown["reviewers"]], "history": history}


def _recorded_decision(repo: str, indexed: tuple[dict[str, Any], dict[str, Any], int], cards: Mapping[str, Any]
                       ) -> tuple[dict[str, Any], SpecialistDecision]:
    """One recorded round's reviewers as reviewed (`_history`) and the gate's decision over its own roster, revision,
    head and base (never the current policy)."""
    shown = _history(repo, [indexed], cards)[0]
    return shown, specialist_gate(
        evidence_error=None, policy_revision=shown["policy_revision"],
        reviewers=tuple((r["id"], r["role"]) for r in shown["reviewers"]), round_=shown,
        live_head=shown["head_sha"], target_base=shown["base_branch"],
        reviewer_states={r["id"]: r["state"] for r in shown["reviewers"]}, countersigned=False)


def signed_rounds(entry: Mapping[str, Any], target: Target, gathered: Gathered) -> list[str]:
    """Ids of the target's recorded rounds whose own failing required set an active owner countersign covers at that
    round's head and base (`countersign_expectation` of `_recorded_decision`; a revoked countersign is inactive)."""
    error, _, rounds, cards, countersigns = gathered
    if error not in (None, _MALFORMED_ROSTER, _UNREADABLE_RERUNS) or not countersigns:
        return []
    by_round: dict[str, list[Mapping[str, Any]]] = {}
    for cs in countersigns:
        _index_by_round(by_round, cs)
    repo, out = str(entry.get("repo") or ""), []
    for i, (row, roster) in enumerate(rounds):
        bucket = by_round.get(rid := str(row["id"]))
        if roster is None or roster["attempts_error"] is not None or not bucket:
            continue
        shown, decision = _recorded_decision(repo, (row, roster, len(rounds) - i), cards)
        recorded = {"countersignable": decision.countersignable, "round": shown, "reviewers": shown["reviewers"],
                    "failing_reviewer_ids": list(decision.failing), "policy_revision": shown["policy_revision"]}
        expected = countersign_expectation(entry, target, recorded, live_head=shown["head_sha"],
                                           target_base=shown["base_branch"])
        if expected is not None and covering_specialist_countersign_id(bucket, expected) is not None:
            out.append(rid)
    return out


CardRead = tuple[Mapping[str, dict[str, Any]], Mapping[str, Any], Optional[str]]  # Cards by id, their runs, read error
_NO_CARDS: CardRead = ({}, {}, None)


def _lent_cards(kanban_conn: Any, wanted: Mapping[str, list[str]], scopes: Mapping[str, str]) -> dict[str, CardRead]:
    """Each request's `CardRead` of the lent `kanban.db`, given the Card ids it ``wanted``: one read of them all. Only
    when that fails is it repeated per ``scopes`` value, so the error stays with the scope whose own Cards fail."""
    everything = _card_read(kanban_conn, wanted.values())
    groups: dict[Optional[str], list[str]] = {}
    for key in wanted:
        groups.setdefault(scopes.get(key), []).append(key)
    if everything[2] is None or len(groups) == 1:
        return dict.fromkeys(wanted, everything)
    out: dict[str, CardRead] = {}
    for keys in groups.values():
        out.update(dict.fromkeys(keys, _card_read(kanban_conn, [wanted[k] for k in keys])))
    return out


def _card_read(kanban_conn: Any, wanted: Iterable[list[str]]) -> CardRead:
    """The ``wanted`` Cards in one read (none when nothing is wanted or `kanban.db` is absent)."""
    ids = sorted({i for some in wanted for i in some})
    if not ids or kanban_conn is None:
        return _NO_CARDS
    try:
        tasks, runs = _card_rows(kanban_conn, ids)
    except (sqlite3.Error, OSError):
        return {}, {}, _KANBAN_UNREADABLE
    return {str(t["id"]): t for t in tasks}, runs, None


def _recorded_evidence(index: Optional[RepoRounds], rounds: list[tuple[dict[str, Any], Any]],
                       tasks: Mapping[str, dict[str, Any]], runs: Mapping[str, Any], cards_error: Optional[str],
                       *, owners: Optional[Mapping[str, set[str]]] = None) -> Gathered:
    """A request's evidence from its Repository's `RepoRounds` (``None``: unreadable) and the Card read (``tasks``
    by id; its error blocks only a request whose rounds roster Cards, as `_gather` reads Cards only then): every
    round as recorded, with no check of the newest one's roster and no countersign rows. ``owners`` binds Cards to
    rounds (default: every round of the Repository, `RepoRounds.owners`)."""
    if index is None:
        return (_TRAIL_UNREADABLE, True, [], {}, [])
    ids = _card_ids(rounds)
    if cards_error and ids:
        return (cards_error, True, rounds, {}, [])
    return None, False, rounds, _cards_of([tasks[i] for i in ids if i in tasks], runs,
                                          index.owners() if owners is None else owners), []


def _request_gathered(index: Optional[RepoRounds], rounds: list[tuple[dict[str, Any], Any]],
                      tasks: Mapping[str, dict[str, Any]], runs: Mapping[str, Any], cards_error: Optional[str]
                      ) -> Gathered:
    """One valid-policy live request's `_recorded_evidence` checked like `_gather`."""
    recorded = _recorded_evidence(index, rounds, tasks, runs, cards_error)
    return recorded if recorded[0] is not None or index is None else _gathered(index, rounds, recorded[3])


def _assemble(entry: Mapping[str, Any], target: Target, reviewers: list[dict[str, Any]], revision: Optional[str],
              gathered: Gathered, *, live_head: Any, target_base: Any, verify_round_id: Any = _UNBOUND
              ) -> dict[str, Any]:
    """The review object of the gathered evidence (pure; `specialist_review`)."""
    error, _, rounds, cards, countersigns = gathered
    repo = str(entry.get("repo") or "")
    newest = rounds[0] if rounds and rounds[0][1] is not None else None
    if error is None and verify_round_id is not _UNBOUND and (
            revision is not None or newest is not None and newest[1]["policy_revision"] is not None):
        error = _round_drift(target, newest, verify_round_id)
    roster = {r["id"]: r for r in newest[1]["reviewers"]} if newest else {}
    identity = round_identity(repo, *newest) if newest else {}
    rows = {r["id"]: _reviewer_row(roster[r["id"]], cards, *newest, role=r["role"], revision=revision, identity=identity)
            for r in reviewers if newest and r["id"] in roster}
    newest_view = _round_view(newest[0], newest[1], len(rounds)) if newest else None
    facts = {"evidence_error": error, "policy_revision": revision,
             "reviewers": tuple((r["id"], r["role"]) for r in reviewers),
             "round_": newest_view, "live_head": live_head, "target_base": target_base,
             "reviewer_states": {rid: row["state"] for rid, row in rows.items()}}
    decision = specialist_gate(**facts, countersigned=False)
    by_id = {r["id"]: r for r in reviewers}
    out_rows = []
    for rid, role, state in decision.reviewers:
        row = rows.get(rid) or {"verdict": None, "reason": None, "findings": [], "model": None, "card_id": None,
                                "head_sha": None, "controlling_attempt": None, "attempts": []}
        shown = state in SPECIALIST_VERDICTS  # a shown verdict keeps the brief digest it reviewed
        if not shown:
            row = {**row, "verdict": None, "reason": None, "findings": []}
        out_rows.append({**row, "id": rid, "name": by_id[rid]["name"], "role": role, "state": state,
                         "brief_sha256": row["brief_sha256"] if shown else brief_sha256(by_id[rid]["brief"]),
                         "action": SPECIALIST_ACTIONS.get(state) if role == "required" and state != "pass" else None})
    fresh = {r["id"] for r in out_rows if r["state"] != "stale"}
    keep_newest = newest is not None and any(r["id"] not in fresh for r in newest[1]["reviewers"])
    indexed = [(r, ro, len(rounds) - i) for i, (r, ro) in enumerate(rounds)]
    review = {"state": decision.state, "reason": decision.reason, "policy_revision": revision,
              "round": newest_view, "countersignable": decision.countersignable,
              "failing_reviewer_ids": list(decision.failing), "countersign_id": None, "reviewers": out_rows,
              "generation": review_generation(newest[0]["id"], out_rows) if newest else None,
              "history": _history(repo, [(r, ro, i) for r, ro, i in indexed[0 if keep_newest else 1:]
                                         if ro is not None], cards)}
    expected = countersign_expectation(entry, target, review, live_head=live_head, target_base=target_base)
    covering = covering_specialist_countersign_id(countersigns, expected) if expected is not None else None
    if covering is not None and error is None:  # a countersign never clears or signs a review with an evidence error
        signed = specialist_gate(**facts, countersigned=True)
        review.update(state=signed.state, reason=signed.reason, countersign_id=covering)
    return review


def countersign_expectation(entry: Mapping[str, Any], target: Target, review: Mapping[str, Any], *, live_head: Any,
                            target_base: Any) -> Optional[dict[str, Any]]:
    """The ``countersign_specialist`` evidence that covers ``review``'s failing set for ``target`` at ``live_head``
    against ``target_base`` (`trail.countersign.build_specialist_countersign_evidence`): ``None`` unless the review is
    countersignable and every fact is valid. Once a required reviewer was replaced it names every required attempt, so
    no signature outlives a later replacement. A branch target stays a branch (``str``), so its countersign never
    covers the Change opened from it."""
    round_ = review.get("round")
    if not review.get("countersignable") or not round_ or not review.get("failing_reviewer_ids"):
        return None
    failing = set(review["failing_reviewer_ids"])
    try:
        return build_specialist_countersign_evidence(
            repo=entry.get("repo"), forge=repo_forge_id(entry),
            change_id=target["pr_number"] if "pr_number" in target else target["branch"], base_branch=target_base,
            head_sha=live_head, policy_revision=review.get("policy_revision"), round_id=round_.get("id"),
            reviewers=[{"id": r["id"], "card_id": r["card_id"], "verdict": r["state"],
                        "brief_sha256": r["brief_sha256"]} for r in review["reviewers"] if r["id"] in failing],
            attempts=required_attempts(review["reviewers"]))
    except (ValueError, TypeError, KeyError):
        return None


def specialist_status(repo_spec: str, *, change: Optional[int] = None, branch: Optional[str] = None,
                      head_sha: Optional[str] = None, base_branch: Optional[str] = None,
                      workstream: Optional[str] = None, unit: Optional[str] = None) -> dict[str, Any]:
    """`specialist_review` for ``specialists status`` (read-only, no network): the head and base default to the local
    branch tip and the registered default branch, or to the Change's last recorded Merge Gate snapshot; an unknown
    head or base blocks a required review as ``stale``. ``workstream`` (with its stamped ``unit``) reads only that
    Unit's rounds, its governing one first in append order; without it every Unit's on the target, as before.
    ``comparison`` sets what the deciding round recorded against what this read knows now. ``ValueError`` for an
    unregistered Repository, a bad target or a scope that names no one reviewed Unit."""
    entry = get_repo(repo_spec)
    if entry is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio")
    if (change is None) == (branch is None):
        raise ValueError("pass exactly one of --change or --branch")
    if unit is not None and workstream is None:
        raise ValueError("--unit needs its --workstream")
    claim = None if workstream is None else SubjectClaim(
        validate_workstream_slug(workstream), unit=None if unit is None else validate_unit_slug(unit))
    head = validate_full_sha(head_sha, "head_sha") if head_sha is not None else None
    base = validate_branch_field(base_branch, "base_branch") if base_branch is not None else None
    if branch is not None:
        clean = validate_branch_field(branch, "branch")
        base = base or str(entry.get("default_branch") or "main")
        if clean == base:
            raise ValueError(f"--branch {clean!r} must differ from the base branch {base!r}")
        checkout = entry_checkout(entry)
        if head is None and checkout is not None:
            try:
                head = local_tip(checkout, clean)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError(f"could not read refs/heads/{clean}: {type(exc).__name__}") from None
        target: dict[str, Any] = {"branch": clean}
    else:
        snapshot = read_gate_snapshot(entry.get("slug"), validate_pr_number(change)) or {}
        head, base = head or snapshot.get("head_sha"), base or snapshot.get("base_branch")
        target = {"pr_number": validate_pr_number(change)}
    full_repo = str(entry.get("repo") or repo_spec)
    if claim is not None and (refusal := read_landing_round(full_repo, target, claim).refusal) is not None:
        raise ValueError(f"{refusal}; name one reviewed Unit with --workstream and --unit")
    review = specialist_review(full_repo, target, live_head=head, target_base=base, claim=claim)
    return {"ok": True, "repo": str(entry.get("slug") or repo_spec), "target": target, "head_sha": head,
            "base_branch": base, "workstream": workstream, "unit": unit, "specialist_review": review,
            "comparison": compared_pins(review["round"], head_sha=head, base_branch=base,
                                        policy_revision=review["policy_revision"])}


def review_applies(review: Optional[Mapping[str, Any]]) -> bool:
    """Whether a gate result and its trail row carry ``review``: not with no policy and no roster (an advisory-only
    roster still counts), so both gates stay exactly as before for a Repository without specialist reviewers."""
    round_ = review.get("round") if review is not None else None
    return review is not None and (review["state"] != "not_applicable" or bool(review["reviewers"])
                                   or round_ is not None and (round_["policy_revision"] is not None
                                                              or bool(round_["rostered"])))


def specialist_row_evidence(review: Any) -> dict[str, Any]:
    """The ``specialist_review`` (and, when an owner countersign decided it, ``specialist_countersign_decision_id``)
    keys a ``publish_change`` / ``land_change`` row records for ``review`` (``{}`` without one)."""
    if not isinstance(review, Mapping):
        return {}
    signed = review.get("countersign_id") if review.get("state") == "countersigned" else None
    return {"specialist_review": specialist_summary(review),
            **({"specialist_countersign_decision_id": signed} if signed else {})}


def specialist_summary(review: Mapping[str, Any]) -> dict[str, Any]:
    """The trail-row evidence of a review: its state, revision, round id and each reviewer's state and Card id."""
    return {"state": review["state"], "policy_revision": review["policy_revision"],
            "round_id": (review.get("round") or {}).get("id"),
            "reviewers": [{"id": r["id"], "role": r["role"], "state": r["state"], "card_id": r["card_id"]}
                          for r in review["reviewers"]]}
