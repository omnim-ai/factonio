"""Pure core of the advisory `gap_report` block of `harness audit` (schema v1).

`gap_report` takes already gathered hooks, Stack Pack ids and toolkits, detected capabilities, honored gap waivers,
unhonored waiver labels, the audit's `stateful_core` block, storage advisory codes and detected signal categories,
and returns one deterministic dict (no I/O). The read-only shell is `audit.audit_gap_report`. The block never feeds
an audit's drift verdict.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any, Optional

from ..foundation.ports import StackToolkitEntry
from ..foundation.vocabulary import FLAG_STARTER_STACKS, O11Y_STARTER_STACKS, RESERVED_HOOK_KINDS
from .formal_starter import FORMAL_STARTER_STACKS
from .schema import gap_waiver_label

GAP_REPORT_SCHEMA_VERSION = 1
GAP_CATEGORIES: tuple[str, ...] = (
    "static_check", "tests", "architecture", "code_health", "property_test", "mutation", "formal_spec",
    "visual_diff", "o11y_check", "flag_audit",
)
GAP_STATUSES: tuple[str, ...] = ("gated", "optional_only", "waived", "gap", "not_applicable", "planned")
GAP_ACTIONS: tuple[str, ...] = ("adopt", "scaffold", "migrate", "waive")
TOOLKIT_STATUSES: tuple[str, ...] = ("starter", "canonical", "non_canonical", "missing")
PHASE_2_CATEGORIES: tuple[str, ...] = ("o11y_check", "flag_audit")
# Promoted Phase 2 categories a detected Repository signal turns from `not_applicable` into a `gap`.
SIGNAL_CATEGORIES: tuple[str, ...] = ("flag_audit",)
OPT_IN_TITLES: dict[str, str] = {"o11y_check": "O11y Tracing", "flag_audit": "Feature Flags"}
_OPT_IN_FLAGS: dict[str, str] = {"o11y_check": "--o11y-check", "flag_audit": "--flag-audit"}
TEST_REPORT_PARSERS: tuple[str, ...] = ("junit", "lcov", "coverage_py", "cobertura", "jacoco")
# Architecture linters that run inside another gate (ArchUnit-style test suites, the phpat PHPStan extension) ->
# the gap category whose hooks run them.
EMBEDDED_ARCHITECTURE_LINTERS: dict[str, str] = {
    "archunit": "tests", "konsist": "tests", "netarchtest": "tests", "archunitnet": "tests", "phpat": "static_check",
}
# Detected capability categories (`profiles.detect_capabilities`) that fill each gap category.
CATEGORY_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "static_check": ("linters", "typecheckers"),
    "tests": ("test_runners",),
    "architecture": ("architecture_linters",),
    "code_health": ("code_health_tools",),
    "property_test": ("property_frameworks",),
    "mutation": ("mutation_tools",),
    "formal_spec": ("formal_verifiers",),
    "o11y_check": ("tracing_sdks",),
}
_ACTIONABLE = ("gap", "optional_only")


def kind_category(kind: str) -> str:
    """The gap category a hook / toolkit ``kind`` fills: ``tests`` for ``custom``, else the kind itself."""
    return "tests" if kind == "custom" else kind


def hook_kind(hook: Mapping[str, Any]) -> Any:
    """A raw hook's ``kind`` with the schema default (`schema.validate_hook_kind`): ``custom`` when omitted or
    falsy; any other value is kept as is, so an unknown or non-string kind never becomes ``custom``."""
    return hook.get("kind") or "custom"


def hook_name(hook: Mapping[str, Any]) -> str:
    """A raw hook's ``name`` normalized as `schema._validate_single_hook` does (stripped; ``""`` when missing)."""
    return str(hook.get("name") or "").strip()


def hook_categories(hook: Mapping[str, Any]) -> list[str]:
    """The gap categories a hook counts toward: its own ``kind`` (``custom`` has none), plus ``tests`` when its
    ``kind`` is ``custom`` or its ``report`` ``parser`` is a test report parser."""
    kind = hook_kind(hook)
    report = hook.get("report")
    parser = report.get("parser") if isinstance(report, Mapping) else None
    out = [kind] if kind in GAP_CATEGORIES and kind != "tests" else []
    if kind == "custom" or parser in TEST_REPORT_PARSERS:
        out.append("tests")
    return out


def _hook_index(hooks: Sequence[Any]) -> dict[str, tuple[list[str], list[str]]]:
    """Category -> (required hook names, optional hook names), each in declaration order without repeats."""
    index: dict[str, tuple[list[str], list[str]]] = {c: ([], []) for c in GAP_CATEGORIES}
    for hook in hooks:
        name = hook_name(hook) if isinstance(hook, Mapping) else ""
        if not name:  # a nameless hook is invalid (`schema`) and gates nothing
            continue
        for category in hook_categories(hook):
            names = index[category][1 if hook.get("optional") is True else 0]
            if name not in names:
                names.append(name)
    return index


def embedded_architecture_hooks(index: Mapping[str, tuple[list[str], list[str]]],
                                configured: Sequence[tuple[str, str, str]]) -> tuple[list[str], list[str]]:
    """The ``architecture`` (required, optional) hook names: the declared ones, else, with none declared, the
    hooks of the categories that run a configured `EMBEDDED_ARCHITECTURE_LINTERS` tool (in `GAP_CATEGORIES`
    order, without repeats)."""
    declared_required, declared_optional = index["architecture"]
    if declared_required or declared_optional:
        return list(declared_required), list(declared_optional)
    covering = {EMBEDDED_ARCHITECTURE_LINTERS[name] for cap, name, _ in configured
                if cap == "architecture_linters" and name in EMBEDDED_ARCHITECTURE_LINTERS}
    required: list[str] = []
    optional: list[str] = []
    for category in (c for c in GAP_CATEGORIES if c in covering):
        found_required, found_optional = index[category]
        required += [n for n in found_required if n not in required]
        optional += [n for n in found_optional if n not in optional]
    return required, optional


def _declared(hooks: Sequence[Any]) -> set[tuple[str, str]]:
    return {(hook_name(h), str(hook_kind(h))) for h in hooks if isinstance(h, Mapping)}


def _waiver_entry(waiver: Mapping[str, Any]) -> dict[str, Any]:
    paths = waiver.get("paths")
    return {"label": gap_waiver_label(waiver), "gap": waiver["gap"], "stack": waiver.get("stack"),
            "paths": list(paths) if paths is not None else None, "reason": waiver.get("reason")}


def fully_waived(category: str, waivers: Sequence[Mapping[str, Any]], stacks: Sequence[str]) -> bool:
    """Whether honored ``waivers`` cover ``category``: an all-stacks waiver of it, or stack-scoped waivers of it for
    every id of a non-empty ``stacks``. ``tests`` is never waived."""
    if category == "tests":
        return False
    scoped: set[str] = set()
    for waiver in waivers:
        if waiver.get("gap") != category:
            continue
        if waiver.get("stack") is None:
            return True
        scoped.add(str(waiver["stack"]))
    return bool(stacks) and set(stacks) <= scoped


def profile_signals(profile: Mapping[str, Any]) -> tuple[str, ...]:
    """The `SIGNAL_CATEGORIES` a `detect_repo_profile` ``profile`` signals: ``flag_audit`` when its
    ``feature_flags.detected`` is ``True``."""
    flags = profile.get("feature_flags")
    return ("flag_audit",) if isinstance(flags, Mapping) and flags.get("detected") is True else ()


def opted_in_signal(category: str, detected: bool, opt_ins: Mapping[str, str]) -> bool:
    """A detected signal of ``category`` counts only outside `PHASE_2_CATEGORIES` or when its opt-in is ``on``."""
    return detected and (category not in PHASE_2_CATEGORIES or opt_ins.get(category) == "on")


def _flag_signals(flags: Any) -> list[str]:
    if not isinstance(flags, Mapping):
        return []
    sdks = sorted({str(sdk.get("name")) for sdk in flags.get("sdks") or () if isinstance(sdk, Mapping)})
    formats = flags.get("registry_formats")
    registries = [f"{path} ({fmt})" for path, fmt in sorted(formats.items())] if isinstance(formats, Mapping) else []
    return sdks + registries


def opt_in_opportunities(profile: Mapping[str, Any], opt_ins: Mapping[str, str], slug: str) -> list[dict[str, Any]]:
    """The `harness init` advertisement of each `PHASE_2_CATEGORIES` opt-in, always both in that order: its
    ``setting`` (``on`` only when exactly ``on``), the ``detected`` ``signals`` (configured ``tracing_sdks`` names;
    sorted unique flag SDK vendors, then each flag registry as ``<path> (<format>)``) and, while ``off`` for a
    registered ``slug``, the owner ``command`` enabling it (else ``None``)."""
    capabilities = profile.get("capabilities")
    configured = _configured(capabilities) if isinstance(capabilities, Mapping) else []
    signals = {
        "o11y_check": sorted({name for cap, name, _ in configured if cap in CATEGORY_CAPABILITIES["o11y_check"]}),
        "flag_audit": _flag_signals(profile.get("feature_flags")),
    }
    out = []
    for category in PHASE_2_CATEGORIES:
        setting = "on" if opt_ins.get(category) == "on" else "off"
        command = f"hermes factonio update {slug} {_OPT_IN_FLAGS[category]} on" if setting == "off" and slug else None
        out.append({"category": category, "title": OPT_IN_TITLES[category], "setting": setting,
                    "detected": bool(signals[category]), "signals": signals[category], "command": command})
    return out


def _default_status(category: str, stateful_core: Mapping[str, Any], signals: bool) -> str:
    if category in RESERVED_HOOK_KINDS:
        return "planned"
    if category in PHASE_2_CATEGORIES:
        return "gap" if signals else "not_applicable"
    if category == "visual_diff":
        return "not_applicable"
    if category == "formal_spec":
        if stateful_core.get("gaps"):
            return "gap"
        return "waived" if stateful_core.get("waived") else "not_applicable"
    return "gap"


def category_status(category: str, required: Sequence[str], optional: Sequence[str], waived: bool,
                    stateful_core: Mapping[str, Any], signals: bool = False) -> str:
    """`GAP_STATUSES` precedence: ``gated`` > ``waived`` > ``optional_only`` > the per-category default (a
    delivered Phase 2 category is a ``gap`` only with ``signals``, else ``not_applicable``)."""
    if required:
        return "gated"
    if waived:
        return "waived"
    if optional:
        return "optional_only"
    return _default_status(category, stateful_core, signals)


def _configured(capabilities: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """``(capability category, tool name, stack)`` of every configured detected capability."""
    out: list[tuple[str, str, str]] = []
    for cap_category, entries in capabilities.items():
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, Mapping) and entry.get("configured") is True:
                out.append((str(cap_category), str(entry.get("name")), str(entry.get("stack"))))
    return out


def toolkit_status(starter: bool, adopted: Sequence[str], non_canonical: Sequence[str]) -> str:
    """`TOOLKIT_STATUSES` precedence: ``starter`` > ``canonical`` > ``non_canonical`` > ``missing``."""
    if starter:
        return "starter"
    if adopted:
        return "canonical"
    return "non_canonical" if non_canonical else "missing"


def toolkit_action(status: str, gated: bool) -> Optional[str]:
    """``starter`` -> ``None``; ``canonical`` -> ``adopt`` unless the category is gated; ``non_canonical`` ->
    ``migrate``; ``missing`` -> ``scaffold``."""
    if status == "starter":
        return None
    if status == "canonical":
        return None if gated else "adopt"
    return "migrate" if status == "non_canonical" else "scaffold"


def _toolkit_entry(stack: str, category: str, tools: Sequence[StackToolkitEntry], declared: set[tuple[str, str]],
                   configured: Sequence[tuple[str, str, str]], gated: bool) -> dict[str, Any]:
    canonical = sorted({t.tool for t in tools})
    starters = sorted({t.hook for t in tools if t.hook is not None})
    kind = tools[0].kind
    stack_tools = [(cap, name) for cap, name, tool_stack in configured if tool_stack in (stack, "any")]
    adopted = sorted({name for _, name in stack_tools if name in canonical})
    non_canonical = sorted({name for cap, name in stack_tools
                            if cap in CATEGORY_CAPABILITIES.get(category, ()) and name not in canonical})
    status = toolkit_status(any((h, kind) in declared for h in starters), adopted, non_canonical)
    return {"stack": stack, "category": category, "status": status, "canonical": canonical, "adopted": adopted,
            "non_canonical": non_canonical, "starter_hooks": starters, "action": toolkit_action(status, gated)}


def toolkit_entries(stacks: Sequence[str], toolkits: Mapping[str, Sequence[StackToolkitEntry]],
                    declared: set[tuple[str, str]], configured: Sequence[tuple[str, str, str]],
                    statuses: Mapping[str, str]) -> list[dict[str, Any]]:
    """One entry per (stack, toolkit hook kind) of every id of ``stacks`` with a non-empty toolkit, sorted by
    (``stack``, category order)."""
    out: list[dict[str, Any]] = []
    for stack in sorted(stacks):
        by_category: dict[str, list[StackToolkitEntry]] = {}
        for tool in toolkits.get(stack, ()):
            by_category.setdefault(kind_category(tool.kind), []).append(tool)
        for category in (c for c in GAP_CATEGORIES if c in by_category):
            out.append(_toolkit_entry(stack, category, by_category[category], declared, configured,
                                      statuses.get(category) == "gated"))
    return out


# Categories whose `harness *-starter` kit serves any of these stacks.
_STARTER_STACKS: dict[str, tuple[str, ...]] = {"o11y_check": O11Y_STARTER_STACKS, "flag_audit": FLAG_STARTER_STACKS}


def _can_scaffold(category: str, mine: Sequence[Mapping[str, Any]], declared: set[tuple[str, str]],
                  stateful_core: Mapping[str, Any], stacks: Collection[str]) -> bool:
    """A starter exists: a formal starter for a stateful-core gap's stack, an o11y / flag starter for a detected
    stack, or an undeclared toolkit starter hook."""
    if category == "formal_spec":
        return any(g.get("stack") in FORMAL_STARTER_STACKS for g in stateful_core.get("gaps") or ())
    if category in _STARTER_STACKS:
        return bool(set(stacks) & set(_STARTER_STACKS[category]))
    kind = "custom" if category == "tests" else category
    return any((h, kind) not in declared for e in mine for h in e["starter_hooks"])


def category_actions(category: str, status: str, *, optional: Sequence[str], configured_tool: bool,
                     toolkit: Sequence[Mapping[str, Any]], declared: set[tuple[str, str]],
                     stateful_core: Mapping[str, Any], stacks: Collection[str] = ()) -> list[str]:
    """The `GAP_ACTIONS` (in that order) of a ``gap`` / ``optional_only`` category, else ``[]``."""
    if status not in _ACTIONABLE:
        return []
    mine = [e for e in toolkit if e["category"] == category]
    wanted = {
        "adopt": bool(optional) or configured_tool or any(e["adopted"] for e in mine),
        "scaffold": _can_scaffold(category, mine, declared, stateful_core, stacks),
        "migrate": any(e["action"] == "migrate" for e in mine),
        "waive": category != "tests",
    }
    return [a for a in GAP_ACTIONS if wanted[a]]


def _summary(categories: Sequence[Mapping[str, Any]], toolkit: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {status: 0 for status in GAP_STATUSES}
    for entry in categories:
        counts[entry["status"]] += 1
    return {**counts, "opportunities": sum(1 for e in toolkit if e["action"] is not None)}


def gap_report(
    *, hooks: Sequence[Any], stacks: Sequence[str], toolkits: Mapping[str, Sequence[StackToolkitEntry]],
    capabilities: Mapping[str, Any], waivers: Sequence[Mapping[str, Any]], unhonored: Sequence[str],
    stateful_core: Mapping[str, Any], storage_advisories: Sequence[str], harness_present: bool,
    manifest_schema_version: Optional[int], signals: Collection[str] = (),
    opt_ins: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """The advisory, non-blocking `gap_report` schema-v1 block: the ten `GAP_CATEGORIES` with their status, hooks,
    honored waivers (``reason`` echoed only for these) and actions, the Top-4 toolkit opportunities, the storage
    advisory codes and the unhonored waiver labels (never their ``reason``). A category has a signal when named in
    ``signals`` (the detected `SIGNAL_CATEGORIES`, `profile_signals`) or when a configured capability of its
    `CATEGORY_CAPABILITIES` is detected; a `PHASE_2_CATEGORIES` signal counts only when its ``opt_ins`` setting is
    ``on`` (`opted_in_signal`), so an ``off`` (or absent) setting keeps it ``not_applicable``."""
    settings: Mapping[str, str] = opt_ins or {}
    index = _hook_index(hooks)
    declared = _declared(hooks)
    configured = _configured(capabilities)
    index["architecture"] = embedded_architecture_hooks(index, configured)
    signal_set = set(signals)
    statuses = {c: category_status(c, *index[c], fully_waived(c, waivers, stacks), stateful_core,
                                   opted_in_signal(c, c in signal_set or any(cap in CATEGORY_CAPABILITIES.get(c, ())
                                                                             for cap, _, _ in configured), settings))
                for c in GAP_CATEGORIES}
    toolkit = toolkit_entries(stacks, toolkits, declared, configured, statuses)
    categories = []
    for category in GAP_CATEGORIES:
        required, optional = index[category]
        caps = CATEGORY_CAPABILITIES.get(category, ())
        categories.append({
            "category": category,
            "phase": 2 if category in PHASE_2_CATEGORIES else 1,
            "status": statuses[category],
            "hooks": list(required),
            "optional_hooks": list(optional),
            "waivers": [_waiver_entry(w) for w in waivers if w.get("gap") == category],
            "actions": category_actions(category, statuses[category], optional=optional,
                                        configured_tool=any(cap in caps for cap, _, _ in configured),
                                        toolkit=toolkit, declared=declared, stateful_core=stateful_core,
                                        stacks=stacks),
        })
    return {
        "schema_version": GAP_REPORT_SCHEMA_VERSION,
        "severity": "advisory",
        "blocking": False,
        "harness_present": harness_present,
        "manifest_schema_version": manifest_schema_version,
        "stacks": sorted(stacks),
        "summary": _summary(categories, toolkit),
        "categories": categories,
        "toolkit": toolkit,
        "storage_advisories": list(storage_advisories),
        "unhonored_waivers": sorted(set(unhonored)),
        "opt_ins": {c: "on" if settings.get(c) == "on" else "off" for c in PHASE_2_CATEGORIES},
    }
