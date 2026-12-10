"""Factonio settings, phase model slots, and per-repository configuration."""

from __future__ import annotations

import contextlib
import copy
import os
import re
import stat
import tempfile
import threading
import unicodedata
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

try:  # POSIX cross-process advisory locking; absent on Windows.
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback (in-process lock only)
    _fcntl = None  # type: ignore[assignment]

from ..foundation.store_kanban import get_hermes_home_path as get_hermes_home_path  # re-export
from ..foundation.store_kanban import get_root_hermes_home_path as get_root_hermes_home_path  # re-export
from ..foundation.validators import is_local_only_entry, normalize_repo, safe_workstream_dirname
from ..foundation.validators import single_line as single_line  # re-export
from ..foundation.vocabulary import (  # re-exports: canonical vocabularies live in `vocabulary`
    DESIGN_APPROVAL_POLICIES as DESIGN_APPROVAL_POLICIES,
    DESIGN_PROVIDERS as DESIGN_PROVIDERS,
    GATE_VERIFY_ON_CI_POLICIES as GATE_VERIFY_ON_CI_POLICIES,
    LEGACY_DESIGN_PROVIDERS as LEGACY_DESIGN_PROVIDERS,
    MERGE_METHODS as MERGE_METHODS,
    MERGE_POLICIES as MERGE_POLICIES,
    OPT_IN_PHASES as OPT_IN_PHASES,
    OVERLAP_REBASE_POLICIES as OVERLAP_REBASE_POLICIES,
    PHASES as PHASES,
    PLUGIN_ID as PLUGIN_ID,
    PUBLISH_POLICIES as PUBLISH_POLICIES,
    RIGOR_LEVELS as RIGOR_LEVELS,
    ROUTER_PROVIDERS,
    VENDOR_ALIASES,
    WORKER_PROFILE as WORKER_PROFILE,
    WORKSTREAM_MODES as WORKSTREAM_MODES,
    normalize_phase,
    normalize_verify_subphase_keys,
)

AUX_TASK_SPECS: tuple[dict[str, str], ...] = (
    {
        "key": "factonio_define",
        "phase": "define",
        "display_name": "Factonio: Define",
        "description": "Repository exploration, Specification, Acceptance Contract and Unit DAG authoring, bug root-cause diagnosis, and hidden Holdouts.",
    },
    {
        "key": "factonio_design",
        "phase": "design",
        "display_name": "Factonio: Design",
        "description": "Optional UI/UX Design Phase before Build: supervises interactive Claude Design (/design) or generates pure-Hermes HTML/CSS prototypes.",
    },
    {
        "key": "factonio_build",
        "phase": "build",
        "display_name": "Factonio: Build",
        "description": "Scoped code and tests for one Unit, PR creation, and bounded Retries inside an isolated Worktree.",
    },
    {
        "key": "factonio_verify",
        "phase": "verify",
        "display_name": "Factonio: Verify",
        "description": "Independent Code Check and Behavior Check for each Unit (pick a different model/provider from Build).",
    },
    {
        "key": "factonio_watchdog",
        "phase": "watchdog",
        "display_name": "Factonio: Watchdog",
        "description": "Optional low-cost Watchdog model for ambiguous stall triage when deterministic tick checks flag a stuck Card.",
    },
    {
        "key": "factonio_summary",
        "phase": "summary",
        "display_name": "Factonio: Summary",
        "description": "Optional, off until configured: low-cost model for human-readable Workstream, Unit and Card names and plain-English attention summaries.",
    },
)

DEFAULT_SETTINGS: dict[str, Any] = {
    "repos_root": "~/dev",
    "max_concurrent_workers": 4,
    "default_merge_policy": "ask",
    "default_merge_method": "squash",
    "default_publish_policy": "ask",
    "default_max_retries": 3,
    "design_provider": "hermes",
    "design_approval": "ask",
    "watchdog_interval_minutes": 5,
    "stale_heartbeat_minutes": 20,
    "initial_progress_minutes": 10,
    "blocked_reminder_minutes": 45,
    "default_rigor": "standard",
    "default_gate_verify_on_ci": "auto",
    "default_overlap_rebase_policy": "strict",
    "verify_panel": [],
    "repos": {},
}

DEFAULT_STALE_HEARTBEAT_MINUTES = 20
# First-tick silent-start check: a freshly started card should show a real side effect quickly.
DEFAULT_INITIAL_PROGRESS_MINUTES = 10

# Per-phase stale thresholds: verification cards are short-lived, design cards legitimately idle longer.
PHASE_STALE_HEARTBEAT_MINUTES: dict[str, int] = {
    "verify-code": 10,
    "verify-behavior": 15,
    "define": 20,
    "build": 25,
    "design": 30,
}
# Historical card phase -> canonical GLOSSARY.md `PHASE_STALE_HEARTBEAT_MINUTES` key.
_STALE_PHASE_ALIASES: dict[str, str] = {"implement": "build", "verify-diff": "verify-code", "verify-blackbox": "verify-behavior"}
_STALE_LEGACY_KEYS: dict[str, str] = {canon: legacy for legacy, canon in _STALE_PHASE_ALIASES.items()}


def _positive_minutes(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return None
    return minutes if minutes > 0 else None


def resolve_stale_heartbeat_minutes(
    phase: Optional[str],
    *,
    stale_heartbeat_minutes: Optional[int] = None,
    phase_overrides: Optional[Mapping[str, Any]] = None,
) -> int:
    """Return the effective stale threshold (minutes) for a card phase.

    Historical names read as their canonical keys (``implement`` -> ``build``, ``verify-diff`` -> ``verify-code``,
    ``verify-blackbox`` -> ``verify-behavior``).

    - ``phase_overrides[<canonical>]`` then ``phase_overrides[<legacy>]`` (a positive int) wins outright.
    - Otherwise the phase default applies (``DEFAULT_STALE_HEARTBEAT_MINUTES`` for unknown phases).
    - A global ``stale_heartbeat_minutes`` above the default acts as a floor; below the default it
      acts as a cap; ``None`` or exactly the default leaves phase defaults untouched.
    """
    key = str(phase or "").strip().lower()
    key = _STALE_PHASE_ALIASES.get(key, key)
    if isinstance(phase_overrides, Mapping):
        for override_key in (key, _STALE_LEGACY_KEYS.get(key, key)):
            override = _positive_minutes(phase_overrides.get(override_key))
            if override is not None:
                return override

    base = PHASE_STALE_HEARTBEAT_MINUTES.get(key, DEFAULT_STALE_HEARTBEAT_MINUTES)
    configured = _positive_minutes(stale_heartbeat_minutes)
    if configured is None or configured == DEFAULT_STALE_HEARTBEAT_MINUTES:
        return base
    if configured > DEFAULT_STALE_HEARTBEAT_MINUTES:
        return max(base, configured)
    return min(base, configured)


def resolve_initial_progress_minutes(
    phase: Optional[str],
    *,
    initial_progress_minutes: Any = None,
    stale_heartbeat_minutes: Optional[int] = None,
    phase_overrides: Optional[Mapping[str, Any]] = None,
) -> Optional[int]:
    """Return the silent-start window (minutes) for a card phase, or ``None`` when disabled.

    An explicit ``initial_progress_minutes <= 0`` opts out. Otherwise the positive value (default
    ``DEFAULT_INITIAL_PROGRESS_MINUTES``) is capped at the phase stale threshold, so the early
    check never fires later than the full ``stale_running`` / ``no_side_effects`` check.
    """
    if initial_progress_minutes is not None and not isinstance(initial_progress_minutes, bool):
        try:
            if int(initial_progress_minutes) <= 0:
                return None
        except (TypeError, ValueError):
            pass
    window = _positive_minutes(initial_progress_minutes) or DEFAULT_INITIAL_PROGRESS_MINUTES
    threshold = resolve_stale_heartbeat_minutes(
        phase, stale_heartbeat_minutes=stale_heartbeat_minutes, phase_overrides=phase_overrides
    )
    return min(window, threshold)


def run_data_dir(workstream: str) -> Path:
    """Durable plugin-owned run directory holding `spec.md` and `holdout/`."""
    path = get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "runs" / safe_workstream_dirname(workstream)
    path.mkdir(parents=True, exist_ok=True)
    return path


def spec_file_path(workstream: str) -> Path:
    return run_data_dir(workstream) / "spec.md"


def acceptance_file_path(workstream: str) -> Path:
    """Public acceptance contract for Black-Box cards (Goals, Acceptance Criteria, Non-goals, Verification)."""
    return run_data_dir(workstream) / "acceptance.md"


def holdout_dir_path(workstream: str) -> Path:
    path = run_data_dir(workstream) / "holdout"
    path.mkdir(parents=True, exist_ok=True)
    return path


def repro_dir_path(workstream: str) -> Path:
    """Bug-mode failing regression test artifacts (`runs/<workstream>/repro/`); never created eagerly.

    Disjoint from `holdout/`: Implementation and Diff Check may read it, Black-Box Check may not.
    """
    return run_data_dir(workstream) / "repro"


def design_dir_path(workstream: str) -> Path:
    path = run_data_dir(workstream) / "design"
    path.mkdir(parents=True, exist_ok=True)
    return path


def investigation_report_path(workstream: str) -> Path:
    """Output path of a read-only `investigate` workstream's forensic report."""
    return run_data_dir(workstream) / "investigation.md"


def load_settings(*, use_root: bool = False) -> dict[str, Any]:
    """Load Factonio settings merged with defaults.

    When running inside the dedicated ``factonio`` worker profile, callers can pass
    ``use_root=True`` (or fall back automatically) so workers see the orchestrator's
    registered repositories and defaults stored in the root profile's config.yaml.
    """
    from hermes_cli.config import load_config_readonly

    raw_settings: dict[str, Any] = {}
    if use_root:
        root_cfg_path = get_root_hermes_home_path() / "config.yaml"
        raw_settings = _read_plugin_settings_from_file(root_cfg_path)
    else:
        try:
            cfg = load_config_readonly() or {}
            entry = ((cfg.get("plugins") or {}).get("entries") or {}).get(PLUGIN_ID) or {}
            settings = entry.get("settings")
            if isinstance(settings, dict):
                raw_settings = copy.deepcopy(settings)
        except Exception:
            raw_settings = {}
        if not raw_settings:
            root_cfg_path = get_root_hermes_home_path() / "config.yaml"
            raw_settings = _read_plugin_settings_from_file(root_cfg_path)

    merged = copy.deepcopy(DEFAULT_SETTINGS)
    for key, value in raw_settings.items():
        if key == "repos" and isinstance(value, dict):
            merged["repos"] = copy.deepcopy(value)
        elif value is not None:
            merged[key] = value
    return merged


def _read_plugin_settings_from_file(config_path: Path) -> dict[str, Any]:
    return read_plugin_settings_strict(config_path) or {}


def read_plugin_settings_strict(config_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """Raw Factonio plugin settings from ``config_path`` (default: root ``config.yaml``), strictly read-only.

    ``{}`` when the file is absent or has no Factonio settings; ``None`` when it is present but
    unreadable, not UTF-8, not valid YAML, or a level on the ``plugins.entries.factonio.settings``
    path is not a mapping, so callers can fail closed instead of silently using defaults.
    """
    path = Path(config_path) if config_path is not None else get_root_hermes_home_path() / "config.yaml"
    if not os.path.lexists(path):
        return {}
    try:
        from hermes_yaml import safe_load

        text = path.read_text(encoding="utf-8")
    except (ImportError, OSError, UnicodeDecodeError):
        return None
    try:
        node: Any = safe_load(text)
    except Exception:  # YAMLError is not public plugin API; safe constructors also raise ValueError
        return None
    if node is None:
        return {}
    for key in ("plugins", "entries", PLUGIN_ID, "settings"):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
        if node is None:
            return {}
    return copy.deepcopy(node) if isinstance(node, dict) else None


_UNSET: Any = object()


def _strict_positive_int(value: Any) -> Optional[int]:
    return value if type(value) is int and value >= 1 else None


def resolve_default_max_retries() -> Optional[int]:
    """Global Retry limit from the root config.yaml (read-only), fail closed.

    ``settings.default_max_retries`` wins over the historical persisted ``default_max_fix_rounds``; an explicitly
    present key is authoritative (an invalid value never falls back to the other alias). An absent file
    or both keys omitted yields the documented default; a corrupt or unreadable file, or an explicit
    invalid value (``null``, bool, non-int, ``<= 0``), yields ``None``.
    """
    raw = read_plugin_settings_strict()
    if raw is None:
        return None
    for key in ("default_max_retries", "default_max_fix_rounds"):
        if key in raw:
            return _strict_positive_int(raw[key])
    return int(DEFAULT_SETTINGS["default_max_retries"])


def resolve_repo_max_retries(repo: Optional[Mapping[str, Any]], *, default_max: Any = _UNSET) -> Optional[int]:
    """Per-repo Retry limit: ``repo.max_retries`` > historical ``repo.max_fix_rounds`` > ``default_max`` (else the global).

    A present key is authoritative: ``null`` / bool / non-int / ``<= 0`` fails closed to ``None``.
    """
    if isinstance(repo, Mapping):
        for key in ("max_retries", "max_fix_rounds"):
            if key in repo:
                return _strict_positive_int(repo[key])
    fallback = resolve_default_max_retries() if default_max is _UNSET else default_max
    return _strict_positive_int(fallback)


def _repos_store_path() -> Path:
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "repos.json"


def repos_store_path() -> Path:
    """Location of the ``repos.json`` registry (never created by a read)."""
    return _repos_store_path()


def _read_repos_store() -> dict[str, dict[str, Any]]:
    """The durable ``repos.json`` registry (``{}`` when absent). An existing but unreadable, non-JSON or non-object
    store raises ``ValueError`` (fail closed) so a read-modify-write can never replace it with an empty registry."""
    import json

    path = _repos_store_path()
    if not os.path.lexists(path):
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"repository registry {path.name} is unreadable or not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError(f"repository registry {path.name} must contain a JSON object")
    return dict(data)


_REPOS_STORE_THREAD_LOCK = threading.RLock()
_REPOS_STORE_LOCK_STATE = threading.local()


def _repos_store_lock_path() -> Path:
    return _repos_store_path().with_name("repos.json.lock")


@contextlib.contextmanager
def repos_store_lock() -> Iterator[None]:
    """Serialize repository-store read-modify-write transactions.

    Acquires an in-process re-entrant lock plus an exclusive ``fcntl.flock`` on a sibling
    ``repos.json.lock`` file so writers in other threads *and* other processes are
    serialized. Re-entrant within the same thread: nested acquisitions reuse the outer
    lock (the lockfile is opened once per outermost acquisition so each holder has its
    own open file description, which is what makes ``flock`` exclude across processes).
    """
    with _REPOS_STORE_THREAD_LOCK:
        depth = getattr(_REPOS_STORE_LOCK_STATE, "depth", 0)
        if depth > 0:
            _REPOS_STORE_LOCK_STATE.depth = depth + 1
            try:
                yield
            finally:
                _REPOS_STORE_LOCK_STATE.depth -= 1
            return

        lock_path = _repos_store_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if _fcntl is not None:
                _fcntl.flock(fd, _fcntl.LOCK_EX)
            _REPOS_STORE_LOCK_STATE.depth = 1
            try:
                yield
            finally:
                _REPOS_STORE_LOCK_STATE.depth = 0
                if _fcntl is not None:
                    _fcntl.flock(fd, _fcntl.LOCK_UN)
        finally:
            os.close(fd)


_SPAWN_THREAD_LOCKS: dict[str, threading.Lock] = {}
_SPAWN_THREAD_LOCKS_GUARD = threading.Lock()


@contextlib.contextmanager
def kanban_spawn_lock(kanban_db: Path) -> Iterator[None]:
    """Serialize guarded card spawns on one board across threads and processes (not re-entrant).

    An in-process lock per board plus an exclusive ``fcntl.flock`` on the sibling
    ``<kanban.db>.factonio-spawn.lock``; never creates or opens ``kanban.db`` itself.
    """
    lock_path = kanban_db.with_name(kanban_db.name + ".factonio-spawn.lock")
    key = str(lock_path)
    with _SPAWN_THREAD_LOCKS_GUARD:
        thread_lock = _SPAWN_THREAD_LOCKS.setdefault(key, threading.Lock())
    with thread_lock:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(key, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o644)
        try:
            if _fcntl is not None:
                _fcntl.flock(fd, _fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # closing the only descriptor releases the flock


def save_repos_store(repos: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Persist registered repositories to durable plugin-data/factonio/repos.json.

    Writes go to a unique temporary file in the same directory (fsynced) which then
    atomically replaces ``repos.json``; the whole write runs under ``repos_store_lock()``
    (re-entrant, so callers already holding the lock for a read-modify-write are fine).
    """
    import json

    payload = json.dumps(dict(repos), indent=2, sort_keys=True)
    with repos_store_lock():
        path = _repos_store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=".repos.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = fh.name
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)
        return _read_repos_store()


_SETTINGS_THREAD_LOCK = threading.RLock()
_SETTINGS_LOCK_STATE = threading.local()


def _settings_target(config_path: Optional[Path] = None) -> Path:
    """The canonical ``config.yaml`` that ``save_settings`` writes (a symlinked file is written through).

    Always fully resolved so every spelling of one file (relative, ``./`` aliases, symlinked
    parents) maps to one ``settings_lock`` key; otherwise nested holders deadlock on the flock.
    """
    target = Path(config_path) if config_path is not None else get_root_hermes_home_path() / "config.yaml"
    return target.expanduser().resolve()


@contextlib.contextmanager
def settings_lock(config_path: Optional[Path] = None) -> Iterator[None]:
    """Serialize ``config.yaml`` read-modify-write transactions, like ``repos_store_lock()``.

    In-process re-entrant lock plus an exclusive ``fcntl.flock`` on the sibling
    ``<config.yaml>.lock`` of the resolved target, so other threads and processes are excluded.
    Re-entrant per thread and per lockfile: nested holders of the same lock reuse the outer flock.
    """
    lock_path = _settings_target(config_path)
    lock_path = lock_path.with_name(lock_path.name + ".lock")
    key = str(lock_path)
    with _SETTINGS_THREAD_LOCK:
        held: dict[str, int] = getattr(_SETTINGS_LOCK_STATE, "held", None) or {}
        _SETTINGS_LOCK_STATE.held = held
        if held.get(key, 0) > 0:
            held[key] += 1
            try:
                yield
            finally:
                held[key] -= 1
            return

        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(key, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if _fcntl is not None:
                _fcntl.flock(fd, _fcntl.LOCK_EX)
            held[key] = 1
            try:
                yield
            finally:
                held.pop(key, None)
                if _fcntl is not None:
                    _fcntl.flock(fd, _fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _atomic_write_text(target: Path, text: str, *, prefix: str) -> None:
    """Write ``text`` to a fsynced sibling temp file, then ``os.replace`` it onto ``target``.

    An existing target keeps its permission bits; the temp file is removed on any failure.
    """
    try:
        mode: Optional[int] = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        mode = None
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, prefix=prefix, suffix=".tmp", delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)


def save_settings(updates: Mapping[str, Any], *, config_path: Optional[Path] = None) -> dict[str, Any]:
    """Persist Factonio settings into config.yaml (and durable repos.json for `repos`).

    The read-modify-write runs under ``settings_lock()`` and lands via an atomic, fsynced
    ``os.replace`` so concurrent writers never lose updates or leave a torn ``config.yaml``.
    """
    remaining = dict(updates)
    if "repos" in remaining and isinstance(remaining["repos"], Mapping) and config_path is None:
        save_repos_store(remaining.pop("repos"))
        if not remaining:
            return load_settings(use_root=True)

    with settings_lock(config_path):
        _write_settings(_settings_target(config_path), remaining)
    return load_settings(use_root=config_path is None)


def _write_settings(target: Path, remaining: Mapping[str, Any]) -> None:
    from hermes_yaml import safe_dump, safe_load

    target.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if target.is_file():
        loaded = safe_load(target.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded

    plugins = data.setdefault("plugins", {})
    if not isinstance(plugins, dict):
        plugins = {}
        data["plugins"] = plugins
    entries = plugins.setdefault("entries", {})
    if not isinstance(entries, dict):
        entries = {}
        plugins["entries"] = entries
    entry = entries.setdefault(PLUGIN_ID, {})
    if not isinstance(entry, dict):
        entry = {}
        entries[PLUGIN_ID] = entry
    settings = entry.setdefault("settings", {})
    if not isinstance(settings, dict):
        settings = {}
        entry["settings"] = settings

    for key, value in remaining.items():
        settings[key] = copy.deepcopy(value)

    _atomic_write_text(target, safe_dump(data, sort_keys=False), prefix=".config.")


def list_repos() -> dict[str, dict[str, Any]]:
    """Return registered repositories keyed by slug (config.yaml merged with plugin-data/repos.json).

    Always reads the root profile's settings so worker profiles see the same canonical
    store as the orchestrator. Returned dicts are deep copies, safe for callers to mutate.
    """
    from_cfg = load_settings(use_root=True).get("repos")
    merged: dict[str, dict[str, Any]] = copy.deepcopy(dict(from_cfg)) if isinstance(from_cfg, dict) else {}
    merged.update(copy.deepcopy(_read_repos_store()))
    return merged


def get_repo(slug_or_full: str) -> Optional[dict[str, Any]]:
    """Find a registered repository by slug, owner/repo name, or any spelling `normalize_repo` canonicalizes to it
    (a GitHub URL or a ``.git`` suffix), so every caller resolves one canonical entry."""
    needle = (slug_or_full or "").strip().lower()
    if not needle:
        return None
    repos = list_repos()
    entry = _registered_entry(repos, needle)
    if entry is not None:
        return entry
    try:
        canonical = normalize_repo(needle)[0]
    except ValueError:
        return None
    return _registered_entry(repos, canonical) if canonical != needle else None


def registered_repo_for_path(path: str | os.PathLike[str]) -> Optional[dict[str, Any]]:
    """The one registered entry whose checkout ``path`` canonicalizes (`os.path.realpath`) to ``path`` resolved, with
    its ``slug``. ``None`` when no entry or more than one (ambiguous) matches, or the registry is unreadable: a
    worktree or a subdirectory of a checkout never maps to the checkout's entry."""
    try:
        target = str(Path(path).resolve())
        matches = [{"slug": slug, **info} for slug, info in list_repos().items()
                   if isinstance(info, dict) and isinstance(info.get("path"), str) and info["path"].strip()
                   and os.path.realpath(os.path.expanduser(info["path"])) == target]
    except (OSError, RuntimeError, ValueError):  # unreadable registry, NUL byte or symlink loop: unregistered
        return None
    return matches[0] if len(matches) == 1 else None


def _registered_entry(repos: Mapping[str, Any], needle: str) -> Optional[dict[str, Any]]:
    if needle in repos:
        entry = dict(repos[needle])
        entry.setdefault("slug", needle)
        return entry
    for slug, info in repos.items():
        if not isinstance(info, dict):
            continue
        if str(info.get("repo") or "").strip().lower() == needle:
            entry = dict(info)
            entry.setdefault("slug", slug)
            return entry
    return None


def _profile_default_model(profile_name: str = WORKER_PROFILE) -> tuple[str, str]:
    """Read (provider, model) from a named profile's config.yaml, falling back to root."""
    from hermes_yaml import safe_load

    candidates = [
        get_root_hermes_home_path() / "profiles" / profile_name / "config.yaml",
        get_root_hermes_home_path() / "config.yaml",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = safe_load(path.read_text(encoding="utf-8")) or {}
            model_cfg = data.get("model") if isinstance(data, dict) else None
            if isinstance(model_cfg, dict):
                provider = str(model_cfg.get("provider") or "").strip()
                model = str(model_cfg.get("default") or model_cfg.get("model") or "").strip()
                if model:
                    return provider, model
            elif isinstance(model_cfg, str) and model_cfg.strip():
                return "", model_cfg.strip()
        except Exception:
            continue
    return "", ""


def profile_default_model(profile_name: str = WORKER_PROFILE) -> tuple[str, str]:
    """``(provider, model)`` a phase falls back to without a repo or auxiliary override (``""`` when unset)."""
    return _profile_default_model(profile_name)


REASONING_EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
_EFFORT_KEY = "reasoning_effort"


def normalize_reasoning_effort(value: object) -> Optional[str]:
    """Strict ``reasoning_effort``: ``None``/blank -> ``None`` (unset); a level string -> its ``.strip().lower()``.

    Anything else (unknown strings, bools, numbers, lists, mappings) raises ``ValueError`` naming the accepted levels;
    the offending value is never echoed.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"reasoning_effort must be a string (got {type(value).__name__}); "
                         f"accepted levels: {', '.join(REASONING_EFFORT_LEVELS)}")
    level = value.strip().lower()
    if not level:
        return None
    if level not in REASONING_EFFORT_LEVELS:
        raise ValueError(f"reasoning_effort is not a known level; accepted levels: {', '.join(REASONING_EFFORT_LEVELS)}")
    return level


def _effort_is_set(raw: Any) -> bool:
    return raw is not None and not (isinstance(raw, str) and not raw.strip())


def _effort_is_invalid(raw: Any) -> bool:
    try:
        normalize_reasoning_effort(raw)
    except ValueError:
        return True
    return False


def _resolve_effort_chain(layers: list[tuple[str, str, Any]]) -> dict[str, Any]:
    """First layer ``(source, config_path, raw)`` that sets an effort decides; an invalid value stops the chain."""
    for source, path, raw in layers:
        if not _effort_is_set(raw):
            continue
        try:
            level = normalize_reasoning_effort(raw)
        except ValueError:
            return {"reasoning_effort": None, "reasoning_effort_source": "invalid",
                    "reasoning_effort_warning": f"Ignoring invalid {path} (accepted levels: "
                                                f"{', '.join(REASONING_EFFORT_LEVELS)}); the Card inherits the "
                                                "worker profile's reasoning effort."}
        return {"reasoning_effort": level, "reasoning_effort_source": source, "reasoning_effort_warning": None}
    return {"reasoning_effort": None, "reasoning_effort_source": "unset", "reasoning_effort_warning": None}


def _normalize_aux_slot(cfg: Mapping[str, Any]) -> tuple[str, str, Any]:
    provider = str(cfg.get("provider") or "").strip()
    model = str(cfg.get("model") or "").strip()
    return ("" if provider.lower() == "auto" else provider), model, cfg.get(_EFFORT_KEY)


def _parse_aux_slot_yaml(safe_load: Any, cfg_path: Path, task_key: str) -> tuple[str, str, Any]:
    try:
        data = safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        aux = (data.get("auxiliary") or {}).get(task_key) if isinstance(data, dict) else None
        return _normalize_aux_slot(aux) if isinstance(aux, dict) else ("", "", None)
    except Exception:
        return "", "", None


def _read_aux_slot_from_yaml(task_key: str) -> tuple[str, str, Any]:
    """Direct YAML fallback when auxiliary_task_config isn't hydrated (e.g. cold CLI tests)."""
    from hermes_yaml import safe_load

    cfg_path = get_root_hermes_home_path() / "config.yaml"
    if not cfg_path.is_file():
        return "", "", None
    return _parse_aux_slot_yaml(safe_load, cfg_path, task_key)


def _read_aux_slot(task_key: str) -> tuple[str, str, Any]:
    """Configured ``(provider, model, raw reasoning_effort)`` of ``auxiliary.<task_key>``.

    The active config slot wins when it sets any of the three, else the root YAML slot.
    """
    try:
        from hermes_cli.config import load_config_readonly

        aux = (load_config_readonly() or {}).get("auxiliary")
        slot = aux.get(task_key) if isinstance(aux, dict) else None
        found = _normalize_aux_slot(slot) if isinstance(slot, dict) else ("", "", None)
        if found[0] or found[1] or _effort_is_set(found[2]):
            return found
    except Exception:
        pass
    return _read_aux_slot_from_yaml(task_key)


def _model_override(override: Any) -> Optional[tuple[Optional[str], str]]:
    """``(provider, model)`` from a ``models.<key>`` entry (string or ``{provider, model}``), else ``None``."""
    if isinstance(override, dict) and str(override.get("model") or "").strip():
        return str(override.get("provider") or "").strip() or None, str(override.get("model") or "").strip()
    if isinstance(override, str) and override.strip():
        return None, override.strip()
    return None


def _repo_models_map(repo_slug: str) -> tuple[str, Optional[Mapping[str, Any]]]:
    repo = get_repo(repo_slug)
    models_map = repo.get("models") if repo is not None else None
    if repo is None or not isinstance(models_map, dict):
        return repo_slug, None
    return str(repo.get("slug") or repo_slug), models_map


def _repo_phase_override(
    resolved_slug: str, models_map: Mapping[str, Any], keys: tuple[str, ...], canon_phase: str
) -> Optional[dict[str, Any]]:
    for key in keys:
        found = _model_override(models_map.get(key))
        if found is not None:
            return {"phase": canon_phase, "provider": found[0], "model": found[1],
                    "source": f"repo:{resolved_slug}.models.{key}"}
    return None


def _aux_phase_override(canon_phase: str, slots: list[tuple[str, tuple[str, str, Any]]]) -> Optional[dict[str, Any]]:
    for aux_key, (aux_provider, aux_model, _effort) in slots:
        if aux_model:
            return {"phase": canon_phase, "provider": aux_provider or None, "model": aux_model,
                    "source": f"auxiliary.{aux_key}"}
    return None


def resolve_phase_model(
    phase: str,
    *,
    repo_slug: Optional[str] = None,
    subphase: Optional[str] = None,
) -> dict[str, Any]:
    """Resolve effective provider, model and ``reasoning_effort`` for a Factonio phase (``implement`` reads as ``build``).

    Model resolution order:
    1. Per-repo override (``repos.<slug>.models.<subphase>`` (canonical ``verify_code`` / ``verify_behavior``
       before legacy ``verify_diff`` / ``verify_blackbox``) then ``<phase>`` (``build`` before ``implement``))
    2. Hermes auxiliary task slot (``auxiliary.factonio_<phase>``, ``factonio_build`` before
       ``factonio_implement``) when not ``auto``
    3. Fallback to the ``factonio`` worker profile default model (then root profile); an opt-in phase
       (`OPT_IN_PHASES`, i.e. ``summary``) never falls back and resolves to ``source: "off"`` instead

    ``reasoning_effort`` walks the same layers independently of the model (only mapping repo entries carry it):
    the first layer that sets it decides; an invalid value stops the chain as ``null`` / ``invalid`` + a warning.
    Unknown phases and unknown subphases raise ``ValueError``.
    """
    canon_phase = normalize_phase(phase)
    subphase_keys = normalize_verify_subphase_keys(subphase) if subphase is not None else ()
    phase_keys = ("build", "implement") if canon_phase == "build" else (canon_phase,)
    aux_keys = ("factonio_build", "factonio_implement") if canon_phase == "build" else (f"factonio_{canon_phase}",)

    effort_layers: list[tuple[str, str, Any]] = []
    found = None
    if repo_slug:
        resolved_slug, models_map = _repo_models_map(repo_slug)
        if models_map is not None:
            repo_keys = (*subphase_keys, *phase_keys)
            found = _repo_phase_override(resolved_slug, models_map, repo_keys, canon_phase)
            for key in repo_keys:
                entry = models_map.get(key)
                if isinstance(entry, Mapping):
                    effort_layers.append((f"repo:{resolved_slug}.models.{key}",
                                          f"repos.{resolved_slug}.models.{key}.{_EFFORT_KEY}", entry.get(_EFFORT_KEY)))
    slots = [(aux_key, _read_aux_slot(aux_key)) for aux_key in aux_keys]
    effort_layers += [(f"auxiliary.{key}", f"auxiliary.{key}.{_EFFORT_KEY}", slot[2]) for key, slot in slots]
    effort = _resolve_effort_chain(effort_layers)

    found = found or _aux_phase_override(canon_phase, slots)
    if found is not None:
        return {**found, **effort}
    if canon_phase in OPT_IN_PHASES:
        return {"phase": canon_phase, "provider": None, "model": None, "source": "off", **effort}

    default_provider, default_model = _profile_default_model(WORKER_PROFILE)
    return {
        "phase": canon_phase,
        "provider": default_provider or None,
        "model": default_model or None,
        "source": f"profile:{WORKER_PROFILE}" if default_model else "unset",
        **effort,
    }


def resolve_all_phase_models(*, repo_slug: Optional[str] = None) -> dict[str, dict[str, Any]]:
    """Return resolved model metadata for every Factonio phase."""
    return {phase: resolve_phase_model(phase, repo_slug=repo_slug) for phase in PHASES}


def resolve_explicit_summary_model(repo_slug: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The opt-in ``summary`` model when explicitly configured (``repo:`` or ``auxiliary.``), else ``None``."""
    try:
        info = resolve_phase_model("summary", repo_slug=repo_slug)
    except Exception:
        return None
    source = str(info.get("source") or "")
    if info.get("model") and source.startswith(("repo:", "auxiliary.")):
        return info
    return None


def detect_claude_design_support() -> dict[str, Any]:
    """Report whether the `claude` CLI is on PATH (never inspects vendor credential stores)."""
    import shutil

    claude_bin = shutil.which("claude")
    return {"claude_bin": claude_bin, "available": bool(claude_bin)}


def _resolve_design_effective(configured: str) -> tuple[str, str, Optional[str]]:
    """(effective, reason, claude_bin); probes `claude` only for an explicit ``claude-design``."""
    if configured == "off":
        return "off", "The Design Phase is disabled by design_provider=off.", None
    if configured == "claude-design":
        claude_bin = detect_claude_design_support()["claude_bin"]
        reason = (
            "Claude Code CLI found on PATH."
            if claude_bin
            else "design_provider=claude-design requires the `claude` CLI on PATH."
        )
        return "claude-design", reason, claude_bin
    if configured in LEGACY_DESIGN_PROVIDERS:
        return "hermes", "Legacy design_provider=auto resolves to pure-Hermes prototyping (hermes).", None
    return "hermes", "Configured to use pure-Hermes prototyping.", None


def resolve_design_provider(
    *,
    repo_slug: Optional[str] = None,
    override: Optional[str] = None,
) -> dict[str, Any]:
    """Resolve the effective Design provider and approval policy."""
    settings = load_settings(use_root=True)
    repo = get_repo(repo_slug) if repo_slug else None

    configured = (
        override
        or (repo.get("design_provider") if isinstance(repo, dict) else None)
        or settings.get("design_provider")
        or "hermes"
    )
    configured = str(configured).strip().lower()
    if configured not in DESIGN_PROVIDERS + LEGACY_DESIGN_PROVIDERS:
        raise ValueError(
            f"Unsupported design_provider {configured!r} (expected one of {', '.join(DESIGN_PROVIDERS)})"
        )

    approval = (
        (repo.get("design_approval") if isinstance(repo, dict) else None)
        or settings.get("design_approval")
        or "ask"
    )
    approval = str(approval).strip().lower()
    if approval not in DESIGN_APPROVAL_POLICIES:
        approval = "ask"

    effective, reason, claude_bin = _resolve_design_effective(configured)
    return {
        "configured": configured,
        "effective": effective,
        "approval": approval,
        "claude_available": bool(claude_bin),
        "claude_bin": claude_bin,
        "reason": reason,
    }


def _model_label(info: Mapping[str, Any]) -> str:
    return f"{info['provider']}/{info['model']}" if info.get("provider") else str(info["model"])


def _bare_model_name(model: str) -> str:
    """`openrouter`-style `vendor/model` and Bedrock-style `vendor.model` reduce to the bare model id."""
    tail = model.strip().lower().rsplit("/", 1)[-1]
    head, sep, rest = tail.partition(".")
    if sep and head in _VENDOR_ALIASES:
        tail = rest
    return tail


def check_cross_model_warning(*, repo_slug: Optional[str] = None) -> Optional[str]:
    """Return a non-blocking warning when Verification is not independent of Implementation.

    Warns on the exact same model (including the same model reached through a multi-vendor
    router such as ``nous`` or ``openrouter``), and on different models from the same
    vendor/model family, since same-family reviewers share blind spots. A single multi-vendor
    router provider (e.g. ``nous``, ``openrouter``, ``vertex``, ``bedrock``) satisfies
    cross-vendor independence when Implementation and Verification pick models from different
    vendor families (e.g. ``anthropic/...`` vs ``openai/...`` or ``google/...``).
    """
    impl = resolve_phase_model("build", repo_slug=repo_slug)
    verify = resolve_phase_model("verify", repo_slug=repo_slug)
    if not impl.get("model") or not verify.get("model"):
        return None
    same_exact = (impl.get("provider") or "", impl["model"]) == (verify.get("provider") or "", verify["model"])
    if same_exact or _bare_model_name(str(impl["model"])) == _bare_model_name(str(verify["model"])):
        label = _model_label(impl) if same_exact else f"{_model_label(impl)} vs {_model_label(verify)}"
        return (
            f"Verify uses the same model as Build ({label}). "
            "Configure `factonio_verify` in `hermes model` (Auxiliary Models) with a model from a "
            "different vendor family for cross-model independence (multi-vendor routers such as "
            "`nous`, `openrouter`, `vertex`, or `bedrock` can supply both on a single provider)."
        )
    impl_vendor = infer_model_vendor(impl.get("provider"), impl.get("model"))
    verify_vendor = infer_model_vendor(verify.get("provider"), verify.get("model"))
    if impl_vendor and impl_vendor == verify_vendor:
        return (
            f"Verify ({_model_label(verify)}) and Build ({_model_label(impl)}) use the same "
            f"vendor/model family ({impl_vendor}). Configure `factonio_verify` in `hermes model` (Auxiliary Models) "
            "with a model from a different vendor family for cross-model independence (multi-vendor routers such as "
            "`nous`, `openrouter`, `vertex`, or `bedrock` can supply both on a single provider)."
        )
    return None


# Vendor families / router providers live in `vocabulary`; legacy private aliases kept for callers.
_VENDOR_ALIASES = VENDOR_ALIASES
_ROUTER_PROVIDERS = ROUTER_PROVIDERS

_TOKEN_SPLIT = re.compile(r"[/.:@\s]+")


def _vendor_from_token(token: str) -> Optional[str]:
    token = token.strip().lower()
    if not token:
        return None
    if token in _VENDOR_ALIASES:
        return _VENDOR_ALIASES[token]
    stem = re.split(r"[-_]", token, maxsplit=1)[0]
    if stem in _VENDOR_ALIASES:
        return _VENDOR_ALIASES[stem]
    for alias in sorted(_VENDOR_ALIASES, key=len, reverse=True):
        if len(alias) >= 4 and token.startswith(alias):
            return _VENDOR_ALIASES[alias]
    return None


def infer_model_vendor(provider: Optional[str], model: Optional[str]) -> Optional[str]:
    """Infer the vendor/model family (e.g. ``anthropic``, ``openai``, ``google``) of a model.

    The model id is inspected first so multi-vendor routers (``nous``, ``openrouter``,
    ``vertex``, ``bedrock``, ...) resolve to the underlying family (``anthropic/claude-...``,
    ``us.anthropic.claude-...``, ``gemini-2.5-pro``). The provider is used only when the
    model id is not recognizable and the provider is a first-party vendor. Returns ``None``
    when the family cannot be determined.
    """
    for token in _TOKEN_SPLIT.split(str(model or "")):
        vendor = _vendor_from_token(token)
        if vendor:
            return vendor
    prov = str(provider or "").strip().lower()
    if not prov or prov == "auto" or prov in _ROUTER_PROVIDERS:
        return None
    return _vendor_from_token(prov)


# --- Opt-in high-rigor multi-vendor verification panel -------------------------------------

_RIGOR_INHERIT_TOKENS = frozenset({"", "inherit", "default"})
VERIFY_PANEL_AUX_KEY = "factonio_verify_panel"


def _normalize_rigor(value: Any, *, source: str) -> Optional[str]:
    """Return a canonical rigor level, ``None`` for unset/inherit, or raise ``ValueError``."""
    if value is None:
        return None
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in _RIGOR_INHERIT_TOKENS:
            return None
        if norm in RIGOR_LEVELS:
            return norm
    raise ValueError(f"{source} must be one of {', '.join(RIGOR_LEVELS)}; got {value!r}")


def resolve_rigor(*, repo_slug: Optional[str] = None, override: Optional[str] = None) -> str:
    """Resolve the effective verification rigor.

    Precedence: explicit ``override`` -> ``repos.<slug>.default_rigor`` -> plugin
    ``settings.default_rigor`` -> ``"standard"``. An invalid value at any level raises
    ``ValueError`` instead of silently degrading to a weaker rigor.
    """
    explicit = _normalize_rigor(override, source="rigor")
    if explicit:
        return explicit
    if repo_slug:
        repo = get_repo(repo_slug)
        if isinstance(repo, dict):
            field = f"repos.{repo.get('slug') or repo_slug}.default_rigor"
            per_repo = _normalize_rigor(repo.get("default_rigor"), source=field)
            if per_repo:
                return per_repo
    settings = read_plugin_settings_strict()
    if settings is None:
        raise ValueError("config.yaml is unreadable or invalid: cannot resolve settings.default_rigor (refusing to "
                         "fall back to 'standard')")
    configured = _normalize_rigor(settings.get("default_rigor"), source="settings.default_rigor")
    return configured or "standard"


def _strict_publish_policy(value: Any, *, source: str) -> str:
    """Return ``"auto"``/``"ask"`` or raise ``ValueError`` (``None`` and ``""`` included)."""
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in PUBLISH_POLICIES:
            return norm
    raise ValueError(f"{source} must be one of {', '.join(PUBLISH_POLICIES)}; got {value!r}")


def resolve_default_publish_policy() -> str:
    """Global ``settings.default_publish_policy`` from the root config.yaml, or ``"ask"`` when absent.

    Reads the raw plugin settings because ``load_settings`` drops ``None`` values: an explicit
    ``default_publish_policy: null`` (or ``""``) must fail closed, not fall back to the default.
    """
    raw = _read_plugin_settings_from_file(get_root_hermes_home_path() / "config.yaml")
    if "default_publish_policy" in raw:
        return _strict_publish_policy(raw["default_publish_policy"], source="settings.default_publish_policy")
    return str(DEFAULT_SETTINGS["default_publish_policy"])


def resolve_publish_policy(
    *,
    repo_slug: Optional[str] = None,
    repo: Optional[Mapping[str, Any]] = None,
    override: Optional[str] = None,
) -> str:
    """Resolve whether Factonio may push branches and open PRs on its own (``"auto"``) or must stop
    at a verified local branch and wait for an explicit publish (``"ask"``).

    Precedence: explicit ``override`` -> ``repo["publish_policy"]`` (``repo`` or the entry
    registered as ``repo_slug``) -> plugin ``settings.default_publish_policy`` -> ``"ask"``. Only
    entries that omit the ``publish_policy`` key (legacy records) inherit the global default; a
    present-but-invalid value at any level (including ``null`` and ``""``) raises ``ValueError``
    rather than silently falling back to publishing. ``override=None`` means "not given". A
    ``local_only`` (or ``local/<name>``) repository is always ``"ask"``: an ``"auto"`` override on it raises ``ValueError``.
    """
    entry: Any = repo
    if entry is None and repo_slug:
        entry = get_repo(repo_slug)
    if is_local_only_entry(entry):
        if override is not None and _strict_publish_policy(override, source="publish_policy") == "auto":
            raise ValueError("publish_policy 'auto' is not allowed on a local-only repository (no remote to publish to)")
        return "ask"
    if override is not None:
        return _strict_publish_policy(override, source="publish_policy")
    if isinstance(entry, Mapping) and "publish_policy" in entry:
        field = f"repos.{entry.get('slug') or repo_slug or '?'}.publish_policy"
        return _strict_publish_policy(entry["publish_policy"], source=field)
    return resolve_default_publish_policy()


def _ctx_profile_name(ctx: Any) -> Optional[str]:
    """``ctx.profile_name``: a ``@property`` string on Hermes's ``PluginContext``, a method on older / mock contexts."""
    try:
        value = getattr(ctx, "profile_name", None)
        value = value() if callable(value) else value
    except Exception:
        return None
    return value.strip() if isinstance(value, str) else None


def _current_profile_name() -> Optional[str]:
    try:
        from hermes_cli.profiles import current_profile_name

        name = current_profile_name("")
    except Exception:
        return None
    return name.strip() if isinstance(name, str) else None


def _home_is_worker_profile() -> bool:
    try:
        home = get_hermes_home_path().resolve()
        return home == (get_root_hermes_home_path() / "profiles" / WORKER_PROFILE).resolve()
    except Exception:
        return False


def is_worker_profile(ctx: Any = None) -> bool:
    """``True`` inside the dedicated ``factonio`` worker profile or any Kanban worker run.

    Any one signal suffices: a non-empty ``HERMES_KANBAN_TASK``, ``ctx.profile_name``, ``HERMES_PROFILE``,
    Hermes's ``current_profile_name``, or an active ``HERMES_HOME`` of ``<root>/profiles/factonio``.
    """
    if (os.environ.get("HERMES_KANBAN_TASK") or "").strip():
        return True
    names = (_ctx_profile_name(ctx), (os.environ.get("HERMES_PROFILE") or "").strip(), _current_profile_name())
    return WORKER_PROFILE in names or _home_is_worker_profile()


WORKER_ENV_MARKERS = ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKSPACE")


def _env_text(env: Mapping[str, str], key: str) -> str:
    value = env.get(key)
    return value.strip() if isinstance(value, str) else ""


def environ_marks_worker(env: Mapping[str, str]) -> bool:
    """Pure: ``env`` carries a Kanban worker marker, ``HERMES_PROFILE=factonio`` or a ``.../profiles/factonio`` home."""
    if any(_env_text(env, key) for key in WORKER_ENV_MARKERS) or _env_text(env, "HERMES_PROFILE") == WORKER_PROFILE:
        return True
    home = _env_text(env, "HERMES_HOME")
    return bool(home) and Path(os.path.normpath(home)).parts[-2:] == ("profiles", WORKER_PROFILE)


def _parse_environ(raw: bytes) -> dict[str, str]:
    pairs = (entry.partition(b"=") for entry in raw.split(b"\0") if entry)
    return {os.fsdecode(k): os.fsdecode(v) for k, sep, v in pairs if sep}


def _proc_ppid(proc_root: Path, pid: int) -> Optional[int]:
    """``ppid`` field of ``<proc_root>/<pid>/stat`` (after the parenthesised ``comm``); ``None`` when unreadable."""
    try:
        fields = (proc_root / str(pid) / "stat").read_bytes().rpartition(b")")[2].split()
        return int(fields[1])
    except (OSError, IndexError, ValueError):
        return None


def _ancestor_environs(proc_root: Path = Path("/proc"), max_depth: int = 32) -> list[dict[str, str]]:
    """Thin shell: the initial environments of up to ``max_depth`` ancestor processes, nearest first.

    Unreadable ``environ`` files are skipped; the walk stops at an unreadable ``stat``, ``ppid`` 0 or a cycle.
    Non-Linux hosts have no ``/proc`` and yield ``[]``.
    """
    environs: list[dict[str, str]] = []
    pid, seen = os.getpid(), set[int]()
    for _ in range(max_depth):
        ppid = _proc_ppid(proc_root, pid)
        if ppid is None or ppid <= 0 or ppid in seen:
            break
        seen.add(ppid)
        try:
            environs.append(_parse_environ((proc_root / str(ppid) / "environ").read_bytes()))
        except OSError:
            pass
        pid = ppid
    return environs


def in_worker_context(ctx: Any = None) -> bool:
    """Owner-only gates: `is_worker_profile`, a worker-marked current env, or a worker-marked ancestor process.

    The ancestry probe catches a worker that strips its own env and redirects ``HERMES_HOME`` before calling an
    owner-only command; role and tool selection keep the cheaper `is_worker_profile`.
    """
    return (is_worker_profile(ctx) or environ_marks_worker(os.environ)
            or any(environ_marks_worker(env) for env in _ancestor_environs()))


def _merge_policy_or_ask(value: Any) -> str:
    """``"auto"`` only for an explicit ``"auto"``; anything else (``None``, blank, unknown, non-string) is ``"ask"``."""
    return "auto" if isinstance(value, str) and value.strip().lower() == "auto" else "ask"


def resolve_default_merge_policy() -> str:
    """Global ``settings.default_merge_policy`` from the root config.yaml, failing closed to ``"ask"``.

    ``"auto"`` only when a readable config explicitly says ``"auto"``; an absent key, a corrupt or unreadable
    file, or any other value is ``"ask"``.
    """
    try:
        raw = read_plugin_settings_strict()
    except Exception:
        return "ask"
    return _merge_policy_or_ask(raw.get("default_merge_policy")) if isinstance(raw, dict) else "ask"


def resolve_merge_policy(
    *,
    repo_slug: Optional[str] = None,
    repo: Optional[Mapping[str, Any]] = None,
    override: Optional[str] = None,
) -> str:
    """Effective Merge Gate policy, failing closed to ``"ask"``.

    Precedence: ``override`` (when given) -> ``repo["merge_policy"]`` (``repo`` or the entry registered as
    ``repo_slug``) -> ``resolve_default_merge_policy()`` for legacy entries without the key. No repository,
    an unregistered ``repo_slug``, a store error, or any value other than an explicit ``"auto"`` is ``"ask"``.
    """
    if override is not None:
        return _merge_policy_or_ask(override)
    try:
        entry: Any = repo if repo is not None else (get_repo(repo_slug) if repo_slug else None)
    except Exception:
        return "ask"
    if not isinstance(entry, Mapping):
        return "ask"
    if "merge_policy" in entry:
        return _merge_policy_or_ask(entry["merge_policy"])
    return resolve_default_merge_policy()


def strict_gate_verify_on_ci(value: Any, *, source: str) -> str:
    """Return ``"auto"`` / ``"always"`` / ``"never"`` or raise ``ValueError`` (``None``, ``""`` and non-strings included)."""
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in GATE_VERIFY_ON_CI_POLICIES:
            return norm
    raise ValueError(f"{source} must be one of {', '.join(GATE_VERIFY_ON_CI_POLICIES)}; got {value!r}")


def resolve_default_gate_verify_on_ci() -> str:
    """Global ``settings.default_gate_verify_on_ci`` from the root config.yaml (read-only), fail closed.

    An absent file or omitted key yields ``"auto"``; a corrupt or unreadable config, or an explicit ``null``,
    ``""`` or unknown value, raises ``ValueError`` rather than silently weakening the CI pre-gate.
    """
    raw = read_plugin_settings_strict()
    if raw is None:
        raise ValueError("settings.default_gate_verify_on_ci: root config.yaml is unreadable or malformed")
    if "default_gate_verify_on_ci" in raw:
        return strict_gate_verify_on_ci(raw["default_gate_verify_on_ci"], source="settings.default_gate_verify_on_ci")
    return str(DEFAULT_SETTINGS["default_gate_verify_on_ci"])


def resolve_gate_verify_on_ci(
    *,
    repo_slug: Optional[str] = None,
    repo: Optional[Mapping[str, Any]] = None,
    override: Optional[str] = None,
) -> str:
    """Resolve the remote CI pre-gate policy applied before AI Verification.

    Precedence: explicit ``override`` -> ``repo["gate_verify_on_ci"]`` (``repo`` or the entry registered as
    ``repo_slug``) -> `resolve_default_gate_verify_on_ci`. Only an entry that omits the key inherits; a
    persisted ``null``, ``""`` or unknown value raises ``ValueError``. ``override=None`` means "not given".
    """
    if override is not None:
        return strict_gate_verify_on_ci(override, source="gate_verify_on_ci")
    entry: Any = repo
    if entry is None and repo_slug:
        entry = get_repo(repo_slug)
    if isinstance(entry, Mapping) and "gate_verify_on_ci" in entry:
        field = f"repos.{entry.get('slug') or repo_slug or '?'}.gate_verify_on_ci"
        return strict_gate_verify_on_ci(entry["gate_verify_on_ci"], source=field)
    return resolve_default_gate_verify_on_ci()


def strict_overlap_rebase_policy(value: Any, *, source: str) -> str:
    """Return ``"strict"`` / ``"conflicts_only"`` or raise ``ValueError`` (``None``, ``""`` and non-strings included)."""
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in OVERLAP_REBASE_POLICIES:
            return norm
    raise ValueError(f"{source} must be one of {', '.join(OVERLAP_REBASE_POLICIES)}; got {value!r}")


def resolve_default_overlap_rebase_policy() -> str:
    """Global ``settings.default_overlap_rebase_policy`` from the root config.yaml (read-only), fail closed.

    An absent file or omitted key yields ``"strict"``; a corrupt or unreadable config, or an explicit ``null``,
    ``""`` or unknown value, raises ``ValueError`` rather than silently waiving trunk-overlap rebases.
    """
    raw = read_plugin_settings_strict()
    if raw is None:
        raise ValueError("settings.default_overlap_rebase_policy: root config.yaml is unreadable or malformed")
    if "default_overlap_rebase_policy" in raw:
        return strict_overlap_rebase_policy(
            raw["default_overlap_rebase_policy"], source="settings.default_overlap_rebase_policy"
        )
    return str(DEFAULT_SETTINGS["default_overlap_rebase_policy"])


def resolve_overlap_rebase_policy(
    *,
    repo_slug: Optional[str] = None,
    repo: Optional[Mapping[str, Any]] = None,
    override: Optional[str] = None,
) -> str:
    """Resolve the Merge Gate trunk-overlap policy (``"strict"`` or ``"conflicts_only"``).

    Precedence: explicit ``override`` -> ``repo["overlap_rebase_policy"]`` (``repo`` or the entry registered as
    ``repo_slug``) -> `resolve_default_overlap_rebase_policy`. Only an entry that omits the key inherits; a
    persisted ``null``, ``""`` or unknown value raises ``ValueError``. ``override=None`` means "not given".
    """
    if override is not None:
        return strict_overlap_rebase_policy(override, source="overlap_rebase_policy")
    entry: Any = repo
    if entry is None and repo_slug:
        entry = get_repo(repo_slug)
    if isinstance(entry, Mapping) and "overlap_rebase_policy" in entry:
        field = f"repos.{entry.get('slug') or repo_slug or '?'}.overlap_rebase_policy"
        return strict_overlap_rebase_policy(entry["overlap_rebase_policy"], source=field)
    return resolve_default_overlap_rebase_policy()


def strict_merge_method(value: Any, *, source: str) -> str:
    """Return ``"squash"`` / ``"merge"`` / ``"rebase"`` or raise ``ValueError`` (``None``, ``""`` and non-strings included)."""
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in MERGE_METHODS:
            return norm
    raise ValueError(f"{source} must be one of {', '.join(MERGE_METHODS)}; got {value!r}")


def resolve_default_merge_method() -> str:
    """Global ``settings.default_merge_method`` from the root config.yaml (read-only), fail closed.

    An absent file or omitted key yields ``"squash"``; a corrupt or unreadable config, or an explicit ``null``,
    ``""`` or unknown value, raises ``ValueError`` rather than guessing a merge strategy.
    """
    raw = read_plugin_settings_strict()
    if raw is None:
        raise ValueError("settings.default_merge_method: root config.yaml is unreadable or malformed")
    if "default_merge_method" in raw:
        return strict_merge_method(raw["default_merge_method"], source="settings.default_merge_method")
    return str(DEFAULT_SETTINGS["default_merge_method"])


def resolve_merge_method(
    *,
    repo_slug: Optional[str] = None,
    repo: Optional[Mapping[str, Any]] = None,
    override: Any = None,
) -> str:
    """Resolve the ``gh pr merge`` strategy (``"squash"``, ``"merge"`` or ``"rebase"``).

    Precedence: explicit ``override`` -> ``repo["merge_method"]`` (``repo`` or the entry registered as
    ``repo_slug``) -> `resolve_default_merge_method` -> ``"squash"``. Only an entry that omits the key inherits;
    a persisted ``null``, ``""`` or unknown value raises ``ValueError``. ``override=None`` means "not given".
    """
    if override is not None:
        return strict_merge_method(override, source="method")
    entry: Any = repo
    if entry is None and repo_slug:
        entry = get_repo(repo_slug)
    if isinstance(entry, Mapping) and "merge_method" in entry:
        field = f"repos.{entry.get('slug') or repo_slug or '?'}.merge_method"
        return strict_merge_method(entry["merge_method"], source=field)
    return resolve_default_merge_method()


def resolve_land_method(
    *,
    forge: str,
    repo_slug: Optional[str] = None,
    repo: Optional[Mapping[str, Any]] = None,
    override: Any = None,
) -> str:
    """Resolve a ``land_change`` method: `resolve_merge_method`, except that a ``local`` forge also accepts an
    explicit ``override`` of ``"fast-forward"`` (``git merge --ff-only``). Remote forges keep only
    ``MERGE_METHODS``, so ``"fast-forward"`` raises ``ValueError`` there.

    shortcut: a persisted ``merge_method`` stays one of ``MERGE_METHODS``; allow ``"fast-forward"`` there only when
    per-repo local landing defaults are requested."""
    if forge == "local" and isinstance(override, str) and override.strip().lower() == "fast-forward":
        return "fast-forward"
    return resolve_merge_method(repo_slug=repo_slug, repo=repo, override=override)


def _clean_argv_element(arg: Any) -> bool:
    return (
        isinstance(arg, str) and bool(arg.strip())
        and not any(unicodedata.category(ch) in ("Cc", "Cs") for ch in arg)
    )


def strict_generated_rebuild_command(value: Any, *, source: str) -> list[str]:
    """Return a validated rebuild argv (run without a shell) or raise ``ValueError``.

    Requires a non-empty list of non-blank strings free of control characters (NUL and newlines included) and
    surrogates; ``argv[0]`` must have no leading or trailing whitespace and must not start with ``-``. A bare
    string, ``None``, a bool, an empty list or any invalid element raises. An accepted argv is returned unchanged.
    """
    if not isinstance(value, list) or not value or not all(_clean_argv_element(a) for a in value):
        raise ValueError(
            f"{source} must be a non-empty list of non-blank strings without control characters; got {value!r}"
        )
    program = value[0]
    if program != program.strip():
        raise ValueError(f"{source}[0] must not have leading or trailing whitespace; got {program!r}")
    if program.startswith("-"):
        raise ValueError(f"{source}[0] must be a program, not an option; got {program!r}")
    return list(value)


def resolve_generated_rebuild_command(repo: Optional[Mapping[str, Any]]) -> Optional[list[str]]:
    """The operator's per-repo ``generated_rebuild_command`` from trusted local config, or ``None`` when unset.

    Only an entry that omits the key has no command; a persisted ``null`` or invalid value raises ``ValueError``.
    """
    if not isinstance(repo, Mapping) or "generated_rebuild_command" not in repo:
        return None
    field = f"repos.{repo.get('slug') or '?'}.generated_rebuild_command"
    return strict_generated_rebuild_command(repo["generated_rebuild_command"], source=field)


def normalize_panel_entry(raw: Any, *, source: str, index: int) -> Optional[dict[str, Any]]:
    """Normalize one panel member: ``{"provider", "model", "label", "reasoning_effort"}``, ``"provider/model"`` or
    ``"model"`` (string members carry ``reasoning_effort: None``).

    ``"openrouter/anthropic/claude-opus-4-6"`` splits at the first ``/`` into provider
    ``openrouter`` and model ``anthropic/claude-opus-4-6``; the vendor family is inferred from the
    model id first, so router-backed models resolve to their real vendor. Returns ``None`` for
    entries without a model or with an invalid ``reasoning_effort``.
    """
    provider: Optional[str] = None
    label: Optional[str] = None
    effort: Optional[str] = None
    if isinstance(raw, Mapping):
        model = str(raw.get("model") or "").strip()
        provider = str(raw.get("provider") or "").strip() or None
        label = single_line(raw.get("label")) or None
        try:
            effort = normalize_reasoning_effort(raw.get(_EFFORT_KEY))
        except ValueError:
            return None
    elif isinstance(raw, str):
        text = raw.strip()
        head, sep, tail = text.partition("/")
        if sep and head.strip() and tail.strip():
            provider, model = head.strip(), tail.strip()
        else:
            model = text.strip("/").strip()
    else:
        return None
    if not model:
        return None
    if provider and provider.lower() == "auto":
        provider = None
    return {
        "provider": provider,
        "model": model,
        "label": label or (f"{provider}/{model}" if provider else model),
        "vendor": infer_model_vendor(provider, model),
        "source": source,
        "index": int(index),
        "reasoning_effort": effort,
    }


_normalize_panel_entry = normalize_panel_entry


def _coerce_panel_list(raw: Any) -> Optional[list[Any]]:
    """Accept a list, a ``{"models": [...]}`` mapping, or a comma-separated string; ``None`` when empty."""
    if isinstance(raw, Mapping):
        raw = raw.get("models") if raw.get("models") is not None else raw.get("panel")
    if isinstance(raw, str):
        raw = [part for part in (p.strip() for p in raw.split(",")) if part]
    if isinstance(raw, (list, tuple)) and len(raw) > 0:
        return list(raw)
    return None


def _read_aux_panel() -> Optional[list[Any]]:
    """Read ``auxiliary.factonio_verify_panel`` raw (Hermes's aux-slot reader drops list values)."""
    candidates: list[Any] = []
    try:
        from hermes_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
        if isinstance(cfg, dict):
            candidates.append((cfg.get("auxiliary") or {}).get(VERIFY_PANEL_AUX_KEY))
    except Exception:
        pass
    cfg_path = get_root_hermes_home_path() / "config.yaml"
    if cfg_path.is_file():
        try:
            from hermes_yaml import safe_load

            data = safe_load(cfg_path.read_text(encoding="utf-8")) or {}
            if isinstance(data, dict):
                candidates.append((data.get("auxiliary") or {}).get(VERIFY_PANEL_AUX_KEY))
        except Exception:
            pass
    for candidate in candidates:
        coerced = _coerce_panel_list(candidate)
        if coerced:
            return coerced
    return None


def _normalize_panel_entries(raw_list: list[Any], source: str) -> tuple[list[dict[str, Any]], list[Any]]:
    entries: list[dict[str, Any]] = []
    invalid: list[Any] = []
    for idx, raw in enumerate(raw_list):
        entry = normalize_panel_entry(raw, source=source, index=idx)
        if entry is None:
            invalid.append(raw)
        else:
            entries.append(entry)
    return entries, invalid


def _panel_invalid_warning(
    entries: list[dict[str, Any]], vendors: list[str], unknown: list[str], source: str
) -> str:
    if not entries:
        return (
            "rigor=high requires a Verification Panel of at least 2 models from distinct vendor families, "
            "but no verify_panel is configured (set repos.<slug>.models.verify_panel, "
            f"auxiliary.{VERIFY_PANEL_AUX_KEY}, or settings.verify_panel)."
        )
    if len(entries) < 2:
        return (
            f"rigor=high requires at least 2 panel models from distinct vendor families; only "
            f"{entries[0]['label']} is configured ({source})."
        )
    if unknown:
        known = f"only {vendors[0]} is known and " if vendors else ""
        return (
            f"rigor=high requires at least 2 distinct known vendor families; {known}the vendor of "
            f"{', '.join(unknown)} could not be inferred ({source}). Use vendor-prefixed model ids "
            "(e.g. `nous/anthropic/...`, `nous/openai/...`, or `openrouter/google/...`)."
        )
    return (
        f"rigor=high Verification Panel collapses to a single vendor family ({vendors[0]}): "
        f"{', '.join(e['label'] for e in entries)}. Add a model from a different vendor ({source})."
    )


def _panel_advisories(valid: bool, duplicate_vendors: list[str], unknown: list[str], invalid: list[Any]) -> list[str]:
    advisories: list[str] = []
    if valid and duplicate_vendors:
        advisories.append(f"Panel repeats vendor family: {', '.join(duplicate_vendors)}.")
    if valid and unknown:
        advisories.append(f"Vendor could not be inferred for: {', '.join(unknown)} (not counted toward diversity).")
    bad_effort = sum(1 for raw in invalid if isinstance(raw, Mapping) and _effort_is_invalid(raw.get(_EFFORT_KEY)))
    malformed = len(invalid) - bad_effort
    if malformed:
        advisories.append(f"Ignored {malformed} malformed panel entr{'y' if malformed == 1 else 'ies'}.")
    if bad_effort:
        advisories.append(
            f"Ignored {bad_effort} panel entr{'y' if bad_effort == 1 else 'ies'} with an invalid reasoning_effort "
            f"(accepted levels: {', '.join(REASONING_EFFORT_LEVELS)})."
        )
    return advisories


def validate_verify_panel(raw_entries: Any, *, source: str = "override") -> dict[str, Any]:
    """Normalize panel members and check vendor-family diversity.

    ``valid`` requires at least two members spanning at least two distinct *known* vendor
    families; members whose vendor cannot be inferred never count toward diversity.
    """
    entries, invalid = _normalize_panel_entries(_coerce_panel_list(raw_entries) or [], source)
    vendor_counts: dict[str, int] = {}
    for entry in entries:
        if entry["vendor"]:
            vendor_counts[entry["vendor"]] = vendor_counts.get(entry["vendor"], 0) + 1
    vendors = list(vendor_counts)
    duplicate_vendors = [v for v, n in vendor_counts.items() if n > 1]
    unknown = [e["label"] for e in entries if not e["vendor"]]
    valid = len(entries) >= 2 and len(vendors) >= 2
    warning = None if valid else _panel_invalid_warning(entries, vendors, unknown, source)
    advisories = _panel_advisories(valid, duplicate_vendors, unknown, invalid)
    return {
        "entries": entries,
        "vendors": vendors,
        "distinct_vendor_count": len(vendors),
        "duplicate_vendors": duplicate_vendors,
        "unknown_vendor_models": unknown,
        "valid": valid,
        "warning": warning,
        "source": source,
        "advisories": advisories,
    }


def resolve_verify_panel(
    *,
    repo_slug: Optional[str] = None,
    override: Optional[list[Any]] = None,
) -> dict[str, Any]:
    """Resolve and validate the high-rigor verification panel.

    Precedence (first non-empty wins): explicit ``override`` -> ``repos.<slug>.models.verify_panel``
    -> ``auxiliary.factonio_verify_panel`` -> plugin ``settings.verify_panel``.
    """
    explicit = _coerce_panel_list(override)
    if explicit:
        return validate_verify_panel(explicit, source="override")
    if repo_slug:
        repo = get_repo(repo_slug)
        models_map = repo.get("models") if isinstance(repo, dict) else None
        if isinstance(models_map, Mapping):
            per_repo = _coerce_panel_list(models_map.get("verify_panel"))
            if per_repo:
                slug = str((repo or {}).get("slug") or repo_slug)
                return validate_verify_panel(per_repo, source=f"repo:{slug}.models.verify_panel")
    aux = _read_aux_panel()
    if aux:
        return validate_verify_panel(aux, source=f"auxiliary.{VERIFY_PANEL_AUX_KEY}")
    configured = _coerce_panel_list(load_settings(use_root=True).get("verify_panel"))
    return validate_verify_panel(configured or [], source="settings.verify_panel" if configured else "unset")
