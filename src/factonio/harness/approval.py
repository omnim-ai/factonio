"""Owner approval of a Repository's auto-executed `.factonio/` commands, pinned by a canonical SHA-256 digest.

Pure core: `extract_harness_commands` (the 6 auto-executed command sources, never metadata), the canonical
`compute_harness_command_digest`, `evaluate_approval_match` and the grant set of one Repository key (`entry_grants`,
`select_grant`, `plan_grant`): every approved digest coexists, each authorizing only its own commands. Thin shell:
the grants per Repository key in ``<HERMES_HOME>/plugin-data/factonio/harness_approvals.json`` (outside every git
repository; locked, atomic fsync + replace), the read-only `git show` reader for ``--ref`` approvals, the owner-only
`approve_harness` and the fail-closed `require_harness_approved` / `enforce_harness_approval` guards that run before
any Doctor command, hook, `mutation_proof`, sensitivity probe, read-only probe command, ``setup_command`` or schema-v3
``setup_steps`` executes. `find_worktree_owner` maps a registered checkout or one of its listed Worktrees to the
registered Repository (pure decision: `resolve_worktree_owner`), so a Worktree always runs under ``repo:<slug>``.

Deliberately imports only `config`, `git_cli`, `registries` (to canonicalize hook ``report`` configs) and
`harness.markdown` (never `harness.runtime` / `harness.schema`) so it stays more stable than every harness module
that depends on it.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shlex
import stat
import tempfile
import threading
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Collection, Iterable, Iterator, Mapping, Optional

try:  # POSIX cross-process advisory locking; absent on Windows.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback (in-process lock only)
    fcntl = None  # type: ignore[assignment]

from ..config.config import PLUGIN_ID, get_repo, get_root_hermes_home_path, in_worker_context, list_repos
from ..foundation.git_cli import GIT_LOCATION_ENV_VARS, NO_LAZY_FETCH, clean_git_env, run_git_ro
from ..foundation.registries import pack_dep_trees, token_stack_ids, validate_report_config
from ..foundation.vocabulary import is_v3_plus_manifest
from .markdown import effective_hooks_and_phases, split_sections

APPROVAL_SCHEMA_VERSION = 1  # part of every pinned digest: never bump for a store layout change
# Layout of `APPROVALS_FILE` (v1: one record per key; v2: ``{"grants": [...]}`` per key, v1 records still read).
STORE_VERSION = 2
APPROVALS_FILE = "harness_approvals.json"
# `harness.schema` owns these names; they are repeated here to keep this module off the schema dependency.
_HARNESS_JSON_REL = ".factonio/harness.json"
_VERIFY_MD_REL = ".factonio/verify.md"
_DIGEST_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_GRANT_TEXT_FIELDS = ("approved_at", "actor", "ref", "commit")
_ACTORS = ("cli", "human")
_ABSENT_ERRNOS = (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP)
COMMAND_SOURCES = ("setup_command", "doctor", "hooks", "mutation_proofs", "sensitivity_probes", "read_only_probe_commands")
# Schema-v3 executable fields, digested only for a v3 manifest (or one declaring any of them), so every v2 digest
# stays byte-for-byte the 6-source digest.
V3_COMMAND_SOURCES = ("setup_steps", "cache_env", "runtime")
OWNER_ONLY_ERROR = ("Harness approval is owner-only: run `hermes factonio harness approve` outside the factonio worker "
                    "profile and outside any Kanban worker run (HERMES_KANBAN_TASK).")


class HarnessApprovalError(PermissionError, ValueError):
    """The owner has not approved (or has revoked) the exact `.factonio/` commands that were about to run."""


class HarnessOwnerOnlyError(HarnessApprovalError):
    """A worker profile or Kanban worker run tried to approve or revoke (every surface maps it to "forbidden")."""


# --- pure core --------------------------------------------------------------------------------------------------


def _stripped(command: Any) -> Any:
    """A hook / proof / probe string command as `harness.schema.validate_command` runs it (stripped); argv lists
    stay verbatim. Doctor and read-only probe commands run raw, so they are never stripped."""
    return command.strip() if isinstance(command, str) else command


def _commands_of(items: Any, key: str) -> list[Any]:
    """Stripped ``item[key]`` of every dict item carrying it (manifest order)."""
    if not isinstance(items, list):
        return []
    return [_stripped(item[key]) for item in items if isinstance(item, dict) and key in item]


def _mutation_proofs(hooks: list[dict[str, Any]]) -> list[Any]:
    return _commands_of([h.get("mutation_proof") for h in hooks], "command")


def _read_only_probe_commands(feature_map: Any) -> list[Any]:
    """Every string command of every ``read_only: true`` feature (exactly what `run_read_only_probes` executes)."""
    if not isinstance(feature_map, list):
        return []
    out: list[Any] = []
    for feat in feature_map:
        if isinstance(feat, dict) and feat.get("read_only") is True and isinstance(feat.get("commands"), list):
            out.extend(c for c in feat["commands"] if isinstance(c, str))
    return out


def declares_v3_execution(manifest: Any) -> bool:
    """Whether ``manifest`` is schema v3+ (`is_v3_plus_manifest`) or declares any `V3_COMMAND_SOURCES` field."""
    if not isinstance(manifest, dict):
        return False
    return is_v3_plus_manifest(manifest) or any(key in manifest for key in V3_COMMAND_SOURCES)


def dep_cache_identity(manifest: Any) -> Any:
    """The approval identity of a manifest's raw ``dep_cache``: ``None`` when absent or ``null``; with ``trees``
    omitted, ``{"declared": raw, "default_trees": ...}`` naming the Stack Pack default trees its ``stack`` tokens
    select, so editing ``stack`` alone cannot switch a cached installer on without re-approval; else the raw value."""
    raw = manifest.get("dep_cache") if isinstance(manifest, dict) else None
    if not isinstance(raw, dict) or "trees" in raw:
        return raw
    stack = manifest.get("stack") if isinstance(manifest, dict) else None
    tokens = [t for t in stack if isinstance(t, str)] if isinstance(stack, list) else []
    return {"declared": raw, "default_trees": pack_dep_trees(token_stack_ids(tokens))}


def hook_report_entry(hook: dict[str, Any]) -> dict[str, Any]:
    """The approval identity ``{"hook": name, "command": command, "report": ...}`` of a hook declaring ``report``:
    its (stripped) command and canonical config (`registries.validate_report_config`, defaults filled), or
    ``{"invalid": raw}`` when it does not validate."""
    raw = hook["report"]
    try:
        report: Any = validate_report_config(raw, hook_kind=str(hook.get("kind") or "custom")).to_dict()
    except ValueError:
        report = {"invalid": raw}
    return {"hook": str(hook.get("name") or "").strip(), "command": _stripped(hook.get("command")), "report": report}


def hook_report_entries(hooks: Any) -> list[dict[str, Any]]:
    """`hook_report_entry` of every dict hook declaring ``report`` (manifest order)."""
    items = hooks if isinstance(hooks, list) else []
    return [hook_report_entry(h) for h in items if isinstance(h, dict) and "report" in h]


def hook_flake_runs_entry(hook: dict[str, Any]) -> dict[str, Any]:
    """The approval identity ``{"hook": name, "command": command, "flake_runs": n}`` of a hook declaring
    ``flake_runs``: its (stripped) command and the raw declared count."""
    return {"hook": str(hook.get("name") or "").strip(), "command": _stripped(hook.get("command")),
            "flake_runs": hook["flake_runs"]}


def hook_flake_runs(hooks: Any) -> list[dict[str, Any]]:
    """`hook_flake_runs_entry` of every dict hook declaring ``flake_runs`` (manifest order)."""
    items = hooks if isinstance(hooks, list) else []
    return [hook_flake_runs_entry(h) for h in items if isinstance(h, dict) and "flake_runs" in h]


def hook_batch_member(hook: dict[str, Any]) -> dict[str, Any]:
    """What ``hook``'s name stands for in a batch plan: its raw name, (stripped) command and ``optional`` flag."""
    return {"hook": hook.get("name"), "command": _stripped(hook.get("command")),
            "optional": hook.get("optional", False)}


def hook_batch_plan(manifest: Any, hooks: Iterable[Any]) -> dict[str, Any]:
    """The approval identity of a manifest declaring ``hook_batches``: that raw value and the `hook_batch_member` of
    every declared hook (manifest order); ``{}`` for a manifest without the key."""
    if not isinstance(manifest, dict) or "hook_batches" not in manifest:
        return {}
    return {"hook_batches": manifest["hook_batches"],
            "hook_batch_members": [hook_batch_member(h) for h in hooks if isinstance(h, dict)]}


def hook_resource_entry(hook: dict[str, Any]) -> dict[str, Any]:
    """The approval identity ``{"hook": name, "command": command, "resource": request}`` of a hook declaring
    ``resource``: its (stripped) command and the raw request, never this host's capacity."""
    return {"hook": str(hook.get("name") or "").strip(), "command": _stripped(hook.get("command")),
            "resource": hook["resource"]}


def hook_resources(hooks: Any) -> list[dict[str, Any]]:
    """`hook_resource_entry` of every dict hook declaring ``resource`` (manifest order)."""
    items = hooks if isinstance(hooks, list) else []
    return [hook_resource_entry(h) for h in items if isinstance(h, dict) and "resource" in h]


def publish_preview_entry(source: Any) -> dict[str, Any]:
    """The approval identity ``{"publish_preview": raw}`` of a manifest (or an `extract_harness_commands` result)
    declaring the recipe, ``{}`` without the key. Raw, so an omitted default and an explicit one differ; always
    wrapped, so approving a recipe never approves its argvs as hook, setup or probe commands."""
    if not isinstance(source, dict) or "publish_preview" not in source:
        return {}
    return {"publish_preview": source["publish_preview"]}


def extract_harness_commands(manifest: Optional[dict[str, Any]], verify_md_text: Optional[str] = None
                             ) -> dict[str, Any]:
    """The 6 auto-executed command sources of a harness: ``setup_command``, Doctor (``phases.doctor``), every hook
    ``command``, every ``mutation_proof.command``, every sensitivity probe ``command`` / ``negative_command`` pair
    and every ``read_only: true`` feature command; a v3 manifest (`declares_v3_execution`) adds its raw
    ``setup_steps``, ``cache_env`` and ``runtime`` (``None`` when absent; v3 validation accepts only their
    canonical form, so raw is normalized) plus its `dep_cache_identity` (only when declared and not ``null``, so a
    ``dep_cache``-free digest is unchanged), so editing any of them invalidates the approval; when any hook declares a
    ``report``, ``hook_reports`` adds each one's `hook_report_entry` (absent otherwise, so a report-free digest is
    unchanged), and likewise ``hook_flake_runs`` each `hook_flake_runs_entry` and
    ``hook_resources`` each `hook_resource_entry`; a declared ``gap_waivers`` adds its
    raw value (absent otherwise), so adding, editing or removing a waiver needs re-approval, and a declared
    ``hook_batches`` adds its `hook_batch_plan` (never an executable command) and a declared ``publish_preview`` its
    `publish_preview_entry`. Hooks and Doctor follow the same per-field harness.json /
    verify.md fallback as discovery (``verify_md_text`` None = no verify.md). Metadata (``sync_commit``,
    ``base_commit``, ``generated_at``, ``paths``, ``scenarios``, ``bounds``, ``discovered_surfaces``, Launch / Drive /
    Evidence / Cleanup prose, ...) is never part of the result."""
    raw = manifest if isinstance(manifest, dict) else None
    sections = split_sections(verify_md_text) if isinstance(verify_md_text, str) else None
    hooks, phases = effective_hooks_and_phases(raw, sections)
    data = raw or {}
    probes = data.get("sensitivity_probes")
    v3 = {key: data.get(key) for key in V3_COMMAND_SOURCES} if declares_v3_execution(raw) else {}
    reports, flake_runs = hook_report_entries(hooks), hook_flake_runs(hooks)
    resources = hook_resources(hooks)
    dep_cache = dep_cache_identity(data) if declares_v3_execution(raw) else None
    return {
        "setup_command": data.get("setup_command"),
        "doctor": list(phases.get("doctor") or []),
        "hooks": _commands_of(hooks, "command"),
        "mutation_proofs": _mutation_proofs(hooks),
        "sensitivity_probes": [{"command": _stripped(p.get("command")),
                                "negative_command": _stripped(p.get("negative_command"))}
                               for p in (probes if isinstance(probes, list) else []) if isinstance(p, dict)],
        "read_only_probe_commands": _read_only_probe_commands(data.get("feature_map")),
        **v3,
        **({"dep_cache": dep_cache} if dep_cache is not None else {}),
        **({"hook_reports": reports} if reports else {}),
        **({"hook_flake_runs": flake_runs} if flake_runs else {}),
        **({"hook_resources": resources} if resources else {}),
        **({"gap_waivers": data["gap_waivers"]} if "gap_waivers" in data else {}),
        **hook_batch_plan(data, hooks),
        **publish_preview_entry(data),
    }


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def compute_harness_command_digest(manifest: Optional[dict[str, Any]], verify_md_text: Optional[str] = None
                                   ) -> tuple[str, dict[str, Any]]:
    """``(sha256_hex, commands)`` over the canonical JSON of `extract_harness_commands` (sorted keys, compact
    separators, ASCII), so the digest only moves when an auto-executed command does."""
    commands = extract_harness_commands(manifest, verify_md_text)
    return commands_digest(commands), commands


def commands_digest(commands: dict[str, Any]) -> str:
    """The digest of an `extract_harness_commands` result (`compute_harness_command_digest`)."""
    payload = _canonical({"schema_version": APPROVAL_SCHEMA_VERSION, **commands})
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def command_key(command: Any) -> str:
    """Canonical identity of one command exactly as it executes (raw string, whitespace included, or argv list; the
    two never collide), so ``echo ok \\ `` and ``echo ok \\`` are different commands."""
    return _canonical(command)


def approved_command_keys(commands: Any) -> frozenset[str]:
    """`command_key` of every command in an `extract_harness_commands` result (``frozenset()`` when malformed)."""
    return frozenset(command_key(c) for c in flatten_commands(commands))


def flatten_commands(commands: Any) -> list[Any]:
    """Every command of an `extract_harness_commands` result, in source order (``[]`` when malformed)."""
    if not isinstance(commands, dict):
        return []
    flat: list[Any] = [commands.get("setup_command")] if commands.get("setup_command") is not None else []
    for key in ("doctor", "hooks", "mutation_proofs", "read_only_probe_commands"):
        flat.extend(commands.get(key) or [])
    for probe in commands.get("sensitivity_probes") or []:
        if isinstance(probe, dict):
            flat.extend([probe.get("command"), probe.get("negative_command")])
    flat.extend(v3_required_entries(commands.get("setup_steps"), commands.get("cache_env"), commands.get("runtime"),
                                    dep_cache=commands.get("dep_cache")))
    flat.extend(commands.get("hook_reports") or [])
    flat.extend(commands.get("hook_flake_runs") or [])
    flat.extend(commands.get("hook_resources") or [])
    preview = publish_preview_entry(commands)
    return [*flat, preview] if preview else flat


def v3_required_entries(setup_steps: Any = None, cache_env: Any = None, runtime: Any = None, *,
                        dep_cache: Any = None) -> list[Any]:
    """The approval identities of schema-v3 executable fields: each ``{cwd, argv}`` setup step as is, and the
    ``cache_env`` / ``runtime`` / ``dep_cache`` values wrapped as ``{"cache_env": ...}`` / ``{"runtime": ...}`` /
    ``{"dep_cache": ...}`` (``None`` = absent)."""
    steps = list(setup_steps) if isinstance(setup_steps, list) else []
    return [*steps, *([{"cache_env": cache_env}] if cache_env is not None else []),
            *([{"runtime": runtime}] if runtime is not None else []),
            *([{"dep_cache": dep_cache}] if dep_cache is not None else [])]


def _omitted_gate_hooks(commands: Any, hooks: Optional[Iterable[Any]], source: str, key: str) -> list[str]:
    """Names of the ``hooks`` about to run that declare no ``key`` although the approved ``commands``
    (`extract_harness_commands`) gate that hook on one in ``source``: same name, or a command that every approved
    hook running it gates with one."""
    gating = [e for e in (commands.get(source) if isinstance(commands, dict) else None) or [] if isinstance(e, dict)]
    if hooks is None or not gating:
        return []
    names = {e.get("hook") for e in gating}
    totals = Counter(command_key(c) for c in commands.get("hooks") or [])
    gated = Counter(command_key(e.get("command")) for e in gating)
    always = {k for k, count in gated.items() if count == totals[k]}
    return [str(h.get("name")) for h in hooks if isinstance(h, dict) and key not in h and (
        str(h.get("name") or "").strip() in names or command_key(_stripped(h.get("command"))) in always)]


def omitted_report_hooks(commands: Any, hooks: Optional[Iterable[Any]]) -> list[str]:
    """`_omitted_gate_hooks` for ``report``: running such a copy would skip the approved report gate."""
    return _omitted_gate_hooks(commands, hooks, "hook_reports", "report")


def omitted_flake_hooks(commands: Any, hooks: Optional[Iterable[Any]]) -> list[str]:
    """`_omitted_gate_hooks` for ``flake_runs``: running such a copy would skip the approved flake detection."""
    return _omitted_gate_hooks(commands, hooks, "hook_flake_runs", "flake_runs")


def batch_plan_mismatch(commands: Any, hooks: Optional[Iterable[Any]], batch_plan: Optional[dict[str, Any]]
                        ) -> Optional[str]:
    """Why the approved ``commands`` do not cover the batch plan about to run, else None: ``batch_plan`` (the
    `hook_batch_plan` of the discovered manifest; ``None`` = not checked) differs from the approved one, or a hook of
    ``hooks`` is not the command and ``optional`` flag its name has in the approved plan."""
    source = commands if isinstance(commands, dict) else {}
    approved = {key: source[key] for key in ("hook_batches", "hook_batch_members") if key in source}
    if batch_plan is not None and _canonical(batch_plan) != _canonical(approved):
        return "the hook_batches plan changed since the owner approved it"
    if not approved or hooks is None:
        return None
    members = {_canonical(member) for member in approved.get("hook_batch_members") or []}
    foreign = [str(h.get("name")) for h in hooks if isinstance(h, dict)
               and _canonical(hook_batch_member(h)) not in members]
    return f"hook(s) {', '.join(map(repr, foreign))} differ from the approved hook_batches plan" if foreign else None


def omitted_resource_hooks(commands: Any, hooks: Optional[Iterable[Any]]) -> list[str]:
    """`_omitted_gate_hooks` for ``resource``: running such a copy would bypass the approved host resource limit."""
    return _omitted_gate_hooks(commands, hooks, "hook_resources", "resource")


def evaluate_approval_match(live_digest: str, record: Any, *, required_commands: Optional[Iterable[Any]] = None,
                            hooks: Optional[Iterable[Any]] = None, cache_env: Optional[tuple[Any]] = None,
                            batch_plan: Optional[dict[str, Any]] = None) -> tuple[bool, Optional[str]]:
    """``(approved, reason)``: ``record`` must carry a well-formed digest equal to ``live_digest``, the raw
    ``cache_env`` (when given as ``(value,)``; ``None`` = absent) must equal the approved one exactly, every one of
    ``required_commands`` (when given) must belong to the approved command set, no hook of ``hooks`` may drop
    the ``report`` / ``flake_runs`` / ``resource`` its approved form declares (`omitted_report_hooks` /
    `omitted_flake_hooks` / `omitted_resource_hooks`), and ``hooks`` / ``batch_plan`` must match the approved batch
    plan (`batch_plan_mismatch`)."""
    digest = record.get("digest") if isinstance(record, dict) else None
    if not isinstance(digest, str) or not _DIGEST_RE.match(digest):
        return False, "no owner approval is recorded"
    if digest != live_digest:
        return False, f"the commands changed since the owner approved digest {digest[:12]}"
    commands = record.get("commands") if isinstance(record.get("commands"), dict) else {}
    if cache_env is not None and command_key(cache_env[0]) != command_key(commands.get("cache_env")):
        return False, "the cache_env changed since the owner approved it"
    if required_commands is not None:
        approved = approved_command_keys(record.get("commands"))
        missing = [c for c in required_commands if command_key(c) not in approved]
        if missing:
            return False, f"{len(missing)} command(s) to run are not in the approved command set"
    for key, omitted_hooks in (("report", omitted_report_hooks), ("flake_runs", omitted_flake_hooks),
                               ("resource", omitted_resource_hooks)):
        omitted = omitted_hooks(record.get("commands"), hooks)
        if omitted:
            return False, f"hook(s) {', '.join(map(repr, omitted))} omit the `{key}` their approved form declares"
    mismatch = batch_plan_mismatch(record.get("commands"), hooks, batch_plan)
    return mismatch is None, mismatch


def required_commands(*, doctor_commands: Optional[Iterable[Any]] = None,
                      hooks: Optional[Iterable[Any]] = None, read_only_probe_commands: Optional[Iterable[Any]] = None,
                      setup_command: Any = None, extra_commands: Optional[Iterable[Any]] = None,
                      setup_steps: Any = None, cache_env: Any = None, runtime: Any = None,
                      dep_cache: Any = None) -> Optional[list[Any]]:
    """Every command an entrypoint is about to run (hook dicts contribute their ``command`` and, when they declare
    one, their `hook_report_entry` / `hook_flake_runs_entry` / `hook_resource_entry`; v3 ``setup_steps`` / ``cache_env`` / ``runtime`` /
    ``dep_cache`` their `v3_required_entries`), or None when the caller named none (a digest-only check)."""
    v3 = v3_required_entries(setup_steps, cache_env, runtime, dep_cache=dep_cache)
    hook_list = list(hooks) if hooks is not None else None
    # Hooks always run through `validate_command` (stripped), exactly like their approved form.
    groups = (doctor_commands, [*(_stripped(h.get("command")) for h in hook_list if isinstance(h, dict)),
                                *hook_report_entries(hook_list), *hook_flake_runs(hook_list), *hook_resources(hook_list)]
              if hook_list is not None else None,
              read_only_probe_commands, [setup_command] if setup_command is not None else None, extra_commands,
              v3 or None)
    if all(g is None for g in groups):
        return None
    return [c for g in groups if g is not None for c in g]


def active_runtime_entries(manifest: Any, runtime: Any = None) -> list[Any]:
    """The ``{"runtime": ...}`` approval identity of the runtime a v3 ``manifest`` declares (``[]`` for a v2 /
    runtime-less manifest or when the caller already named ``runtime``), so every entrypoint that runs anything
    also requires its active runtime to be approved."""
    if runtime is not None or not declares_v3_execution(manifest) or manifest.get("runtime") is None:
        return []
    return v3_required_entries(runtime=manifest["runtime"])


def valid_grant(record: Any) -> bool:
    """Whether ``record`` is a consistent grant: a well-formed digest its own ``commands`` reproduce and text-or-null
    provenance (``approved_at``, ``actor``, ``ref`` and the ``commit`` `read_harness_at_ref` resolved)."""
    if not isinstance(record, dict) or not isinstance(record.get("commands"), dict):
        return False
    digest = record.get("digest")
    if not isinstance(digest, str) or not _DIGEST_RE.match(digest) or commands_digest(record["commands"]) != digest:
        return False
    return all(isinstance(record.get(key), (str, type(None))) for key in _GRANT_TEXT_FIELDS)


def entry_grants(entry: Any) -> Optional[list[dict[str, Any]]]:
    """The grants of one present Repository entry in grant order: a v1 record is a singleton grant, a v2 entry is
    exactly ``{"grants": [...]}``. None when malformed (including an explicit ``null``), inconsistent or pinning a (digest, commit) twice:
    such an entry confers no trust and is never overwritten."""
    if isinstance(entry, dict) and "grants" not in entry:
        return [dict(entry)] if valid_grant(entry) else None
    grants = entry.get("grants") if isinstance(entry, dict) and set(entry) == {"grants"} else None
    if not isinstance(grants, list) or not grants or not all(valid_grant(g) for g in grants):
        return None
    pins = {(g["digest"], g.get("commit")) for g in grants}
    return [dict(g) for g in grants] if len(pins) == len(grants) else None


def select_grant(grants: list[dict[str, Any]], digest: Optional[str]) -> Optional[dict[str, Any]]:
    """The latest grant of ``digest`` (the only one that may authorize it), else the latest grant (comparison only,
    never a match), else None."""
    matching = [g for g in grants if g.get("digest") == digest] or grants
    return matching[-1] if matching else None


def grant_digests(grants: Iterable[dict[str, Any]]) -> list[str]:
    """The sorted unique digests of ``grants``."""
    return sorted({str(g["digest"]) for g in grants})


def plan_grant(grants: list[dict[str, Any]], record: dict[str, Any]
               ) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """``(approval_change, resulting grants, persisted grant)`` of granting ``record``: ``added`` (new digest),
    ``extended`` (a new explicit commit of an approved digest) or ``unchanged`` (already granted; a live approval of
    an approved digest pins nothing new). A grant never replaces another; the persisted grant is ``record`` when
    appended, else the existing grant it duplicates (the pinned commit, or `select_grant` of a live approval)."""
    same = [g for g in grants if g["digest"] == record["digest"]]
    pinned = [g for g in same if g.get("commit") == record["commit"]] if record.get("commit") is not None else same
    if pinned:
        return "unchanged", grants, pinned[-1]
    return ("extended" if same else "added"), [*grants, record], record


NOT_A_REGISTERED_WORKTREE = "not a Worktree of a registered Repository"
# ``(registered entry, checkout realpath, its common-dir realpath, realpaths its `git worktree list` names)``
OwnerCandidate = tuple[dict[str, Any], str, str, Collection[str]]


def listed_worktree_paths(listing: str) -> list[str]:
    """The ``worktree <path>`` attribute of every record of a ``git worktree list --porcelain -z`` listing."""
    return [field[len("worktree "):] for field in listing.split("\0") if field.startswith("worktree ")]


def resolve_worktree_owner(toplevel: str, common_dir: str, candidates: Iterable[OwnerCandidate]
                           ) -> tuple[dict[str, Any], str]:
    """``(registered entry, worktree root)`` for the realpaths of ``git rev-parse --show-toplevel --git-common-dir``
    run in a path: exactly one registered Repository must share ``common_dir`` and either be checked out at
    ``toplevel`` or list it as a Worktree. Paths compare as exact realpath strings (never case-folded), so the
    shell resolves ``/private/var`` and symlinks first; anything else raises `ValueError`."""
    owners = {str(entry.get("slug")): entry for entry, checkout, common, listed in candidates
              if common == common_dir and (toplevel == checkout or toplevel in listed)}
    if len(owners) != 1:
        why = "" if not owners else f" (it matches {len(owners)} registered Repositories)"
        raise ValueError(f"{toplevel!r} is {NOT_A_REGISTERED_WORKTREE}{why}; nothing was run")
    return next(iter(owners.values())), toplevel


# --- thin I/O shell ---------------------------------------------------------------------------------------------


GIT_BOUNDARY_ERROR = ("Harness approval store must reside outside any git repository: an ancestor of "
                      "<HERMES_HOME>/plugin-data/factonio (or of its symlink target) contains .git, so repository "
                      "content could supply approvals. Move HERMES_HOME outside every checkout; nothing was read, "
                      "written or executed.")


def _has_git_entry(directory: Path) -> bool:
    """Whether ``directory`` holds a ``.git`` file or directory (an unreadable ancestor fails closed)."""
    try:
        os.lstat(directory / ".git")
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return False
        raise HarnessApprovalError(f"cannot verify that the harness approval store lies outside every git "
                                   f"repository ({type(exc).__name__} on an ancestor); refusing to trust it") from exc
    return True


def require_outside_git(path: Path) -> Path:
    """``path`` unchanged once neither its lexical nor its symlink-resolved location has an ancestor directory holding
    ``.git``; otherwise `HarnessApprovalError` (checked before every store or lock read and write)."""
    lexical = Path(os.path.abspath(path.expanduser()))
    try:
        resolved = lexical.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise HarnessApprovalError(f"cannot resolve the harness approval store ({type(exc).__name__}); refusing to "
                                   "trust it") from exc
    for start in dict.fromkeys((lexical, resolved)):
        if any(_has_git_entry(ancestor) for ancestor in start.parents):
            raise HarnessApprovalError(GIT_BOUNDARY_ERROR)
    return path


def approvals_store_path() -> Path:
    """The approvals store, validated to lie outside every git repository (`require_outside_git`)."""
    return require_outside_git(get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / APPROVALS_FILE)


_STORE_THREAD_LOCK = threading.RLock()
_STORE_LOCK_STATE = threading.local()


@contextlib.contextmanager
def approval_store_lock() -> Iterator[None]:
    """Re-entrant in-process lock plus an exclusive ``fcntl.flock`` on the sibling ``harness_approvals.json.lock``,
    serializing read-modify-write transactions across threads and processes."""
    with _STORE_THREAD_LOCK:
        depth = getattr(_STORE_LOCK_STATE, "depth", 0)
        if depth > 0:
            _STORE_LOCK_STATE.depth = depth + 1
            try:
                yield
            finally:
                _STORE_LOCK_STATE.depth -= 1
            return
        lock_path = approvals_store_path().with_name(APPROVALS_FILE + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            _STORE_LOCK_STATE.depth = 1
            try:
                yield
            finally:
                _STORE_LOCK_STATE.depth = 0
        finally:
            os.close(fd)  # closing the only descriptor releases the flock


def _load_store(*, strict: bool, raise_unreadable: bool = False) -> dict[str, Any]:
    """The raw ``approvals`` mapping; a missing store is empty. A corrupt or unsupported store reads as empty (nothing
    approved), and ``strict`` (writers) refuses it instead of silently overwriting it; ``raise_unreadable`` re-raises
    an access `OSError` (a projection reports the store unavailable)."""
    path = approvals_store_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        if raise_unreadable and isinstance(exc, OSError):
            raise
        if strict:
            raise ValueError(f"{APPROVALS_FILE} is unreadable or corrupt ({type(exc).__name__}); fix or remove it "
                             "and re-approve") from exc
        return {}
    # An absent store_version is a v1 store; an explicit null is unsupported, never read as absent.
    version = data.get("store_version", 1) if isinstance(data, dict) else 1
    if not (type(version) is int and 1 <= version <= STORE_VERSION):
        if strict:
            raise ValueError(f"{APPROVALS_FILE} has an unsupported store_version; nothing was written")
        return {}
    approvals: Any = data.get("approvals") if isinstance(data, dict) else None
    problem = _container_problem(data, approvals)
    if problem is None:
        return dict(approvals)
    if strict:
        raise ValueError(f"{APPROVALS_FILE} {problem}")
    return {}


def _container_problem(data: Any, approvals: Any) -> Optional[str]:
    """Why a supported-version store's ``approvals`` cannot be read, else None: it must be an object, and an explicitly
    v1 store holds only singleton records (a v2 ``grants`` container contradicts its tag)."""
    if not isinstance(approvals, dict):
        return "has no approvals object; fix or remove it and re-approve"
    if data.get("store_version") == 1 and any(isinstance(e, dict) and "grants" in e for e in approvals.values()):
        return "is a v1 store holding v2 grants; nothing was written"
    return None


def _write_store(approvals: dict[str, Any]) -> None:
    path = approvals_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"store_version": STORE_VERSION, "approvals": approvals}, indent=2,
                         sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=f".{APPROVALS_FILE}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def load_approval_grants(approval_key: str) -> list[dict[str, Any]]:
    """Every valid grant of ``approval_key`` in grant order (read-only; ``[]`` when absent, malformed or the store is
    unreadable)."""
    approvals = _load_store(strict=False)
    return (entry_grants(approvals[approval_key]) if approval_key in approvals else None) or []


def load_approval_record(approval_key: str, digest: Optional[str] = None) -> Optional[dict[str, Any]]:
    """`select_grant` of ``approval_key`` for ``digest`` (read-only; None when nothing valid is granted)."""
    return select_grant(load_approval_grants(approval_key), digest)


def load_approval_snapshot() -> dict[str, list[dict[str, Any]]]:
    """Every key's valid grants from one store read (read-only): a missing or corrupt store is empty and a malformed
    key has none; an inaccessible store raises `OSError`."""
    return {str(key): entry_grants(entry) or [] for key, entry in _load_store(strict=False,
                                                                            raise_unreadable=True).items()}


def _registered(spec: str) -> Optional[dict[str, Any]]:
    try:
        entry = get_repo(spec)
    except Exception:  # an unreadable registry means "not registered", never a crash
        return None
    return entry if isinstance(entry, dict) and entry.get("slug") else None


def _resolved(path: Path) -> Path:
    try:
        return path.expanduser().resolve()
    except (OSError, RuntimeError):
        return path.expanduser().absolute()


def _slug_for_path(path: Path) -> Optional[str]:
    try:
        repos = list_repos()
    except Exception:  # an unreadable registry means "not registered", never a crash
        return None
    for slug, info in sorted(repos.items()):
        raw = info.get("path") if isinstance(info, dict) else None
        if isinstance(raw, str) and raw.strip() and _resolved(Path(raw)) == path:
            return str(slug)
    return None


def _linked_worktree_slug(path: Path) -> Optional[str]:
    """The slug of the one registered Repository listing ``path`` itself as a Worktree (`find_worktree_owner`; a
    subdirectory never matches), else None."""
    if not path.is_dir():
        return None
    try:
        entry, root = find_worktree_owner(path)
    except ValueError:
        return None
    return str(entry["slug"]) if str(root) == str(path) else None


def resolve_approval_key(repo_spec_or_path: Any) -> str:
    """``repo:<slug>`` for a registered Repository (slug, ``owner/repo``, its canonical checkout path or one of its
    listed linked Worktree roots), else ``path:<resolved path>``."""
    spec = str(repo_spec_or_path or "").strip()
    if not spec:
        raise ValueError("repo is required (registered slug, 'owner/repo', or a local path)")
    entry = _registered(spec)
    if entry is not None:
        return f"repo:{entry['slug']}"
    path = _resolved(Path(spec))
    slug = _slug_for_path(path) or _linked_worktree_slug(path)
    return f"repo:{slug}" if slug else f"path:{path}"


def _git_stdout(cwd: str, args: list[str]) -> Optional[str]:
    """Stdout of a read-only git probe in ``cwd`` (inherited `GIT_LOCATION_ENV_VARS` stripped, so it reads ``cwd``),
    else None."""
    env = clean_git_env() if GIT_LOCATION_ENV_VARS.intersection(os.environ) else None
    proc = run_git_ro(args, cwd=cwd, text=False, capture_errors=True, env=env)
    return os.fsdecode(proc.stdout) if proc.returncode == 0 and isinstance(proc.stdout, bytes) else None


def _toplevel_and_common_dir(cwd: str) -> Optional[tuple[str, str]]:
    """Realpaths of ``git rev-parse --path-format=absolute --show-toplevel --git-common-dir`` in ``cwd`` (None when
    git fails or a path holds a newline)."""
    out = _git_stdout(cwd, ["rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"])
    lines = out[:-1].split("\n") if out and out.endswith("\n") else []
    return (os.path.realpath(lines[0]), os.path.realpath(lines[1])) if len(lines) == 2 else None


def find_worktree_owner(path: str | Path) -> tuple[dict[str, Any], Path]:
    """`resolve_worktree_owner` of ``path`` over every registered checkout sharing its git common dir (read-only
    git probes only); ``ValueError`` when ``path`` is not the registered checkout or one of its listed Worktrees."""
    spec = os.path.expanduser(str(path or "").strip())
    facts = _toplevel_and_common_dir(spec) if spec and os.path.isdir(spec) else None
    if facts is None:
        raise ValueError(f"{spec!r} is not a git work tree, so it is {NOT_A_REGISTERED_WORKTREE}; nothing was run")
    try:
        repos = list_repos()
    except Exception:  # an unreadable registry means "not registered", never a crash
        repos = {}
    candidates: list[OwnerCandidate] = []
    for slug, info in sorted(repos.items()):
        raw = info.get("path") if isinstance(info, dict) else None
        checkout = os.path.realpath(os.path.expanduser(raw)) if isinstance(raw, str) and raw.strip() else ""
        theirs = _toplevel_and_common_dir(checkout) if checkout and os.path.isdir(checkout) else None
        if theirs is None or theirs[1] != facts[1]:
            continue
        listing = _git_stdout(checkout, ["worktree", "list", "--porcelain", "-z"]) or ""
        listed = [os.path.realpath(p) for p in listed_worktree_paths(listing)]
        candidates.append(({**info, "slug": str(slug)}, checkout, theirs[1], listed))
    entry, root = resolve_worktree_owner(*facts, candidates)
    return entry, Path(root)


def _resolve_target(repo_spec: Any) -> tuple[Path, str, str]:
    """``(checkout, approval_key, repo label)`` of a registered Repository or an existing local directory."""
    spec = str(repo_spec or "").strip()
    entry = _registered(spec) if spec else None
    if entry is not None and entry.get("path"):
        path = _resolved(Path(str(entry["path"])))
        if not path.is_dir():
            raise ValueError(f"Registered repo {spec!r} has no local checkout at {path}")
        return path, f"repo:{entry['slug']}", str(entry.get("repo") or entry["slug"])
    if spec and Path(spec).expanduser().is_dir():
        return _resolved(Path(spec)), resolve_approval_key(spec), _resolved(Path(spec)).name
    raise ValueError(f"Repository {spec!r} is neither registered with Factonio nor an existing local directory.")


def _parse_manifest(text: Optional[str]) -> Optional[dict[str, Any]]:
    """The harness.json object, or None when absent or not a JSON object (discovery then falls back to verify.md)."""
    if text is None:
        return None
    try:
        loaded = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _read_file(path: Path) -> Optional[str]:
    """``path`` decoded as UTF-8; None only when absent or not a regular file, any other `OSError` (e.g. ``EACCES``
    on ``.factonio/``) raises `HarnessApprovalError` identically on Python 3.11 and 3.12+."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return None
        return path.read_bytes().decode("utf-8", errors="replace")
    except OSError as exc:
        if exc.errno in _ABSENT_ERRNOS:
            return None
        raise HarnessApprovalError(f"{path.name} is unreadable ({type(exc).__name__}); refusing to run its "
                                   "commands") from exc


def read_live_harness(repo_path: str | Path) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """``(manifest, verify_md_text)`` of the checkout's `.factonio/` files (None = absent; an unreadable file
    raises `HarnessApprovalError`)."""
    root = Path(repo_path).expanduser()
    md = _read_file(root / _VERIFY_MD_REL)
    return _parse_manifest(_read_file(root / _HARNESS_JSON_REL)), md


def _valid_ref(ref: Any) -> str:
    if not isinstance(ref, str) or not ref.strip() or ref.startswith("-") or ":" in ref \
            or any(ch.isspace() or ch == "\0" for ch in ref):
        raise ValueError(f"ref must be a single git ref or commit (no leading '-', ':' or whitespace); got {ref!r}")
    return ref


def _show(repo_path: Path, commit: str, rel: str, env: Optional[Mapping[str, str]]) -> Optional[str]:
    proc = run_git_ro(["show", "--no-textconv", f"{commit}:{rel}"], cwd=repo_path, text=False, capture_errors=True, env=env)
    if proc.returncode == 0:
        return proc.stdout.decode("utf-8", errors="replace")
    if env is not None:  # nothing was fetched: a missing object must not read as an absent file
        listed = run_git_ro(["ls-tree", "-z", commit, "--", rel], cwd=repo_path, capture_errors=True, env=env)
        if listed.returncode != 0 or listed.stdout:
            raise ValueError(f"{rel} at {commit} is not available in this clone")
    return None


def read_harness_at_ref(repo_path: str | Path, ref: str, *, fetch: bool = True
                        ) -> tuple[Optional[dict[str, Any]], Optional[str], str]:
    """``(manifest, verify_md_text, commit)`` of `.factonio/` committed at ``ref``, read with `git show` (no checkout,
    index or ref is touched). ``ValueError`` when ``ref`` does not name a commit. In a partial clone Git downloads
    missing objects; without ``fetch`` nothing is downloaded or written and a missing object is a ``ValueError``."""
    root = Path(repo_path).expanduser()
    ref = _valid_ref(ref)
    env = None if fetch else {**os.environ, **NO_LAZY_FETCH}
    proc = run_git_ro(["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=root, capture_errors=True, env=env)
    commit = proc.stdout.strip() if proc.returncode == 0 else ""
    if not commit:
        raise ValueError(f"ref {ref!r} does not resolve to a commit in {root}")
    return (_parse_manifest(_show(root, commit, _HARNESS_JSON_REL, env)), _show(root, commit, _VERIFY_MD_REL, env),
            commit)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_approve_args(actor: Any, revoke: bool, ref: Any, expected_digest: Any) -> None:
    if actor not in _ACTORS:
        raise ValueError(f"actor must be one of {', '.join(_ACTORS)}; got {actor!r}")
    if in_worker_context():
        raise HarnessOwnerOnlyError(OWNER_ONLY_ERROR)
    if revoke and (ref is not None or expected_digest is not None):
        raise ValueError("revoke clears every approval of the Repository; it takes no ref or expected_digest")
    if expected_digest is not None and not (isinstance(expected_digest, str) and _DIGEST_RE.match(expected_digest)):
        raise ValueError("expected_digest must be a 64-character lowercase hex SHA-256 digest")


def _store_approval(approval_key: str, record: Optional[dict[str, Any]], *, dry_run: bool = False) -> dict[str, Any]:
    """Under the store lock, merge ``record`` into the latest grants of ``approval_key`` (`plan_grant`) or, with
    ``record`` None, clear all of them; only that key is written, and only when it changes. Returns
    ``{approval_change, previous_digest, approved_digests, revoked_digests}`` plus, for a grant, the persisted grant's
    ``approved_at``; a malformed (or explicit ``null``) key is refused. ``dry_run`` plans the same change from a
    lock-free read (the store is replaced atomically) and writes nothing, not even the lock file."""
    with contextlib.nullcontext() if dry_run else approval_store_lock():
        approvals = _load_store(strict=True)
        grants = entry_grants(approvals[approval_key]) if approval_key in approvals else []
        if grants is None:
            raise ValueError(f"{APPROVALS_FILE} holds a corrupt or unsupported approval for {approval_key}; fix or "
                             "remove it and re-approve (nothing was written)")
        result: list[dict[str, Any]] = []
        provenance: dict[str, Any] = {}
        if record is None:
            change = "revoked" if grants else "unchanged"
            approvals.pop(approval_key, None)
        else:
            change, result, persisted = plan_grant(grants, record)
            approvals[approval_key] = {"grants": result}
            provenance = {"approved_at": persisted.get("approved_at")}
        if change != "unchanged" and not dry_run:
            _write_store(approvals)
    return {"approval_change": change, "previous_digest": grants[-1]["digest"] if grants else None,
            "approved_digests": grant_digests(result),
            "revoked_digests": grant_digests(grants) if record is None else [], **provenance}


def _refuse_linked_worktree(repo_spec: Any, path: Path, key: str) -> None:
    """`ValueError` when ``repo_spec`` names a linked Worktree rather than its registered Repository: approving
    (or revoking) one would rewrite the Repository's approval from a Worktree's live `.factonio/`."""
    kind, _, slug = key.partition(":")
    if kind == "repo" and _registered(str(repo_spec).strip()) is None and _slug_for_path(path) is None:
        raise ValueError(f"{path} is a Worktree of registered Repository {slug}; approve the Repository instead: "
                         f"hermes factonio harness approve {slug}")


def approve_harness(repo_spec: str, *, ref: Optional[str] = None, revoke: bool = False,
                    expected_digest: Optional[str] = None, actor: str = "cli", dry_run: bool = False) -> dict[str, Any]:
    """Owner-only: grant the exact auto-executed `.factonio/` command set (the live checkout, or ``ref`` read via
    `git show` and pinned to its commit) alongside the Repository's other grants, or ``revoke`` all of them. Every actor (``cli`` and the Dashboard's
    ``human``) is refused inside the factonio worker profile or a Kanban worker run; ``expected_digest`` (Dashboard) must equal the digest being
    approved, else nothing is written (``refused``). ``dry_run`` returns the same result plus ``dry_run: True`` and
    writes nothing (the owner-only refusal still applies); with ``ref`` it is refused before anything is resolved or
    read, since reading a committed ref can fetch objects (a partial clone's promisor) on any Git version."""
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be a boolean")
    _validate_approve_args(actor, revoke, ref, expected_digest)
    if dry_run and ref is not None:
        raise HarnessApprovalError("a preview of a committed ref (approve --ref --dry-run) is not supported because "
                                   "reading it can fetch objects into the clone; preview the checkout with `approve --dry-run` (no --ref), "
                                   "or run a real `approve --ref` (nothing was read, fetched or written)")
    path, key, label = _resolve_target(repo_spec)
    _refuse_linked_worktree(repo_spec, path, key)
    base = {"repo": label, "repo_path": str(path), "approval_key": key, "actor": actor,
            **({"dry_run": True} if dry_run else {})}
    if revoke:
        return {**base, "ok": True, "approved": False, "revoked": True, "approved_digest": None,
                **_store_approval(key, None, dry_run=dry_run)}
    manifest, md, commit = read_harness_at_ref(path, ref) if ref is not None else (*read_live_harness(path), None)
    if manifest is None and md is None:
        raise ValueError(f"No {_VERIFY_MD_REL} or {_HARNESS_JSON_REL} to approve"
                         + (f" at {ref}" if ref is not None else ""))
    digest, commands = compute_harness_command_digest(manifest, md)
    out = {**base, "digest": digest, "commands": commands, "ref": ref, "commit": commit}
    if expected_digest is not None and expected_digest != digest:
        return {**out, "ok": False, "approved": False, "refused": True,
                "error": "expected_digest does not match the harness commands; review the current list and retry"}
    record = {"digest": digest, "commands": commands, "approved_at": _now_iso(), "actor": actor, "ref": ref,
              "commit": commit}
    change = _store_approval(key, record, dry_run=dry_run)
    return {**out, "ok": True, "approved": True, "revoked": False, "approved_digest": digest, **change}


def get_harness_approval_status(repo_spec: str) -> dict[str, Any]:
    """Read-only: the live digest and command list vs the grant of that digest (else the latest grant, for
    comparison) and every approved digest (nothing is written or run)."""
    path, key, label = _resolve_target(repo_spec)
    manifest, md = read_live_harness(path)
    digest, commands = compute_harness_command_digest(manifest, md)
    grants = load_approval_grants(key)
    record = select_grant(grants, digest) or {}
    approved, reason = evaluate_approval_match(digest, record)
    return {
        "ok": True, "repo": label, "repo_path": str(path), "approval_key": key,
        "present": manifest is not None or md is not None, "live_digest": digest, "commands": commands,
        "approved": approved, "reason": reason, "approved_digest": record.get("digest"),
        "approved_commands": record.get("commands"), "approved_at": record.get("approved_at"),
        "approved_by": record.get("actor"), "approved_ref": record.get("ref"),
        "approved_digests": grant_digests(grants),
    }


def approval_error(approval_key: str, live_digest: str, reason: Optional[str]) -> str:
    """The refusal naming the owner's exact approve target: the slug of a ``repo:<slug>`` key, the path of a
    ``path:<path>`` key (shell-quoted)."""
    kind, _, name = approval_key.partition(":")
    target = shlex.quote(name) if kind in ("repo", "path") and name else "<repo>"
    return (f"Harness commands are not approved by the owner ({reason or 'not approved'}; key {approval_key}, live "
            f"digest {live_digest[:12]}): nothing was executed. Review the command list, then run `hermes factonio "
            f"harness approve {target}` as the owner (outside the factonio worker profile) or approve it in the "
            "Dashboard.")


def require_harness_approved(
    repo_path: str | Path, *, approval_key: Optional[str] = None, manifest: Optional[dict[str, Any]] = None,
    verify_md_text: Optional[str] = None, doctor_commands: Optional[Iterable[Any]] = None,
    hooks: Optional[Iterable[Any]] = None, read_only_probe_commands: Optional[Iterable[Any]] = None, setup_command: Any = None,
    extra_commands: Optional[Iterable[Any]] = None,
    snapshot: Optional[tuple[Optional[dict[str, Any]], Optional[str]]] = None,
    setup_steps: Any = None, cache_env: Any = None, runtime: Any = None, dep_cache: Any = None,
    batch_plan: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Fail-closed approval verdict before any repository command runs: the live digest of ``manifest`` /
    ``verify_md_text`` (default: the checkout's `.factonio/` files) must be granted under
    ``approval_key`` (default `resolve_approval_key(repo_path)`), and every command about to run must be in the
    approved set. ``snapshot`` is the exact ``(manifest, verify_md_text)`` a caller already discovered: the digest
    is then computed from it (``None`` halves included) and `.factonio/` is never re-read, so the approved plan is
    the one that runs. ``batch_plan`` is the `hook_batch_plan` of the manifest the caller schedules ``hooks`` from,
    which must be the approved one. Nothing to run is trivially approved. Read-only."""
    key = approval_key or resolve_approval_key(repo_path)
    hooks = list(hooks) if hooks is not None else None
    required = required_commands(doctor_commands=doctor_commands, hooks=hooks, read_only_probe_commands=read_only_probe_commands,
                                 setup_command=setup_command, extra_commands=extra_commands, setup_steps=setup_steps,
                                 cache_env=cache_env, runtime=runtime, dep_cache=dep_cache)
    if required is not None and not required:
        return {"approved": True, "approval_key": key, "live_digest": None, "approved_digest": None,
                "commands": None, "error": None}
    if snapshot is not None:
        manifest, verify_md_text = snapshot
    elif manifest is None and verify_md_text is None:
        manifest, verify_md_text = read_live_harness(repo_path)
    digest, _ = compute_harness_command_digest(manifest, verify_md_text)
    record = load_approval_record(key, digest) or {}
    if required is not None:
        required = [*required, *active_runtime_entries(manifest, runtime)]
    approved, reason = evaluate_approval_match(digest, record, required_commands=required, hooks=hooks,
                                               batch_plan=batch_plan)
    return {"approved": approved, "approval_key": key, "live_digest": digest,
            "approved_digest": record.get("digest"), "commands": record.get("commands") if approved else None,
            "error": None if approved else approval_error(key, digest, reason)}


def enforce_harness_approval(repo_path: str | Path, *, approval: Optional[dict[str, Any]] = None,
                             **kwargs: Any) -> dict[str, Any]:
    """`require_harness_approved`, raising `HarnessApprovalError` unless approved. A caller that already holds an
    approved verdict passes it as ``approval``: only its command set is re-checked against the commands to run, and
    a passed raw ``cache_env`` (``None`` = absent) must equal the approved one exactly, so adding, changing, nulling
    or removing it after approval fails closed, as does a passed ``batch_plan`` other than the approved one."""
    if approval is None:
        verdict = require_harness_approved(repo_path, **kwargs)
    else:
        verdict = _recheck(approval, kwargs)
    if verdict["approved"] is not True:
        raise HarnessApprovalError(verdict["error"] or "harness commands are not approved")
    return verdict


def _recheck(approval: dict[str, Any], kwargs: dict[str, Any]) -> dict[str, Any]:
    required = required_commands(**{k: kwargs.get(k) for k in ("doctor_commands", "hooks", "read_only_probe_commands",
                                                               "setup_command", "extra_commands", "setup_steps",
                                                               "cache_env", "runtime", "dep_cache")})
    if approval.get("approved") is not True or (required is not None and not required):
        return approval
    record = {"digest": approval.get("approved_digest"), "commands": approval.get("commands")}
    ok, reason = evaluate_approval_match(str(approval.get("live_digest")), record, required_commands=required,
                                         hooks=kwargs.get("hooks"), batch_plan=kwargs.get("batch_plan"),
                                         cache_env=(kwargs["cache_env"],) if "cache_env" in kwargs else None)
    if ok:
        return approval
    key, digest = str(approval.get("approval_key")), str(approval.get("live_digest"))
    return {**approval, "approved": False, "error": approval_error(key, digest, reason)}
