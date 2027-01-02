"""Specialist clearance and history from delivered reviews, publication links and owner answers."""

from __future__ import annotations

import sqlite3
import subprocess
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Mapping

from .. import ledger
from ..config.config import get_repo
from ..config.config.specialists import brief_sha256, required_policy_revision, stored_policy, validate_policy
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
from ..foundation.validators import validate_branch_field, validate_full_sha, validate_pr_number, validate_unit_slug, validate_workstream_slug
from ..ledger.publications import publications, publication_rows
from ..ledger.reviews import accepted, review_acceptance_id
from ..trail.gate_snapshots import read_gate_snapshot
from ..verification.land_gate import SPECIALIST_ACTIONS, SPECIALIST_CLEAR_STATES, SPECIALIST_VERDICTS, specialist_gate
from ..verification.review_record import Round, reviews
from ..verification.rounds import (
    SubjectClaim, compared_pins, recorded_pins, required_attempts, review_applies as review_applies, review_generation, round_binding,
)
from .forge import entry_checkout, repo_forge_id
from .git_ops import verify_commit
from .roster_index import GoverningRound, RosterIndex, index_rosters, repo_spellings
from .round_scope import LandingRound, published_branches, read_landing_round, round_matches

Row = Mapping[str, Any]
_UNBOUND = object()
SIGNED_ROUNDS = "_signed_round_ids"
UNSHOWN_HISTORY = "_unshown_history"
LANDED_REASON = "the Change landed on this review; results that arrive later are shown read-only"
NOT_RECORDED_REASON = "the landing recorded no specialist review; none is inferred"
UNAVAILABLE_REASON = "the landing's recorded specialist round is missing, superseded or malformed; no other round is shown in its place"


class SpecialistStoreUnavailableError(RuntimeError):
    """The review could not be established."""


def published_links(names: Iterable[str] | None = None) -> list[dict[str, Any]]:
    return publications(names, complete=True)


def roster_index(conn: Any, *, after: int = 0, upto: int) -> RosterIndex:
    events = ledger.histories(("round.opened", "action.requested"))
    rows = [(e.data["slug"], e.type, None, e.data) for stream in events.values() for e in stream if e.type == "round.opened"]
    return index_rosters(rows).merged(index_rosters((p["repo_slug"], p["decision"], p["result"], p["evidence"])
                                                    for p in publication_rows(events.values(), complete=True)))


def _worker_state(review: Round, card: str, conn: Any) -> tuple[str, str | None]:
    """Only a controlling attempt without a handoff needs the board. Absence is not a verdict."""
    from ..foundation.store_kanban import BoardUnavailable, continues_from, open_board_ro

    try:
        with open_board_ro() if conn is _UNBOUND else nullcontext(conn) as board:
            if board is not None and continues_from(board, review.opened.data.get("board_mark")):
                row = board.execute("SELECT status FROM tasks WHERE id = ?", (card,)).fetchone()
                if row is None:
                    return "missing", None
                status = row[0]
                if status not in INACTIVE_CARD_STATUSES:  # held by a pause or waiting for an answer, it can still hand over
                    return "pending", status
                return ("malformed" if status == "done" else "crashed"), status
    except (BoardUnavailable, sqlite3.Error, OSError):
        pass
    return "pending", None


def reviewers_of(review: Round, *, board: Any = None) -> list[dict[str, Any]]:
    """Every attempt stays visible. Only the last one decides; a Card without a handoff has no verdict."""
    reports = {c.card: c.report for c in review.specialists}
    result = []
    for r in review.roster["reviewers"]:
        attempts = []
        for a in r["attempts"]:
            event = reports.get(a["card_id"])
            data = event.data if event else {}
            state = data.get("verdict") or ("pending" if a["card_id"] else "not_started")
            attempts.append(dict({k: a[k] for k in ("attempt", "card_id", "ts", "actor", "why")}, state=state,
                                 verdict=data.get("verdict"), reason=data.get("reason") if a["card_id"] else r.get("start_error"),
                                 findings=data.get("findings", [])))
        for prior in attempts[:-1]:
            if prior["state"] == "pending":
                prior["state"] = "crashed"  # replaced without a handoff; no worker is awaited
        last = attempts[-1]
        report = reports.get(str(last["card_id"]))
        status = None
        if last["state"] == "pending" and board is not None:
            last["state"], status = _worker_state(review, str(last["card_id"]), board)
        result.append(dict({k: r[k] for k in ("id", "role", "name", "brief_sha256", "model", "card_id")}, card_status=status,
                           state=last["state"], verdict=last["verdict"], findings=last["findings"], reason=last["reason"],
                           report_id=report.id if report else None, head_sha=report.data["head_sha"] if report else None,
                           controlling_attempt=last["attempt"], attempts=attempts))
    return result


def _view(review: Round, index: int) -> dict[str, Any]:
    data = review.opened.data
    return dict(id=data["round_id"], index=index, ts=review.opened.at, head_sha=data["head"], base_branch=review.roster["base_branch"],
                policy_revision=review.roster["policy_revision"], pr_number=data["pr_number"], branch=data["branch"],
                workstream=review.opened.stream, unit=data["unit"], rostered=bool(review.roster["reviewers"]), **recorded_pins(data))


def recorded_subject(entry: Row, target: Row, claim: SubjectClaim, board: Any) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    found = read_landing_round(str(entry["repo"]), target, claim, require_unique_unit=True)
    if not found.readable:
        raise SpecialistStoreUnavailableError("The review cannot be read.")
    if found.problem or found.refusal or not found.review:
        raise ValueError(found.refusal or found.problem or "this Unit has no Verify round on this target")
    return found.review.row, found.review.roster, reviewers_of(found.review, board=board)


def specialist_evidence(entry: Row, target: Row, review: Row, *, live_head: Any, target_base: Any) -> dict[str, Any] | None:
    if not review.get("countersignable") or not review.get("round") or not review.get("failing_reviewer_ids"):
        return None
    failing = set(review["failing_reviewer_ids"])
    return dict(repo=entry.get("repo"), forge=repo_forge_id(entry), change_id=target.get("pr_number", target.get("branch")),
                base_branch=target_base, head_sha=live_head, policy_revision=review["policy_revision"], round_id=review["round"]["id"],
                reviewers=[dict(id=r["id"], card_id=r["card_id"], verdict=r["state"], brief_sha256=r["brief_sha256"])
                           for r in sorted(review["reviewers"], key=lambda r: r["id"]) if r["id"] in failing],
                attempts=required_attempts(review["reviewers"]))


def _empty(reason: str, state: str = "blocked") -> dict[str, Any]:
    return dict(state=state, reason=reason, policy_revision=None, round=None, countersignable=False, failing_reviewer_ids=[],
                countersign_id=None, reviewers=[], history=[], generation=None)


def _decide(entry: Row, target: Row, rounds: list[Round], answers: Mapping[str, list[dict[str, Any]]], head: Any, base: Any,
            *, bound: Any = _UNBOUND, recorded: bool = False, board: Any = _UNBOUND) -> dict[str, Any]:
    newest = rounds[0] if rounds else None
    view = _view(newest, len(rounds)) if newest else None
    rows = {r["id"]: r for r in reviewers_of(newest, board=None if recorded else board)} if newest else {}
    policy: list[Any]
    if recorded and newest:
        policy = list(rows.values())
        revision = newest.roster["policy_revision"]
    else:
        try:
            policy = list(validate_policy(stored_policy(entry)))
        except ValueError as exc:
            return _empty(f"The specialist policy is invalid: {exc}")
        revision = required_policy_revision(policy, roster=newest.roster if newest else None)
    error = None
    if view and bound is not _UNBOUND and (revision or view["policy_revision"]) and bound != view["id"]:
        error = "The specialist round is not the Verify round the built-in checks judged. Run Verify again."
    facts = dict(evidence_error=error, policy_revision=revision, reviewers=tuple((r["id"], r["role"]) for r in policy),
                 round_=view, live_head=head, target_base=base, reviewer_states={k: v["state"] for k, v in rows.items()})
    decision = specialist_gate(**facts, countersigned=False)
    current = {r["id"]: r for r in policy}
    shown = []
    for rid, role, state in decision.reviewers:
        r = rows.get(rid, dict(model=None, card_id=None, head_sha=None, controlling_attempt=None, attempts=[]))
        if state not in SPECIALIST_VERDICTS:
            r = dict(r, verdict=None, reason=r.get("reason") if state == "not_started" else None, findings=[])
        shown.append(dict(r, id=rid, role=role, state=state, name=current[rid]["name"],
                          brief_sha256=r.get("brief_sha256") or brief_sha256(current[rid]["brief"]),
                          action=SPECIALIST_ACTIONS.get(state) if role == "required" and state != "pass" else None))
    keep = rows.keys() - {r["id"] for r in shown if r["state"] != "stale"}
    history = [dict(_view(r, len(rounds) - i), reviewers=reviewers_of(r)) for i, r in enumerate(rounds) if i or keep]
    result = dict(state=decision.state, reason=decision.reason, policy_revision=revision, round=view, reviewers=shown,
                  countersignable=decision.countersignable, failing_reviewer_ids=list(decision.failing), countersign_id=None,
                  generation=review_generation(view["id"], shown) if view else None, history=history)
    expected = specialist_evidence(entry, target, result, live_head=head, target_base=base)
    if expected and (answer := review_acceptance_id(answers.get(expected["round_id"], ()), expected)):
        signed = specialist_gate(**facts, countersigned=True)
        result.update(state=signed.state, reason=signed.reason, countersign_id=answer)
    return result


class _Records:
    """One read for all the targets on a page, including linked local-first rounds. A start that is not confirmed yet is left out:
    `read_landing_round` stops every decision that depends on it."""

    def __init__(self) -> None:
        streams = ledger.histories(("round.opened", "action.requested"))
        self.links: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for link in publication_rows(streams.values(), complete=True):
            number = link["evidence"].get("change_id")
            if isinstance(number, int):
                self.links.setdefault((link["repo_slug"], number), []).append(link)
        self.answers: dict[str, list[dict[str, Any]]] = {}
        for events in streams.values():
            for answer in accepted(events).values():
                if "reviewers" in answer["evidence"]:
                    self.answers.setdefault(answer["evidence"]["round_id"], []).append(answer)
        self.rounds = [r for events in streams.values() if any(e.type == "round.opened" for e in events)
                       for history in reviews(events, whole=False).values() for r in history]
        self.targets: dict[tuple[str, Any], list[Round]] = {}
        for review in self.rounds:
            data = review.opened.data
            key = data["pr_number"] if data["pr_number"] is not None else data["branch"]
            if isinstance(key, (int, float, str)):
                for name in {data["slug"], data["repo"].lower()}:
                    self.targets.setdefault((name, key), []).append(review)

    def matching(self, entry: Row, target: Row) -> list[Round]:
        names = set(repo_spellings(entry)) - {""}
        number = target.get("pr_number")
        links = published_branches([row for n in names for row in self.links.get((n, number), ())], number) if number else {}
        keys = {target["branch"]} if "branch" in target else {number, *links}
        candidates = {r.opened.seq: r for name in names for key in keys for r in self.targets.get((name, key), ())}
        matched = []
        for i in sorted(candidates, reverse=True):
            data = candidates[i].opened.data
            belongs = data["slug"] in names if entry.get("slug") else data["repo"].lower() == entry["repo"].lower()
            if belongs and round_matches(data, target, links):
                matched.append(candidates[i])
        return matched


def _unit(found: LandingRound, rounds: list[Round]) -> list[Round]:
    if not found.readable:
        raise ledger.LedgerUnavailable("The review cannot be read.")
    if found.refusal or found.problem:
        raise ValueError(found.refusal or found.problem)
    by_id = {r.opened.data["round_id"]: r for r in rounds}
    if len(by_id) != len(rounds) or any(i not in by_id for i in found.round_ids):
        raise ledger.LedgerUnavailable("The review changed while it was read. Try again.")
    return [by_id[i] for i in found.round_ids]


def specialist_review(repo_spec: str, target: Row, *, live_head: Any, target_base: Any, verify_round_id: Any = _UNBOUND,
                      raise_unavailable: bool = False, claim: SubjectClaim | None = None) -> dict[str, Any]:
    try:
        entry = get_repo(repo_spec) or {"repo": repo_spec, "slug": ""}
        records = _Records()
        rounds = records.matching(entry, target)
        found = read_landing_round(entry["repo"], target, claim) if claim or verify_round_id is not _UNBOUND else None
        selected = _unit(found, rounds) if found else rounds
        result = _decide(entry, target, selected, records.answers, live_head, target_base, bound=verify_round_id)
        # A question concerns one Unit. A delivery clearance covers all of them, including its recheck under the lock.
        if found and verify_round_id is not _UNBOUND and not raise_unavailable:
            others = []
            for other in found.others:
                own = _unit(other, rounds)
                review = _decide(entry, target, own, records.answers, live_head, target_base,
                                 bound=other.row["id"] if other.row else None)
                if review["state"] not in SPECIALIST_CLEAR_STATES:
                    return review
                if review_applies(review):
                    others.append(specialist_summary(review))
            if others:
                result["others"] = others
        return result
    except (ledger.LedgerUnavailable, ValueError, OSError, TypeError, KeyError) as exc:
        if raise_unavailable:
            raise SpecialistStoreUnavailableError(str(exc)) from exc
        return dict(_empty(f"Specialist review evidence is unusable: {exc}"), unreadable=not isinstance(exc, ValueError))


def _landed_rounds(saved: Row, rounds: list[Round]) -> list[Round]:
    """Pin each Unit independently, even if a later round reused the same head and reviewers."""
    from ..verification.rounds import pinned_roster

    by_id = {r.row["id"]: r for r in rounds}
    if len(by_id) != len(rounds) or not isinstance(saved, Mapping) or not isinstance(saved.get("others", []), list):
        return []
    pinned = []
    for summary in [saved, *saved.get("others", [])]:
        if not isinstance(summary, Mapping) or not isinstance(summary.get("round_id"), str):
            return []
        original = by_id.pop(summary["round_id"], None)
        if original is None:
            return []
        rows = summary.get("reviewers")
        if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("id"), str) and "card_id" in r for r in rows):
            return []
        cards = {r["id"]: r["card_id"] for r in rows}
        if len(cards) != len(rows):
            return []
        roster = pinned_roster(original.roster, cards)
        if cards != {r["id"]: r["card_id"] for r in roster["reviewers"]}:
            return []
        pinned.append(replace(original, roster=roster))
    return pinned


def _landing_index(rows: Iterable[Row]) -> dict[tuple[str, int | str], Row]:
    index: dict[tuple[str, int | str], Row] = {}
    for row in rows:
        change = row["evidence"].get("change_id")
        if row["result"] == "merged" and type(change) in (str, int):
            index.setdefault((row["repo_slug"], change), row["evidence"])
    return index


def specialist_reviews(requests: Mapping[str, Row], registry: Row, *, kanban_conn: Any,
                       governing: dict[str, GoverningRound] | None = None) -> dict[str, dict[str, Any]]:
    from ..ledger.landings import landings
    if not requests:
        return {}
    records = _Records()
    landed = _landing_index(landings(complete=True)) if any(r.get("landed") for r in requests.values()) else {}
    out: dict[str, dict[str, Any]] = {}
    for key, req in requests.items():
        entry = get_repo(req["repo"], dict(registry)) or {"repo": req["repo"], "slug": ""}
        target = req["target"]
        rounds = records.matching(entry, target)
        if req.get("landed"):
            snapshot = next((landed[k] for k in ((s, req["change_id"]) for s in repo_spellings(entry)) if k in landed), {})
            saved = snapshot.get("specialist_review")
            if not saved:
                out[key] = _empty(NOT_RECORDED_REASON, "not_recorded")
                continue
            pinned = _landed_rounds(saved, rounds)
            if not pinned:
                out[key] = _empty(UNAVAILABLE_REASON)
                # Do not substitute another review for the landing. Earlier signed rounds still
                # count in Retry history even when the landing's own pins cannot be read.
                signed = _signed(entry, target, rounds, records)
                out[key][SIGNED_ROUNDS] = signed
                out[key][UNSHOWN_HISTORY] = [dict(_view(r, len(rounds) - i), reviewers=reviewers_of(r))
                                             for i, r in enumerate(rounds) if r.row["id"] in signed]
                continue
            latest = {(r.opened.stream, r.opened.data["unit"]): r.opened.seq for r in pinned}
            rounds = [r for r in rounds if r.opened.seq < latest.get((r.opened.stream, r.opened.data["unit"]), 0)]
            rounds = [*pinned, *rounds]
            first = pinned[0]
            view = _decide(entry, target, rounds, records.answers, first.opened.data["head"], first.roster["base_branch"], recorded=True)
            view.update(state=saved["state"], policy_revision=saved["policy_revision"], reason=LANDED_REASON, countersignable=False,
                        countersign_id=snapshot.get("specialist_countersign_decision_id"))
            if len(pinned) > 1:
                view["history"] = view["history"][len(pinned) - 1:]
                view["reviewers"] = [dict(row, name=f"{row['name']} · {r.opened.data['unit'] or 'Default Unit'}")
                                     for r in pinned for row in reviewers_of(r)]
            view["reviewers"] = [dict(reviewer, action=None) for reviewer in view["reviewers"]]
        else:
            rounds = [r for r in rounds if r.opened.stream == req["builder"]] if "builder" in req else rounds
            try:
                view = _decide(entry, target, rounds, records.answers, req["live_head"], req["target_base"], board=kanban_conn)
            except ValueError as exc:
                out[key] = _empty(str(exc))
                continue
            if governing is not None and view["round"] and rounds[0].roster["reviewers"]:
                r = rounds[0]
                governing[key] = GoverningRound(entry, validate_policy(stored_policy(entry)), view["policy_revision"], req,
                                                 r.row, r.roster, round_binding(r.row, r.roster, entry["repo"]))
        if records.answers:
            view[SIGNED_ROUNDS] = _signed(entry, target, rounds, records)
        out[key] = view
    return out


def _signed(entry: Row, target: Row, rounds: list[Round], records: _Records) -> list[str]:
    return [r.row["id"] for r in rounds if r.row["id"] in records.answers and
            _decide(entry, target, [r], records.answers, r.opened.data["head"], r.roster["base_branch"], recorded=True)["countersign_id"]]


def local_tip(cwd: Path, branch: str) -> str | None:
    return verify_commit(cwd, f"refs/heads/{branch}")


def specialist_status(repo_spec: str, *, change: int | None = None, branch: str | None = None, head_sha: str | None = None,
                      base_branch: str | None = None, workstream: str | None = None, unit: str | None = None) -> dict[str, Any]:
    entry = get_repo(repo_spec)
    if entry is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio")
    if (change is None) == (branch is None):
        raise ValueError("pass exactly one of --change or --branch")
    if unit is not None and workstream is None:
        raise ValueError("--unit needs its --workstream")
    claim = None if workstream is None else SubjectClaim(validate_workstream_slug(workstream), unit=None if unit is None else validate_unit_slug(unit))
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
    return dict(ok=True, repo=entry.get("slug") or repo_spec, target=target, head_sha=head, base_branch=base,
                workstream=workstream, unit=unit, specialist_review=review,
                comparison=compared_pins(review["round"], head_sha=head, base_branch=base, policy_revision=review["policy_revision"]))


def specialist_summary(review: Row) -> dict[str, Any]:
    return dict(state=review["state"], policy_revision=review["policy_revision"], round_id=(review.get("round") or {}).get("id"),
                reviewers=[{k: r[k] for k in ("id", "role", "state", "card_id")} for r in review["reviewers"]],
                **({"others": review["others"]} if review.get("others") else {}))


def specialist_row_evidence(review: Any) -> dict[str, Any]:
    if not isinstance(review, Mapping):
        return {}
    signed = review.get("countersign_id") if review.get("state") == "countersigned" else None
    return {"specialist_review": specialist_summary(review), **({"specialist_countersign_decision_id": signed} if signed else {})}
