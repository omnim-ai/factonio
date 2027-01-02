"""Foundation-layer canonical vocabularies and adapters for the private_text rule.

Every Factonio module (and the standalone ``python3 -S tools/eval_skills.py`` loader) imports these
names from here, so each vocabulary has exactly one definition. Legacy modules re-export them.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Collection, Iterator, Mapping
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Optional

from .private_text import (
    names_a_scenario_path,
    ANSI_ESCAPE_RE as _ANSI_ESCAPE_RE, ANSI_SYNTAX as _ANSI_SYNTAX, replacement as _replacement,
    INVISIBLE_CODE_POINTS as INVISIBLE_CODE_POINTS, HOLDOUT_REDACTED as HOLDOUT_REDACTED,
    REDACTED_PATH as REDACTED_PATH, WITHHELD_BARRIER as WITHHELD_BARRIER, MARK, one_read as one_read,
    for_record as for_record,
)

# Freshness limits shared by gate snapshots and publishing.
PENDING_TTL_S = 25
TERMINAL_TTL_S = 180

WITHHELD_SENSITIVE = MARK

PLUGIN_ID = "factonio"
CONTRACT_VERSIONS_DIR = "acceptance-versions"  # a run's assigned Acceptance Contracts, each `<sha256>.md`
WORKER_PROFILE = "factonio"

PHASES: tuple[str, ...] = ("define", "design", "build", "verify", "watchdog", "summary")
# Model slots that stay off (`source: "off"`) unless explicitly configured: no worker-profile default fallback.
OPT_IN_PHASES: frozenset[str] = frozenset({"summary"})

DESIGN_PROVIDERS: tuple[str, ...] = ("hermes", "claude-design", "off")
# Read-only aliases accepted from older saved settings; legacy `auto` resolves to `hermes` without probing.
LEGACY_DESIGN_PROVIDERS: tuple[str, ...] = ("auto",)
DESIGN_APPROVAL_POLICIES: tuple[str, ...] = ("ask", "auto")
PLAN_APPROVAL_POLICIES: tuple[str, ...] = ("ask", "auto")
# The admission request that obliges the dispatcher to ask the owner.
MERGE_ONLY_REQUEST = "merge_only_request"
RERUN_OWNER_ONLY_ERROR = ("a specialist rerun is owner-only: the owner or the Orchestrator requests it, and it is refused in "
                          "the factonio worker profile and Kanban worker runs")
MERGE_POLICIES: tuple[str, ...] = ("auto", "ask")
# `gh pr merge` strategy flags; `squash` is the global default.
MERGE_METHODS: tuple[str, ...] = ("squash", "merge", "rebase")
# Every method a `land_change` row may record: a local checkout also lands a pure fast-forward.
LAND_METHODS: tuple[str, ...] = (*MERGE_METHODS, "fast-forward")
PUBLISH_POLICIES: tuple[str, ...] = ("auto", "ask")
RIGOR_LEVELS: tuple[str, ...] = ("standard", "high")
# Hermes's `none` + `VALID_REASONING_EFFORTS`; `none` is a real level (thinking off), never "unset".
REASONING_EFFORT_LEVELS: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")
# Remote GitHub CI pre-gate before AI Verification: `auto` gates only `rigor: high`, `always` gates every PR, `never` none.
GATE_VERIFY_ON_CI_POLICIES: tuple[str, ...] = ("auto", "always", "never")
# Merge Gate trunk-overlap handling: `strict` blocks any overlap; `conflicts_only` waives GitHub-MERGEABLE overlap.
OVERLAP_REBASE_POLICIES: tuple[str, ...] = ("strict", "conflicts_only")
# Owner-only per-Repository opt-ins (no global level): an absent or invalid stored value reads as `OPT_IN_DEFAULT`.
REPO_OPT_IN_FIELDS: tuple[str, ...] = ("o11y_check", "flag_audit")
OPT_IN_STATES: tuple[str, ...] = ("off", "on")
OPT_IN_DEFAULT = "off"
# A Behavior Check's `deferred_criteria` items: the closed kind vocabulary and the handoff contract its report keeps.
DEFERRED_CRITERIA_KINDS: tuple[str, ...] = ("forge_checks", "forge_review")
DEFERRED_CRITERIA_CONTRACT = (
    'deferred_criteria must be a list of {"kind", "criterion"} objects with exactly those keys (kind '
    f'{" | ".join(DEFERRED_CRITERIA_KINDS)}; criterion non-blank text without NUL), non-empty when inconclusive_cause '
    "is deferred_criteria; omit it or send [] when nothing is deferred")
# Mechanical Verification states (overall, Mechanical Checks, formal spec and CI sub-gates).
MECHANICAL_VERIFY_STATUSES: tuple[str, ...] = ("pass", "fail", "pending", "skipped")
# Live Mechanical Verification progress (Card projection): check_groups, their states and per-hook statuses.
MECHANICAL_CHECK_GROUPS: tuple[str, ...] = ("harness", "formal", "ci")
MECHANICAL_CHECK_STATES: tuple[str, ...] = ("queued", "running", "pass", "fail", "pending", "skipped")
MECHANICAL_HOOK_STATUSES: tuple[str, ...] = ("pending", "running", "pass", "fail")
# Where the Mechanical Verification / prove-red throwaway checkout lived: the same-FS work root or system temp.
CHECKOUT_ROOT_KINDS: tuple[str, ...] = ("work", "temp_fallback")
# The single non-blocking public warning of a `temp_fallback` checkout root (MV result and prove-red result).
WORK_ROOT_WARNING = "throwaway checkout root unusable; using the system temp directory"
# A receipt's optional `failure_log_ref` when a failed hook's private log could not be captured or stored (else
# the log's opaque name: 32 lowercase hex characters).
FAILURE_LOG_UNAVAILABLE = "unavailable"
# Public display and export label for a run of the project's checks, never a stored decision.
MECHANICAL_VERIFY_DECISION = "mechanical_verify"
MECHANICAL_VERIFY_DECISIONS: tuple[str, ...] = (MECHANICAL_VERIFY_DECISION,)
# Evidence schema of an owner's exact acceptance of a weakened journey check.
JOURNEY_ACCEPTANCE_SCHEMA_VERSION = 1
# Reserved Decision Trail names for an owner's Workstream pause / resume; the latest of the two is authoritative.
PAUSE_WORKSTREAM_DECISION = "pause"
RESUME_WORKSTREAM_DECISION = "resume"
WORKSTREAM_PAUSE_DECISIONS: tuple[str, ...] = (PAUSE_WORKSTREAM_DECISION, RESUME_WORKSTREAM_DECISION)
# Decision Trail name for the board a Workstream's first Card was created on, when no start entry recorded one
# (reserved); with ``start_workstream`` these are the origin rows naming the one board a Workstream lives on.
WORKSTREAM_BOARD_DECISION = "workstream_board"
ORIGIN_DECISIONS: tuple[str, ...] = ("start_workstream", WORKSTREAM_BOARD_DECISION)
# Idempotency-key prefix of a pause's unassigned hold Card.
PAUSE_HOLD_KEY_PREFIX = "factonio-pause:"
# Idempotency-key prefix of a Verify Card the owner's resume creates: ``<prefix><pause id>:<run nonce>:...``.
RESUME_CARD_KEY_PREFIX = "factonio-resume:"
WORKSTREAM_MODES: tuple[str, ...] = ("feature", "bug", "quick", "refactor", "perf", "investigate")
# The modes whose Define Card writes `spec.md`, `acceptance.md` and hidden scenarios.
SPEC_MODES: tuple[str, ...] = ("feature", "bug", "refactor", "perf")
# Global `otlp_export` setting: which live pipeline-trace sinks run (`off` is the default).
OTLP_EXPORT_MODES: tuple[str, ...] = ("off", "file", "http", "both")
ARENA_TARGETS: tuple[str, ...] = ("define", "design")
# The owner's Retry-limit choices, and the reasons a Define amendment may give.
RETRY_OUTCOMES: tuple[str, ...] = ("complete_fix", "different_approach", "spec_conflict", "verification_problem")
AMENDMENT_REASONS: tuple[str, ...] = ("approach", "spec_conflict", "scenario_fix")
# `metrics --range` keys and their window in seconds (``None``: all time).
RANGE_SECONDS: dict[str, Optional[int]] = {
    "1d": 1 * 86400, "3d": 3 * 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400, "all": None,
}
DEFAULT_HOOK_TIMEOUT = 120  # seconds
VERIFY_HANDOFF_PREFIX = "BLOCKED: kanban_complete verify handoff:"
FORMAL_STARTER_BACKENDS: tuple[str, ...] = ("quint", "tlc")
HOOK_KINDS: tuple[str, ...] = (
    "static_check", "architecture", "code_health", "property_test", "mutation", "formal_spec", "visual_diff",
    "o11y_check", "flag_audit", "custom",
)
# Phase 2 hook kinds only a schema-v4 harness.json may declare (the schema-v4 version gate; it never shrinks).
V4_ONLY_HOOK_KINDS: frozenset[str] = frozenset({"o11y_check", "flag_audit"})
# The not-yet-delivered `V4_ONLY_HOOK_KINDS`: banned as Stack Pack toolkit kinds and `planned` in the gap report.
RESERVED_HOOK_KINDS: frozenset[str] = frozenset()
# Stacks `harness o11y-starter` ships a stdlib-only OTLP/JSON span capture for; `gap_report` offers `scaffold` for
# `o11y_check` on them.
O11Y_STARTER_STACKS: tuple[str, ...] = ("python", "js_ts", "go", "rust")
# Stacks the `harness flag-starter` audit script has built-in OpenFeature lookups for; `gap_report` offers
# `scaffold` for `flag_audit` on them.
FLAG_STARTER_STACKS: tuple[str, ...] = ("python", "js_ts", "go", "rust")
# Verification gaps a schema-v4 `gap_waivers` entry may waive: every hook kind except `custom`.
GAP_IDS: tuple[str, ...] = tuple(k for k in HOOK_KINDS if k != "custom")
# Harness schema versions carrying every schema-v3 feature (setup_steps, runtime, cache_env, dep_cache, report hooks).
V3_PLUS_SCHEMA_VERSIONS: tuple[int, ...] = (3, 4)


def is_v3_plus_manifest(manifest: Any) -> bool:
    """Whether ``manifest`` is a mapping whose ``schema_version`` is an ``int`` (never a ``bool``) in
    `V3_PLUS_SCHEMA_VERSIONS`: the single "has schema-v3 features" predicate."""
    if not isinstance(manifest, Mapping):
        return False
    version = manifest.get("schema_version")
    return type(version) is int and version in V3_PLUS_SCHEMA_VERSIONS


# Verification capability categories `harness_profiles` detects and a `ports.StackHookDefault` names.
CAPABILITY_CATEGORIES: tuple[str, ...] = (
    "typecheckers", "db_schemas", "architecture_linters", "property_frameworks", "code_health_tools",
    "formal_verifiers", "mutation_tools", "linters", "test_runners", "tracing_sdks",
)
# Schema v1 hook kinds that schema v2 refuses on live manifests (decision d_878d99b03add).
DEPRECATED_HOOK_KINDS: frozenset[str] = frozenset({"invariant"})

# Every Decision Trail phase a human (or tool) may record.
TRAIL_PHASES: tuple[str, ...] = (
    "define", "design", "build", "verify", "publish", "gate", "merge", "intake", "harness", "eval",
    "escape", "watchdog", "retro",
)
TRAIL_SIGNALS: tuple[str, ...] = ("all", "key", "attention")
AUDIT_FINDING_KINDS: tuple[str, ...] = (
    "missing_evidence", "weak_evidence", "unclosed_escalation", "gate_loosening",
    "unsettled_action", "orphan_answer", "missing_report", "damaged_record",
)
# Evidence keys that name a verifiable artifact: one closes `weak_evidence`, and an evidence draft proposes only these.
ARTIFACT_KEYS: tuple[str, ...] = (
    "change_id", "pr_number", "head_sha", "commit", "patch_id", "command", "proof", "proof_command", "repro",
    "panel_id", "tests_passed", "tests_run", "occurrences", "url", "files", "decision_id", "gate",
    "verdict", "lane_count",
)
RECALL_CATEGORIES: tuple[str, ...] = ("escapes", "superseded", "rejects_and_blocks", "keyword")

TRIAGE_ACTIONS: tuple[str, ...] = ("triage", "verify_existing_fix")
FIX_VERDICTS: tuple[str, ...] = ("verified_fix", "fix_incomplete", "not_reproduced", "flaky")
WORKTREE_BUCKETS: tuple[str, ...] = ("hold-wip", "hold-active-card", "hold-open-pr", "safe", "review")
INACTIVE_CARD_STATUSES: tuple[str, ...] = ("done", "archived", "cancelled")
# Reasons a Change (PR / MR / local branch) closes; each is also the success `result` of its close trail row.
CLOSE_CHANGE_REASONS: tuple[str, ...] = ("superseded", "abandoned")
# Built-in Forge Adapter ids (`ports.ForgeAdapter.id`); `github` is the legacy default for entries without `forge`.
FORGE_IDS: tuple[str, ...] = ("github", "gitlab", "local")
# Display names and Change-ref prefixes of the numbered forges (the local forge has neither).
FORGE_DISPLAY_NAMES: Mapping[str, str] = MappingProxyType({"github": "GitHub", "gitlab": "GitLab"})
_CHANGE_REF_PREFIXES: Mapping[str, str] = MappingProxyType({"github": "#", "gitlab": "!"})


def forge_display_name(forge: Any) -> Optional[str]:
    """``GitHub`` / ``GitLab`` for a numbered forge id, else ``None``."""
    return FORGE_DISPLAY_NAMES.get(forge) if isinstance(forge, str) else None


def format_change_ref(forge: Any, change_id: Any) -> Optional[str]:
    """``#N`` (GitHub PR) / ``!N`` (GitLab MR) for a positive integer ``change_id``, else ``None`` (fail closed)."""
    prefix = _CHANGE_REF_PREFIXES.get(forge) if isinstance(forge, str) else None
    if prefix is None or type(change_id) is not int or change_id < 1:
        return None
    return f"{prefix}{change_id}"


VERIFY_PHASES: frozenset[str] = frozenset({"verify-code", "verify-behavior"})
# Owner-configured specialist reviewer Cards: their own phase, deliberately outside `VERIFY_PHASES`, so no built-in
# Code Check / Behavior Check / Verification Panel reader ever counts one.
SPECIALIST_PHASE = "verify-specialist"
# The read-only Retry-limit assessment Card: neither a Build nor a Verify Card for any reader.
ASSESS_PHASE = "assess"

# --- GLOSSARY.md read-compatibility ----------------------------------------------------------------
# Writers emit the canonical names (`build`, `verify-code`, `verify-behavior`); historical Card and receipt
# spellings (`implement`, `verify-diff`, `verify-blackbox`) are accepted on read and normalized.
PHASE_ALIASES: dict[str, str] = {"implement": "build"}
# Card / eval phases: every canonical key plus legacy and separator spellings.
CARD_PHASES: tuple[str, ...] = (
    "define", "design", "build", "verify-code", "verify-behavior", "verify-formal", SPECIALIST_PHASE, ASSESS_PHASE,
)
CARD_PHASE_ALIASES: dict[str, str] = {
    "implement": "build",
    "implementation": "build",
    "build": "build",
    "verify-code": "verify-code",
    "verify_code": "verify-code",
    "verify:code": "verify-code",
    "code-check": "verify-code",
    "code_check": "verify-code",
    "verify-diff": "verify-code",
    "verify_diff": "verify-code",
    "verify:diff": "verify-code",
    "diff": "verify-code",
    "verify-behavior": "verify-behavior",
    "verify_behavior": "verify-behavior",
    "verify:behavior": "verify-behavior",
    "behavior-check": "verify-behavior",
    "behavior_check": "verify-behavior",
    "verify-blackbox": "verify-behavior",
    "verify_blackbox": "verify-behavior",
    "verify:blackbox": "verify-behavior",
    "blackbox": "verify-behavior",
    "black-box": "verify-behavior",
    "verify-formal": "verify-formal",
    "verify_formal": "verify-formal",
    "verify:formal": "verify-formal",
    "formal": "verify-formal",
    "verify-specialist": SPECIALIST_PHASE,
    "verify_specialist": SPECIALIST_PHASE,
    "verify:specialist": SPECIALIST_PHASE,
    "assess": ASSESS_PHASE,
    "assessment": ASSESS_PHASE,
    "definition": "define",
    "define": "define",
}
_CODE_SUBPHASE_KEYS: tuple[str, ...] = ("verify_code", "verify-code", "verify_diff", "verify-diff")
_BEHAVIOR_SUBPHASE_KEYS: tuple[str, ...] = ("verify_behavior", "verify-behavior", "verify_blackbox", "verify-blackbox")
# Per-repo `models.<key>` lookup order for a verification subphase: canonical keys before legacy ones.
VERIFY_SUBPHASE_KEYS: dict[str, tuple[str, ...]] = {
    **{key: _CODE_SUBPHASE_KEYS for key in _CODE_SUBPHASE_KEYS},
    **{key: _BEHAVIOR_SUBPHASE_KEYS for key in _BEHAVIOR_SUBPHASE_KEYS},
}
TRAIL_PHASE_ALIASES: dict[str, str] = {"implement": "build"}
# Historical (pre-GLOSSARY.md) phase -> canonical GLOSSARY.md name.
GLOSSARY_CANONICAL_PHASES: dict[str, str] = {
    "implement": "build",
    "verify-diff": "verify-code",
    "verify-blackbox": "verify-behavior",
}
_TRAIL_FILTER_PAIRS: dict[str, tuple[str, ...]] = {
    **{name: (canon, legacy) for legacy, canon in GLOSSARY_CANONICAL_PHASES.items() for name in (legacy, canon)},
}


def _phase_key(phase: Any, what: str) -> str:
    if not isinstance(phase, str):
        raise ValueError(f"{what} must be a string; got {type(phase).__name__}")
    return phase.strip().lower()


def normalize_phase(phase: Any) -> str:
    """Model-slot phase (`PHASES`, or historical ``implement``) -> its canonical key; ``ValueError`` otherwise."""
    key = _phase_key(phase, "phase")
    key = PHASE_ALIASES.get(key, key)
    if key not in PHASES:
        raise ValueError(f"Unknown Factonio phase {phase!r} (expected one of {', '.join(PHASES)})")
    return key


def normalize_card_phase(phase: Any) -> str:
    """Card / eval phase in any canonical, legacy or separator spelling -> one of `CARD_PHASES`."""
    if type(phase) is str and phase in _CANONICAL_CARD_PHASES:
        return phase
    key = _phase_key(phase, "phase")
    key = CARD_PHASE_ALIASES.get(key, key)
    if key not in CARD_PHASES:
        raise ValueError(f"unknown phase {phase!r}; expected one of {', '.join(CARD_PHASES)}")
    return key


# Phases `normalize_card_phase` maps to themselves (already stripped, lowercase and unaliased).
_CANONICAL_CARD_PHASES = frozenset(p for p in CARD_PHASES if CARD_PHASE_ALIASES.get(p.strip().lower(), p) == p)


def normalize_verify_subphase_keys(subphase: Any) -> tuple[str, ...]:
    """Ordered per-repo ``models`` keys for a verification subphase; ``ValueError`` on an unknown one."""
    keys = VERIFY_SUBPHASE_KEYS.get(_phase_key(subphase, "subphase"))
    if keys is None:
        raise ValueError(f"Unknown verification subphase {subphase!r} (expected one of {', '.join(VERIFY_SUBPHASE_KEYS)})")
    return keys


def normalize_trail_phase(phase: Any) -> str:
    """Decision Trail phase (`TRAIL_PHASES`, or historical ``implement``) -> the canonical key; ``ValueError``
    otherwise."""
    key = _phase_key(phase, "phase")
    key = TRAIL_PHASE_ALIASES.get(key, key)
    if key not in TRAIL_PHASES:
        raise ValueError(f"Unknown trail phase {phase!r} (expected one of {', '.join(TRAIL_PHASES)})")
    return key


def trail_phase_filter_values(phase: str) -> tuple[str, ...]:
    """Stored phase spellings a ``phase`` read filter matches: canonical + historical pairs, else the stripped value."""
    if not isinstance(phase, str):
        raise ValueError(f"phase must be a string; got {type(phase).__name__}")
    stripped = phase.strip()
    return _TRAIL_FILTER_PAIRS.get(stripped.lower(), (stripped,))


def canonical_glossary_phase(phase: str) -> str:
    """Historical phase -> canonical GLOSSARY.md name (``implement`` -> ``build``); others unchanged."""
    if not isinstance(phase, str):
        raise ValueError(f"phase must be a string; got {type(phase).__name__}")
    return GLOSSARY_CANONICAL_PHASES.get(phase.strip().lower(), phase)


PASS_VERDICTS: frozenset[str] = frozenset({"pass"})
REJECT_VERDICTS: frozenset[str] = frozenset({"reject", "fail", "block", "changes_requested"})
# Tri-state verification: `inconclusive` is never a pass and always needs attention.
INCONCLUSIVE_VERDICTS: frozenset[str] = frozenset({"inconclusive"})
# `spawn_verify` Behavior Check modes (`blackbox_mode`): an LLM Behavior Check card (Mechanical + Exploratory Checks),
# or the zero-LLM Mechanical Checks receipt alone.
BEHAVIOR_CHECK_MODE_FULL = "full"
BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY = "mechanical_only"
# Every Mechanical-Checks-only value a reader accepts: canonical, then the pre-rename value.
BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY: tuple[str, ...] = (BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY, "layer_a_deterministic")
# Boolean sub-flags of a Mechanical Checks receipt (`harness.run_mechanical_checks`); any other `*_ok` key is one too.
MECHANICAL_CHECK_BOOL_FLAGS: frozenset[str] = frozenset({
    "ran", "ok", "harness_valid", "doctor_ok", "hooks_ok", "read_only_probes_ok", "formal_specs_in_sync",
})
# Historical schema-v1 receipts may still carry this non-``*_ok`` flag; it fails closed when present and not True.
LEGACY_MECHANICAL_CHECK_BOOL_FLAGS: frozenset[str] = frozenset({"repo_clean"})

# Pinned Quint (TypeScript backend: no Java, no binary download), shared by the trace shell and the scaffold.
QUINT_PACKAGE = "@informalsystems/quint@0.35.0"
QUINT_BACKEND = "typescript"
QUINT_RUN_COMMAND = f"npx --yes {QUINT_PACKAGE} run --backend {QUINT_BACKEND}"

GATE_LOOSENING_TOKENS: tuple[str, ...] = (
    "gate_loosening", "skip_test", "disable_ci", "continue-on-error", "downgrade_hook",
    "allow_stacked_merge", "allow_patch_continuity", "force_merge", "bypass_gate", "skip_gate",
    "weaken_assertion", "raise_timeout",
)

# Vendor families keyed by canonical vendor; values are model-name / provider prefixes.
VENDOR_ALIASES: dict[str, str] = {
    "anthropic": "anthropic",
    "claude": "anthropic",
    "openai": "openai",
    "gpt": "openai",
    "chatgpt": "openai",
    "codex": "openai",
    "o1": "openai",
    "o3": "openai",
    "o4": "openai",
    "azure": "openai",
    "google": "google",
    "gemini": "google",
    "gemma": "google",
    "palm": "google",
    "meta": "meta",
    "llama": "meta",
    "mistral": "mistral",
    "mistralai": "mistral",
    "mixtral": "mistral",
    "codestral": "mistral",
    "devstral": "mistral",
    "magistral": "mistral",
    "ministral": "mistral",
    "pixtral": "mistral",
    "xai": "xai",
    "x-ai": "xai",
    "grok": "xai",
    "deepseek": "deepseek",
    "qwen": "qwen",
    "qwq": "qwen",
    "alibaba": "qwen",
    "dashscope": "qwen",
    "moonshot": "moonshot",
    "moonshotai": "moonshot",
    "kimi": "moonshot",
    "zai": "zhipu",
    "z-ai": "zhipu",
    "zhipu": "zhipu",
    "glm": "zhipu",
    "cohere": "cohere",
    "command": "cohere",
    "amazon": "amazon",
    "nova": "amazon",
    "nous": "nous",
    "nousresearch": "nous",
    "hermes": "nous",
    "minimax": "minimax",
    "microsoft": "microsoft",
    "phi": "microsoft",
    "xiaomi": "xiaomi",
    "mimo": "xiaomi",
    "tencent": "tencent",
    "hunyuan": "tencent",
    "hy3": "tencent",
    "hy4": "tencent",
    "stepfun": "stepfun",
    "step": "stepfun",
    "nvidia": "nvidia",
    "nemotron": "nvidia",
    "sakana": "sakana",
    "fugu": "sakana",
    "upstage": "upstage",
    "solar": "upstage",
    "arcee": "arcee",
    "trinity": "arcee",
}

# Providers that front many vendors; the model id (not the provider) identifies the family.
ROUTER_PROVIDERS: frozenset[str] = frozenset(
    {
        "nous",
        "nous-portal",
        "openrouter",
        "vertex",
        "vertex-ai",
        "vertexai",
        "google-vertex",
        "bedrock",
        "aws-bedrock",
        "azure-foundry",
        "together",
        "fireworks",
        "groq",
        "deepinfra",
        "huggingface",
        "nebius",
        "nvidia",
        "kilocode",
        "gmi",
        "novita",
        "opencode-go",
        "opencode-zen",
        "chutes",
        "cerebras",
        "sambanova",
        "siliconflow",
        "portkey",
        "ollama",
        "lmstudio",
        "litellm",
        "requesty",
        "copilot",
        "github-copilot",
        "ai-gateway",
        "vercel",
        "custom",
    }
)


# --- holdout information barrier ---------------------------------------------------------------

def _non_ascii_drop_table(text: str, keep: frozenset) -> dict[int, Optional[str]]:
    """A ``str.translate`` table for the distinct characters of ``text`` that change (non-ASCII text, a custom
    ``keep``, and the prebuilt ASCII tables)."""
    table: dict[int, Optional[str]] = {}
    for ch in set(text):
        replacement = _replacement(ch, keep)
        if replacement != ch:
            table[ord(ch)] = replacement
    return table


_ASCII_CONTROLS = tuple(cp for cp in range(128) if unicodedata.category(chr(cp)).startswith("C"))
_ASCII_DROP_TABLE = MappingProxyType(_non_ascii_drop_table("".join(map(chr, _ASCII_CONTROLS)), frozenset()))
_ASCII_ANSI_DROP_TABLE = MappingProxyType(_non_ascii_drop_table("".join(map(chr, _ASCII_CONTROLS)), _ANSI_SYNTAX))


def _drop_controls(text: str, keep: frozenset = frozenset()) -> str:
    if text.isascii() and not keep:
        return text.translate(_ASCII_DROP_TABLE)
    if text.isascii() and keep == _ANSI_SYNTAX:
        return text.translate(_ASCII_ANSI_DROP_TABLE)
    return text.translate(_non_ascii_drop_table(text, keep))


def _strip_ansi(text: str) -> str:
    # Repeat until stable: removing one sequence (or an interleaved NUL) can complete another.
    prev = None
    while prev != text:
        prev = text
        text = _ANSI_ESCAPE_RE.sub("", _drop_controls(text, _ANSI_SYNTAX))
    return text


def fold_text(text: str) -> str:
    """Strip terminal escape sequences, NFKC-fold, delete control/format/invisible characters, and
    turn whitespace controls into spaces.

    Deleting (not spacing) ``h\\x00o\\x1bldout`` rejoins the word, and stripping whole sequences
    rejoins ``ho\\x1b[31mldout``, so the redactor and the barrier both see ``holdout``.
    """
    text = _strip_ansi(str(text))
    text = _strip_ansi(unicodedata.normalize("NFKC", text))
    return _drop_controls(text)


def fold_text_plain(text: str) -> str:
    """Fold without sequence stripping (only deletes ESC/C1 bytes); matched alongside ``fold_text``."""
    return _drop_controls(unicodedata.normalize("NFKC", str(text)))


RETIRED_FLAG = "executable_holdouts_ok"


def contains_holdout_reference(text: Any) -> bool:
    """Test a directory reference, not the word alone or an already withheld field. A recorded receipt that still has the
    retired flag is refused too: nothing checks that flag any more."""
    s = str(text or "")
    return s != WITHHELD_BARRIER and (RETIRED_FLAG in s or names_a_scenario_path(s))


_ASCII_CONTROLS_TO_SPACE = {cp: " " for cp in (*range(0x20), 0x7F)}


def clip_line(value: Any, limit: int) -> Optional[str]:
    """One collapsed line of raw text: whitespace folded, barrier-checked, ellipsized past ``limit`` code points."""
    if not isinstance(value, str) or contains_holdout_reference(value):
        return None
    if value.isascii():  # every ASCII whitespace or control character is a C0 control, DEL or the space itself
        folded = value if value.isprintable() else value.translate(_ASCII_CONTROLS_TO_SPACE)
    else:
        folded = "".join(" " if ch.isspace() or unicodedata.category(ch)[0] == "C" else ch for ch in value)
    s = (re.sub(" +", " ", folded) if "  " in folded else folded).strip()
    return f"{s[:limit - 1].rstrip()}…" if len(s) > limit else s or None


def canonical_or_legacy(mapping: Mapping[Any, Any], key: str, legacy_key: str, default: Any = None) -> Any:
    """``mapping[key]`` when ``key`` is present (even if malformed or ``None``), else ``mapping[legacy_key]`` for a
    historical pre-rename row, else ``default``. Presence, never truthiness, picks the key, so an explicit malformed
    canonical value is never masked by a legacy one (fail closed)."""
    if key in mapping:
        return mapping[key]
    return mapping[legacy_key] if legacy_key in mapping else default


def workstream_archived(workstream: str, tasks: Collection[Mapping[str, Any]]) -> bool:
    """Whether ``workstream`` is archived: it has at least one worker Card (``WORKER_PROFILE``, with an id) and every
    one is ``archived``. Unassigned holds and other assignees never count; no Card or a partial archive is not."""
    statuses = [t.get("status") for t in tasks
                if t.get("assignee") == WORKER_PROFILE and t.get("id") and isinstance(t.get("workstream"), str)
                and str(t["workstream"]).strip() == workstream]
    return bool(statuses) and all(status == "archived" for status in statuses)


def mechanical_check_failed_flags(receipt: Mapping[Any, Any]) -> list[str]:
    """Sorted Mechanical Checks boolean sub-flags (`MECHANICAL_CHECK_BOOL_FLAGS`,
    `LEGACY_MECHANICAL_CHECK_BOOL_FLAGS` or any ``*_ok`` key) whose value is not exactly ``True``.

    Fail closed: ``0``, ``1``, ``"yes"``, ``"true"``, ``[]``, ``{}``, ``False`` and ``None`` all count as failed."""
    return sorted(str(k) for k, v in receipt.items() if _is_mechanical_check_flag(k) and v is not True)


def _is_mechanical_check_flag(key: Any) -> bool:
    return isinstance(key, str) and (
        key in MECHANICAL_CHECK_BOOL_FLAGS or key in LEGACY_MECHANICAL_CHECK_BOOL_FLAGS or key.endswith("_ok"))


def duration_or_none(value: Any) -> Optional[float]:
    """A finite non-negative wall-clock duration in seconds (rounded to milliseconds), else ``None``.

    Total and fail closed: booleans, strings, ``NaN``, infinities, negative numbers and integers too large for a
    float (e.g. a JSON ``10**400``) are never durations; never raises."""
    if type(value) not in (int, float) or value < 0:
        return None
    try:
        seconds = float(value)
    except OverflowError:
        return None
    return round(seconds, 3) + 0.0 if math.isfinite(seconds) else None


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").removesuffix("+00:00") + "Z"


def now_iso() -> str:
    return iso(datetime.now(timezone.utc))


def parse_iso(value: str) -> datetime:
    """Parse ISO-8601 as an aware UTC datetime; ``ValueError`` for anything unrepresentable."""
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        # Offsets at 0001-01-01 / 9999-12-31 fall outside datetime's range once shifted to UTC.
        return dt.astimezone(timezone.utc)
    except OverflowError:
        raise ValueError(f"timestamp {value!r} is out of range in UTC") from None


def timeout_or_none(value: Any) -> Optional[int]:
    """A positive integer timeout in seconds, else ``None`` (booleans and floats are rejected, not coerced)."""
    return value if type(value) is int and value > 0 else None


def is_utf8_text(value: Any) -> bool:
    """A ``str`` that encodes to UTF-8: no unpaired UTF-16 surrogate (e.g. ``"\\ud800"`` from a JSON escape)."""
    if type(value) is str:
        if value.isascii():
            return True
    elif not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def is_public_hook_name(value: Any) -> bool:
    """A display-safe hook name: non-empty, unpadded, printable UTF-8 text that never looks like a filesystem path.

    Fail closed: control and format characters, unpaired surrogates, ``/``, ``\\`` and ``..`` are rejected, so a
    POSIX or Windows filesystem path never reaches the Decision Trail or the Card projection."""
    return (is_utf8_text(value) and value != "" and value == value.strip() and value.isprintable()
            and not any(marker in value for marker in ("/", "\\", "..")))


def json_value(value: Any) -> Any:
    if isinstance(value, str):
        return value if is_utf8_text(value) else value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Mapping):
        return {k: json_value(v) for k, v in value.items() if not isinstance(k, str) or is_utf8_text(k)}
    if isinstance(value, (list, tuple)):
        return [json_value(v) for v in value]
    return value


def scrub_public(value: Any) -> Any:
    """Keep the proof-facing JSON contract, including non-string keys and finite numbers."""
    data = json_value(value)
    if isinstance(data, dict) and isinstance(checks := data.get("mechanical_checks"), dict) and RETIRED_FLAG in json.dumps(checks):
        # Its name goes, its result stays: a failing one still fails the receipt.
        named = {HOLDOUT_REDACTED if k == RETIRED_FLAG else k: [HOLDOUT_REDACTED if x == RETIRED_FLAG else x for x in v] if isinstance(v, list) else v
                 for k, v in checks.items()}
        data = {**data, "mechanical_checks": named}
    if isinstance(data, dict) and any(not isinstance(key, str) for key in data):
        public = for_record({k: v for k, v in data.items() if isinstance(k, str)})
        return {**public, **{k: scrub_public(v) for k, v in data.items() if not isinstance(k, str)}}
    return for_record(data)


PATH_TOKEN_RE = re.compile(r"[^\s'\"`()<>\[\]{},;]+")


def _strings(value: Any) -> Iterator[str]:
    """Every string key and value at any depth of JSON-decoded ``value`` (iterative, so depth never overflows)."""
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            yield current
        elif isinstance(current, Mapping):
            stack += [part for pair in current.items() for part in pair]
        elif isinstance(current, (list, tuple)):
            stack += current


def _readings(text: str) -> frozenset[str]:
    """The nonempty casefolded readings a restricted name is matched on: raw, `fold_text` and `fold_text_plain` (so a
    zero-width, full-width or ANSI-formatted spelling on either side still matches); used only for matching."""
    if text.isascii() and text.isprintable():  # all three readings are the casefold
        return frozenset({text.strip().casefold()} - {""})
    raw = (text, fold_text(text), fold_text_plain(text))
    return frozenset(r.strip().casefold() for r in raw) - {""}


def _name_readings(name: str) -> frozenset[str]:
    """`_readings` of a restricted basename, none when it is only controls or invisible characters (e.g. the ESC an
    ANSI sequence leaves at a token boundary), which would otherwise match unrelated text."""
    return _readings(name) if fold_text(name).strip() else frozenset()


def hidden_names(item: Any, restricted_names: Any) -> Optional[frozenset[str]]:
    """Every casefolded reading (`_readings`) of the basenames text from ``item`` must never show: ``restricted_names``
    (the restricted scenario files) plus the last segment of every holdout path anywhere in ``item``; ``None``
    (withhold everything) when ``restricted_names`` is not a list of strings (an unreadable listing)."""
    if not isinstance(restricted_names, (list, tuple, set, frozenset)) \
            or not all(isinstance(n, str) for n in restricted_names):
        return None
    names = {r for n in restricted_names for r in _name_readings(n)}
    for token in (t for text in _strings(item) for r in _readings(text) for t in PATH_TOKEN_RE.findall(r)):
        if contains_holdout_reference(token):
            names |= _name_readings(re.split(r"[/\\]", token.rstrip("/\\.:!?"))[-1])
    return frozenset(n for n in names if not contains_holdout_reference(n))


def names_any(text: str, names: Collection[str]) -> bool:
    """Match lane identifiers even when the rest of the text is unavailable."""
    return bool(names) and any(name in reading for reading in _readings(text) for name in names)


# --- gate-loosening vocabulary -------------------------------------------------------------------

_TOKEN_SEP_RE = re.compile(r"[\s\-]+")


def norm_token_text(text: str) -> str:
    # "skip test", "skip-test" and "skip_test" all name the same gate change.
    low = text.lower()
    if low.isascii() and low.replace("_", "").isalnum():  # an identifier: no separator run to collapse
        return low
    return _TOKEN_SEP_RE.sub("_", low)


def scrub_loosening_hints(why: str, fallback: str) -> str:
    """Drop clauses that merely *mention* a gate-loosening knob (e.g. a refusal's override hint).

    Keep refusal hints out of summaries. Only structured evidence identifies a real override.
    """
    tokens = [norm_token_text(t) for t in GATE_LOOSENING_TOKENS]
    clauses = re.split(r"\s*;\s*|,\s+or\s+", why)
    kept = [c for c in clauses if c and not any(t in norm_token_text(c) for t in tokens)]
    return "; ".join(kept) or fallback


class StateUnknown(Exception):
    """``state_unknown``: a store (the board or the Decision Trail) or a Workstream's history cannot be established, so
    nothing was created or decided. Every surface renders it as ``{ok: false, workstream, blocked_by: "state_unknown",
    error}``; the stores raise it themselves, as their own failure type (`store_kanban.CardStateUnknown`, a refused
    Card, and `trail.common.TrailUnavailable`, a ``sqlite3.OperationalError``)."""

    blocked_by = "state_unknown"

    def __init__(self, message: str, workstream: Optional[str] = None) -> None:
        super().__init__(message if message.startswith("state_unknown") else f"state_unknown: {message}")
        self.workstream = workstream
