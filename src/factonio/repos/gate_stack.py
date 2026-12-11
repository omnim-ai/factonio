"""Pure stacked-Change ordering and readiness rules for the stack gate."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from ..foundation.validators import validate_pr_number
from .gate_rules import BLOCKER_CATEGORIES


@dataclass(frozen=True)
class StackBlockerCategory:
    """One stack-gate blocker category: summary key, priority (1 = highest), and the stack's next action."""

    key: str
    priority: int
    next_action: str


# Category-major order across a stack, mirroring ``BLOCKER_CATEGORIES``.
STACK_BLOCKER_CATEGORIES: tuple[StackBlockerCategory, ...] = (
    StackBlockerCategory("conflicts", 1, "resolve_conflicts_or_rebase"),
    StackBlockerCategory("review_threads", 2, "triage_review_threads"),
    StackBlockerCategory("ci_failed", 3, "fix_or_rerun_failed_ci"),
    StackBlockerCategory("human_approval", 4, "human_gate"),
    StackBlockerCategory("ci_pending", 5, "wait_for_pending_checks"),
)
_STACK_CATEGORY_BY_KEY = {category.key: category for category in STACK_BLOCKER_CATEGORIES}


def _index_stack_heads(gates: dict[int, dict[str, Any]], numbers: list[int], warnings: list[str]) -> dict[str, int]:
    by_head: dict[str, int] = {}
    for n in numbers:
        head = gates[n].get("head_branch")
        if head:
            if head in by_head:
                warnings.append(f"PRs #{by_head[head]} and #{n} share head branch {head!r}")
            by_head.setdefault(str(head), n)
    return by_head


def _stack_links(
    gates: dict[int, dict[str, Any]], numbers: list[int], by_head: dict[str, int]
) -> tuple[dict[int, Optional[int]], dict[int, list[int]]]:
    parent: dict[int, Optional[int]] = {}
    for n in numbers:
        p = by_head.get(str(gates[n].get("base_branch") or ""))
        parent[n] = p if p is not None and p != n else None
    children: dict[int, list[int]] = {n: [] for n in numbers}
    for n in numbers:
        p = parent[n]
        if p is not None:
            children[p].append(n)
    return parent, children


def _walk_stack(
    numbers: list[int], parent: dict[int, Optional[int]], children: dict[int, list[int]], warnings: list[str]
) -> tuple[list[int], set[int]]:
    order: list[int] = []
    seen: set[int] = set()
    for root in (n for n in numbers if parent[n] is None):
        stack = [root]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            order.append(cur)
            kids = [k for k in children[cur] if k not in seen]
            if len(kids) > 1:
                warnings.append(f"PR #{cur} has multiple stacked children {kids}; stack is a tree")
            stack.extend(reversed(kids))
    return order, seen


def order_stack(gates: dict[int, dict[str, Any]], numbers: list[int]) -> tuple[list[int], list[str]]:
    """Order PRs root-to-tip via ``base_branch -> head_branch`` links; cycle-safe (never loops)."""
    warnings: list[str] = []
    by_head = _index_stack_heads(gates, numbers, warnings)
    parent, children = _stack_links(gates, numbers, by_head)
    order, seen = _walk_stack(numbers, parent, children, warnings)
    leftover = [n for n in numbers if n not in seen]
    if leftover:
        warnings.append(f"Stack cycle detected among PRs {leftover}; appended in input order")
        order.extend(leftover)
    return order, warnings


def validate_stack_numbers(pr_numbers: Any) -> list[int]:
    if isinstance(pr_numbers, (str, bytes)) or not isinstance(pr_numbers, (list, tuple)):
        raise ValueError(f"pr_numbers must be a non-empty list of positive integers; got {pr_numbers!r}")
    numbers: list[int] = []
    for value in pr_numbers:
        n = validate_pr_number(value, "pr_numbers")
        if n not in numbers:
            numbers.append(n)
    if not numbers:
        raise ValueError("pr_numbers must be a non-empty list of positive integers")
    return numbers


def _stack_gate_buckets(gate: dict[str, Any]) -> dict[str, list[Any]]:
    by_category = gate.get("blocker_categories") or {}
    buckets = {cat: list(by_category.get(cat) or []) for cat in BLOCKER_CATEGORIES}
    if gate.get("review_automation_running") and not buckets["ci_pending"]:
        buckets["ci_pending"] = ["Review automation running: " + ", ".join(gate.get("pending_review_automations") or [])]
    return buckets


def _stack_pr_entry(n: int, position: int, gate: dict[str, Any]) -> dict[str, Any]:
    checks = gate.get("checks") or {}
    return {
        "pr_number": n,
        "position": position,
        "url": gate.get("url"),
        "head_branch": gate.get("head_branch"),
        "base_branch": gate.get("base_branch"),
        "head_sha": gate.get("head_sha"),
        "is_stacked": gate.get("is_stacked"),
        "ready_to_merge": bool(gate.get("ready_to_merge")),
        "blocker_category": gate.get("blocker_category"),
        "blockers": list(gate.get("blockers") or []),
        "pending_checks": list(checks.get("pending") or []),
        "review_automation_running": bool(gate.get("review_automation_running")),
        "pending_review_automations": list(gate.get("pending_review_automations") or []),
        "approval_gates": list(gate.get("approval_gates") or []),
        "trunk_drift_policy": (gate.get("trunk_drift") or {}).get("policy"),
    }


def collect_stack_prs(
    order: list[int], gates: dict[int, dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    categories_summary: dict[str, list[dict[str, Any]]] = {cat.key: [] for cat in STACK_BLOCKER_CATEGORIES}
    prs: list[dict[str, Any]] = []
    for position, n in enumerate(order):
        gate = gates[n]
        for key, items in _stack_gate_buckets(gate).items():
            if items:
                categories_summary[key].append({"pr_number": n, "position": position, "blockers": items})
        prs.append(_stack_pr_entry(n, position, gate))
    return prs, categories_summary


def contiguous_ready_run(prs: list[dict[str, Any]]) -> list[int]:
    run: list[int] = []
    for entry in prs:
        if not entry["ready_to_merge"]:
            break
        run.append(entry["pr_number"])
    return run


def stack_ceiling(prs: list[dict[str, Any]], run: list[int]) -> Optional[dict[str, Any]]:
    if len(run) >= len(prs):
        return None
    top = prs[len(run)]
    return {k: top[k] for k in ("pr_number", "blocker_category", "blockers", "head_branch", "base_branch", "head_sha")}


def pending_frontier(prs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    pending_entry = next((e for e in prs if e["pending_checks"] or e["review_automation_running"]), None)
    if pending_entry is None:
        return None
    return {
        k: pending_entry[k]
        for k in (
            "pr_number", "pending_checks", "pending_review_automations", "review_automation_running",
            "head_branch", "base_branch", "head_sha",
        )
    }


def stack_next_action(
    categories_summary: dict[str, list[dict[str, Any]]],
    active: list[str], cycle: bool, warnings: list[str], run: list[int],
) -> dict[str, Any]:
    if active:
        key = active[0]
        first = categories_summary[key][0]
        return {
            "action": _STACK_CATEGORY_BY_KEY[key].next_action,
            "category": key,
            "pr_number": first["pr_number"],
            "blockers": first["blockers"],
        }
    if cycle:
        return {"action": "fix_stack_cycle", "category": None, "pr_number": None, "blockers": warnings}
    return {"action": "merge_bottom", "category": None, "pr_number": run[0] if run else None, "blockers": []}
