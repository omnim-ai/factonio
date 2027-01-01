"""The owner's two offline decisions. Show exactly what a second read must still find."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from typing import Any, Iterator

from .. import ledger
from ..config import config
from ..config.config import specialists
from ..foundation import store_kanban as board
from ..harness import approval
from ..ledger import landings, store as cutoff
from ..ledger.cutoff import cards_mark
from ..verification.plan_review import PlanRefused
from ..repos.plan_policy import plan_policy
from ..config.config.settings import private_digest


def _repository(slug: str, repo: dict[str, Any]) -> dict[str, Any]:
    policy = specialists.stored_policy(repo)
    reviewers = [specialists.validate_reviewer(item, i) for i, item in enumerate(policy)]
    return dict(slug=slug, repo=repo["repo"], **plan_policy(slug),
                merge_policy=config.resolve_merge_policy(repo=repo), publish_policy=config.resolve_publish_policy(repo=repo),
                overlap_rebase_policy=config.resolve_overlap_rebase_policy(repo=repo),
                max_retries=config.resolve_repo_max_retries(repo), gate_verify_on_ci=config.resolve_gate_verify_on_ci(repo=repo),
                reviewers=[{"id": r["id"], "role": r["role"]} for r in reviewers], policy_digest=specialists.policy_digest(policy),
                **{k: repo[k] for k in ("merge_method", "ci_contract", "default_branch", "rigor") if k in repo})


def _facts(action: str, state: cutoff.Cutoff) -> dict[str, Any]:
    histories, first = state.histories, state.first
    events = [e for rows in histories.values() for e in rows]
    if action == "switch-back":
        assert first
        if landings.landing_rows(histories.values(), complete=True):
            raise ledger.LedgerUnavailable("A change has landed. Keep this ledger and fix forward.")
        if any(end is None or end.data["outcome"] == "unknown" for rows in histories.values()
               for _, end in ledger.attempts(rows, "land")):
            raise ledger.LedgerUnavailable("A change may have landed. Confirm its outcome first.")
        return {"kind": "switch_back", "era": first.id, "last": max(events, key=lambda e: e.seq).id, "count": len(events)}

    if first and len(events) != 1:
        raise ledger.LedgerUnavailable("Already switched, and work is on record since. An old trail.db is in its place again: move that "
                                       "file away to go on.")
    busy = state.active()
    busy.extend(f"Action {e.id}" for rows in histories.values() for e in ledger.outstanding(rows))
    if busy:
        raise ledger.LedgerUnavailable("Finish or archive this work before switching:\n" + "\n".join(busy))
    registry = config.list_repos()
    commands = {key: grants for key, rows in histories.items() if key.startswith("repo:")
                and key[5:] in registry and (grants := approval.grants_from(rows))}
    data = dict(kind="new_era", repositories=[_repository(slug, entry) for slug, entry in sorted(registry.items())],
                commands=first.data["commands"] if first else commands,
                boards={key: cards_mark(conn) for key, conn in state.boards.items()}, registry=private_digest(registry))
    return data


@contextmanager
def _locked(action: str) -> Iterator[tuple[cutoff.Cutoff, dict[str, Any]]]:
    ledger.check_location(approval.require_outside_git)
    try:
        with config.kanban_spawn_lock(board.resolve_kanban_db_path()), config.repos_store_lock(), cutoff.locked(action) as state:
            facts = _facts(action, state)
            proposed = dict(facts, option=action, note="", digest="")
            if json.loads(ledger.events.encode("decision.made", "owner", proposed, None)) != proposed:
                raise ledger.LedgerUnavailable("The terms cannot be shown safely. Check the repository settings and approvals.")
            yield state, facts
    except PermissionError:
        raise
    except (ValueError, KeyError, TypeError, OSError, PlanRefused) as exc:
        raise ledger.LedgerUnavailable("Cannot verify the switch inputs. Check the registry, board and backups.") from exc


def preview(action: str) -> dict[str, Any]:
    with _locked(action) as (_, facts):
        return facts


@contextmanager
def checked(action: str, shown: dict[str, Any]) -> Iterator[cutoff.Cutoff]:
    with _locked(action) as (state, facts):
        if shown != facts:
            raise ledger.LedgerUnavailable("The facts changed. Review the switch again.")
        yield state


def describe(data: dict[str, Any]) -> str:
    if data["kind"] == "switch_back":
        return (f"Restore the writable Trail and keep the {data['count']} events separately? This stops this version. "
                "Stop workers first. Cards and Git are not rewound. Cancel to stay on the ledger.")
    lines = ["Start with an empty history? The old Trail blocks work until you switch.",
             "Stop workers first. Confirm to test the backup, archive the Trail and keep these settings; cancel to wait.",
             "Repositories and policies:"]
    for repo in data["repositories"]:
        lines.append(json.dumps({k: v for k, v in repo.items() if k != "policy_digest"}, sort_keys=True))
    lines.append("Approved Harness commands:" if data["commands"] else "No approved Harness commands.")
    for key, grants in data["commands"].items():
        lines.extend(f"{key[5:]}: {json.dumps(g['commands'], sort_keys=True)}" for g in grants)
    return re.sub(r"\b[0-9a-f]{40,64}\b", lambda m: m[0][:12], "\n".join(lines))
