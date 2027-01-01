"""`hermes factonio specialists`: a Repository's specialist reviewer policy (`list`, owner-only `set` / `remove`) and
a target's review (`status`)."""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path
from typing import Any

from ..config.config import get_repo, in_worker_context, list_repos, resolve_phase_model
from ..config.config.specialists import (
    ROLES, remove_reviewer, specialist_policy_view, stored_policy, upsert_reviewer,
)
from ..foundation.vocabulary import REASONING_EFFORT_LEVELS, RERUN_OWNER_ONLY_ERROR, StateUnknown
from .agent_tools_common import limit_refusal
from .commands_common import emit_error_and_exit, emit_json, exit_unless

SPECIALISTS_ACTIONS: tuple[str, ...] = ("list", "status", "set", "remove", "rerun")
_WRITE_ACTIONS = ("set", "remove")
_RERUN_FLAGS = ("round_id", "expected_attempt", "why", "idempotency_key")
_FIELD_FLAGS = ("name", "role", "brief", "brief_file", "model", "provider", "reasoning_effort", "inherit_model")


def build_specialists_parser(p: Any) -> Any:
    p.add_argument("action", choices=SPECIALISTS_ACTIONS,
                   help="list: show the stored policy; status: show one target's required specialist review "
                        "(both read-only); set / remove: add, edit or remove one reviewer (owner-only, --confirm); "
                        "rerun: replace one reviewer's attempt of the deciding Verify round for one Retry of the Unit "
                        "(owner-only, --confirm).")
    p.add_argument("repo", help="Registered Repository (slug or owner/name).")
    p.add_argument("reviewer", nargs="?", default=None,
                   help="set / remove / rerun: the reviewer id (^[a-z][a-z0-9-]{0,39}$; never changes after creation).")
    p.add_argument("--name", default=None, help="set: display name (one line, 1 to 80 characters).")
    p.add_argument("--role", choices=ROLES, default=None,
                   help="set: required (gates publication and landing) or advisory (shown, never waited for).")
    brief = p.add_mutually_exclusive_group()
    brief.add_argument("--brief", default=None, help="set: the reviewer's brief (1 to 8000 characters).")
    brief.add_argument("--brief-file", default=None, help="set: read the brief from this UTF-8 file.")
    model = p.add_mutually_exclusive_group()
    model.add_argument("--model", default=None, help="set: run this reviewer on a chosen model.")
    model.add_argument("--inherit-model", action="store_true",
                       help="set: run this reviewer on the Repository's Code Check model (the default when created).")
    p.add_argument("--provider", default=None, help="set: the chosen model's provider (with --model).")
    p.add_argument("--reasoning-effort", choices=REASONING_EFFORT_LEVELS, default=None,
                   help="set: the chosen model's reasoning effort (with --model).")
    p.add_argument("--expected-policy-digest", default=None,
                   help="set / remove: refuse unless the stored policy still has this policy_digest (stale edit).")
    p.add_argument("--confirm", action="store_true", help="set / remove / rerun: confirm the owner write.")
    target = p.add_mutually_exclusive_group()
    target.add_argument("--change", type=int, default=None, help="status / rerun: the Change number.")
    target.add_argument("--branch", default=None, help="status / rerun: the local branch.")
    p.add_argument("--workstream", default=None,
                   help="status: read only this Workstream's Unit on the target and the Verify round that decides it "
                        "(default: every Unit's rounds, the newest first); rerun: the Unit's Workstream (needed).")
    p.add_argument("--unit", default=None,
                   help="status / rerun: the Unit (with --workstream); needed when the Workstream has several on the target.")
    p.add_argument("--head-sha", default=None,
                   help="status: the head to judge (default: the branch tip or the last Merge Gate snapshot).")
    p.add_argument("--base-branch", default=None,
                   help="status: the target base (default: the default branch or the last Merge Gate snapshot).")
    p.add_argument("--round-id", default=None, help="rerun: the deciding Verify round `status` shows.")
    p.add_argument("--expected-attempt", type=int, default=None, help="rerun: the attempt `status` marks as counting.")
    p.add_argument("--why", default=None, help="rerun: the recorded reason (1 to 4000 characters).")
    p.add_argument("--idempotency-key", default=None,
                   help="rerun: repeating the exact request with this key returns the first receipt.")
    return p


def specialist_policy_for_repo(repo: str) -> dict[str, Any]:
    """``{ok, repo, specialist_policy}`` for a registered Repository; ``ValueError`` when it is not registered or the
    registry is unreadable (never read as an empty policy)."""
    entry = get_repo(repo, list_repos())
    if entry is None:
        raise ValueError(f"Repository {repo!r} is not registered with Factonio")
    slug = str(entry.get("slug") or repo)
    code_check = resolve_phase_model("verify", repo_slug=slug, subphase="verify_code")
    view = specialist_policy_view(stored_policy(entry), code_check)
    return {"ok": bool(view["valid"]), "repo": slug, "specialist_policy": view}


def _print_policy(res: dict[str, Any]) -> None:
    view = res["specialist_policy"]
    print(f"Specialist reviewers for {res['repo']}:")
    if not view["valid"]:
        print(f"Error: stored policy is invalid: {view['error']}", file=sys.stderr)
        return
    print(f"  required revision: {(view['required_policy_revision'] or 'none')[:12]}")
    if not view["reviewers"]:
        print("  (none configured)")
    for r in view["reviewers"]:
        resolved = r["resolved_model"]
        model = "/".join(str(x) for x in (resolved.get("provider"), resolved.get("model")) if x) or "unset"
        print(f"  - {r['id']} ({r['role']}): {r['name']} [model {r['model']['selection']}: {model}; "
              f"brief {r['brief_sha256'][:12]}]")


def _print_status(res: dict[str, Any]) -> None:
    review = res["specialist_review"]
    print(f"Specialist review for {res['repo']} {res['target']}: {review['state']}")
    print(f"  {review['reason']}")
    if review["round"] is not None:
        _print_round(review["round"], "Verify round")
        for pin, row in res["comparison"].items():
            recorded, current = row["recorded"] or "none", row["current"] or ("unknown" if row["status"] == "unknown" else "none")
            if pin != "base_branch":
                recorded, current = recorded[:12], current[:12]
            print(f"    {pin}: {row['status']} (recorded {recorded}, now {current})")
    if review["generation"] is not None:
        print(f"  required attempts: generation {review['generation']}")
    for r in review["reviewers"]:
        action = f" -> {r['action']}" if r["action"] else ""
        print(f"  - {r['id']} ({r['role']}): {r['state']}{action}")
        _print_attempts(r)
    for h in review["history"]:
        _print_round(h, "Recorded as reviewed: Verify round")
        for r in h["reviewers"]:
            print(f"  - {r['id']} ({r['role']}): {r['state']}")
            _print_attempts(r)


def _print_round(round_: dict[str, Any], title: str) -> None:
    print(f"  {title} {round_['id']} ({round_['ts']}): Workstream {round_['workstream'] or 'none'}, "
          f"Unit {round_['unit'] or 'none'}")
    for pin in ("head_sha", "base_branch", "base_commit", "diff_base_sha", "policy_revision",
                "mechanical_verify_decision_id"):
        value = round_[pin] or "not recorded"
        print(f"    {pin}: {value if pin == 'base_branch' else value[:14]}")


def _print_attempts(reviewer: dict[str, Any]) -> None:
    """Every recorded attempt, oldest first; exactly the one that counts is marked."""
    if reviewer["attempts"] and reviewer["controlling_attempt"] is None:
        print("      no attempt counts: the recorded attempts contradict each other")
    for a in reviewer["attempts"]:
        counts = " [counts]" if a["attempt"] == reviewer["controlling_attempt"] else ""
        print(f"      Attempt {a['attempt']}{counts}: {a['state']}, Card {a['card_id'] or 'none'}, {a['ts']} by "
              f"{a['actor']}; Verdict {a['verdict'] or 'none'}")
        texts = [("why", a["why"]), ("reason", a["reason"]), *(("finding", f) for f in a["findings"])]
        for label, text in texts:
            if text:
                print(textwrap.indent(f"{label}: {text}", " " * 8))


def _reviewer_fields(args: Any) -> dict[str, Any]:
    """The reviewer fields ``set`` changes (an omitted flag keeps the stored value; a new reviewer inherits the model)."""
    fields: dict[str, Any] = {k: getattr(args, k) for k in ("name", "role", "brief") if getattr(args, k) is not None}
    if args.brief_file is not None:
        try:
            fields["brief"] = Path(args.brief_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"--brief-file cannot be read as UTF-8 text: {type(exc).__name__}") from None
    if args.model is not None:
        fields["model"] = {"provider": args.provider, "model": args.model, "reasoning_effort": args.reasoning_effort}
    elif args.provider is not None or args.reasoning_effort is not None:
        raise ValueError("--provider and --reasoning-effort need --model")
    elif args.inherit_model:
        fields["model"] = None
    return fields


def _valid_current(current: Any) -> Any:
    if current is None:
        raise ValueError("the stored specialist policy is invalid: replace the whole list in the Dashboard Repository "
                         "settings (PATCH /repos/{slug})")
    return current


def _given(args: Any, flags: tuple[str, ...]) -> bool:
    values = [getattr(args, k) for k in flags]
    return any(v is not None and v is not False for v in values)  # by identity: ``0`` was given


def _target_flags(args: Any) -> bool:
    return any(getattr(args, k) is not None for k in ("change", "branch", "head_sha", "base_branch", "workstream", "unit"))


def _write(args: Any) -> dict[str, Any]:
    from ..repos.registry import write_specialist_policy

    if _target_flags(args) or _given(args, _RERUN_FLAGS):
        raise ValueError(f"{args.action} takes no target or rerun flags")
    if not args.reviewer:
        raise ValueError(f"{args.action} needs the reviewer id")
    if args.action == "remove":
        if any(getattr(args, k) for k in _FIELD_FLAGS):
            raise ValueError("remove takes only the reviewer id")
        fields: dict[str, Any] = {}
    else:
        fields = _reviewer_fields(args)
    if not args.confirm:
        raise ValueError(f"specialists {args.action} changes the owner policy: pass --confirm")

    def edit(current: Any) -> Any:
        if args.action == "remove":
            return remove_reviewer(_valid_current(current), args.reviewer)
        return upsert_reviewer(_valid_current(current), args.reviewer, fields)

    return write_specialist_policy(args.repo, edit, expected_policy_digest=args.expected_policy_digest, actor="cli")


def _print_write(res: dict[str, Any]) -> None:
    if not res["changed"]:
        print(f"Specialist reviewers for {res['repo']} unchanged.")
        return
    ids = ", ".join(f"{r['id']} ({r['change']})" for r in res["changed_reviewers"]) or "order only"
    print(f"Updated specialist reviewers for {res['repo']}: {ids} [decision {res['decision_id']}]")
    print(f"  required revision: {(res['old_required_policy_revision'] or 'none')[:12]} -> "
          f"{(res['required_policy_revision'] or 'none')[:12]}")


def handle_specialists_write(args: Any, as_json: bool) -> None:
    """``set`` / ``remove``: the worker origin is refused before any flag is read or validated."""
    from ..repos.registry import (
        RepoNotFoundError, SpecialistPolicyConflictError,
        SpecialistPolicyOwnerOnlyError, SpecialistPolicyUnavailableError,
    )

    from .commands_decision_host import owner_caller

    owner_caller(as_json, what="Changing specialist reviewers")
    try:
        res = _write(args)
    except SpecialistPolicyConflictError as exc:
        emit_error_and_exit(f"{exc} (expected policy_digest {exc.expected['policy_digest'][:12]})", as_json,
                            expected=exc.expected)
    except (SpecialistPolicyOwnerOnlyError, SpecialistPolicyUnavailableError, RepoNotFoundError, ValueError) as exc:
        emit_error_and_exit(exc, as_json)
    if as_json:
        emit_json(res)
    else:
        _print_write(res)


def _rerun(args: Any, actor: str) -> dict[str, Any]:
    from ..orchestrator import rerun_specialist

    if _given(args, (*_FIELD_FLAGS, "expected_policy_digest", "head_sha", "base_branch")):
        raise ValueError("rerun takes no set, remove or status flags")
    needed = {"the reviewer id": args.reviewer, "--change or --branch": args.branch if args.change is None else args.change,
              "--workstream": args.workstream, "--round-id": args.round_id, "--expected-attempt": args.expected_attempt,
              "--why": args.why}
    missing = [name for name, value in needed.items() if value is None]
    if missing:
        raise ValueError(f"rerun needs {', '.join(missing)}")
    if not args.confirm:
        raise ValueError("specialists rerun spends one Retry of the Unit: pass --confirm")
    return rerun_specialist({
        "repo": args.repo, "workstream": args.workstream, "unit": args.unit, "reviewer_id": args.reviewer,
        "change_id": args.branch if args.change is None else args.change, "round_id": args.round_id,
        "expected_attempt": args.expected_attempt, "why": args.why, "idempotency_key": args.idempotency_key}, actor=actor)


def handle_specialists_rerun(args: Any, as_json: bool) -> None:
    """``rerun``: a worker is refused before any flag is read; anyone else may start one, and the record says who did."""
    from ..orchestrator.retry_limit import RetryLimitReached
    from .commands_decision_host import owner_caller

    if in_worker_context():
        emit_error_and_exit(RERUN_OWNER_ONLY_ERROR, as_json)
    try:
        who = owner_caller(as_json, anyone=True)
        res = _rerun(args, {"owner": "cli", "orchestrator": "orchestrator"}.get(who, "system"))
    except RetryLimitReached as exc:
        if not as_json:
            emit_error_and_exit(exc, as_json)
        emit_json(limit_refusal(exc))
        exit_unless(False)
    except (ValueError, StateUnknown, PermissionError) as exc:
        emit_error_and_exit(exc, as_json)
    if as_json:
        emit_json(res)
        return
    print(f"{'Already started' if res.get('replayed') else 'Started'} Attempt {res['attempt']} of {res['reviewer_id']} in "
          f"Verify round {res['round_id']}: Card {res['card_id']} [decision {res['decision_id']}]")
    print(f"  Retries used: {res['retries']} of {res['max_retries']} ({res['retries_remaining']} left)")


def handle_specialists(args: Any, as_json: bool, plugin_dir: Path) -> None:
    from ..projections.specialists import redacted_review
    from ..projections.watermark import host_roots
    from ..repos.specialist_gate import specialist_status

    if args.action in _WRITE_ACTIONS:
        handle_specialists_write(args, as_json)
        return
    if args.action == "rerun":
        handle_specialists_rerun(args, as_json)
        return
    try:
        if args.reviewer is not None or args.confirm or args.expected_policy_digest is not None \
                or _given(args, (*_FIELD_FLAGS, *_RERUN_FLAGS)):
            raise ValueError(f"{args.action} is read-only and takes no reviewer id or set / remove / rerun flags")
        if args.action == "status":
            res = specialist_status(args.repo, change=args.change, branch=args.branch, head_sha=args.head_sha,
                                    base_branch=args.base_branch, workstream=args.workstream, unit=args.unit)
            res = {**res, "specialist_review": redacted_review(res["specialist_review"], host_roots(list_repos()))}
        else:
            if _target_flags(args):
                raise ValueError("list takes no target flags")
            res = specialist_policy_for_repo(args.repo)
    except ValueError as exc:
        emit_error_and_exit(exc, as_json)
    if as_json:
        emit_json(res)
    elif args.action == "status":
        _print_status(res)
    else:
        _print_policy(res)
    exit_unless(res["ok"])
